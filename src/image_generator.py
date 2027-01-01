"""
Módulo de Generación y Descarga de Imágenes Reales y Coherentes.
Prioriza material histórico real curado antes de recurrir a stock o IA:
1. Artículos de Wikipedia (ES + EN) con imágenes embebidas y licencias verificadas
2. NASA Archive (temas espaciales/astronómicos)
3. Wikimedia Commons por escena y por tema (bilingüe)
4. Openverse (bibliotecas y museos con licencias libres comerciales)
5. Pexels API (stock contemporáneo para objetos atemporales)
6. Cloudflare Workers AI (FLUX.2 Klein / FLUX.1 Schnell gratuito para huecos)
7. Google Imagen 3 / Fal.ai / Pollinations (si tienen clave y saldo activo)
Los candidatos se auditan por lote con Gemini Vision (src/quality_gate.py); ninguno se aprueba sin auditoría visual.
"""
import base64
import hashlib
import os
import re
import shutil
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Optional
import requests

from src.config import settings
from src.logger import logger
from src.quality_gate import (
    _archive_conflict, audit_images_batch, find_duplicates, image_context, load_manifest, requires_archive,
    save_manifest, vote_on_doubtful,
)
from src.script_generator import Scene
from src.wiki_media import (
    WIKI_HEADERS, biography_category, fetch_wikipedia_article_images, gives_away, rank_wiki_images_for_scene, scene_article_leads,
)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
}

_PROVIDER_STATE_LOCK = threading.Lock()
_CLOUDFLARE_EXHAUSTED = False
_POLLINATIONS_EXHAUSTED = False


def reset_provider_session_flags() -> None:
    """Reinicia banderas de cuota agotada por sesión (útil en tests)."""
    global _CLOUDFLARE_EXHAUSTED, _POLLINATIONS_EXHAUSTED
    with _PROVIDER_STATE_LOCK:
        _CLOUDFLARE_EXHAUSTED = False
        _POLLINATIONS_EXHAUSTED = False


def _generate_with_google_imagen(prompt: str, output_path: Path, aspect_ratio: str = "16:9") -> bool:
    """Genera imagen en resolución nativa 16:9 o 9:16 usando Google Imagen 3."""
    valid_ratio = "9:16" if aspect_ratio == "9:16" else "16:9"
    logger.info("Generando imagen con Google Imagen 3 (Formato: {})...", valid_ratio)
    try:
        from google import genai
        from google.genai import types

        api_key = settings.IMAGE_API_KEY or settings.GEMINI_API_KEY
        client = genai.Client(api_key=api_key, http_options={"timeout": 25000})

        result = client.models.generate_images(
            model="imagen-3.0-generate-002",
            prompt=prompt,
            config=types.GenerateImagesConfig(
                number_of_images=1,
                aspect_ratio=valid_ratio,
                output_mime_type="image/png",
            ),
        )

        if result.generated_images:
            img_bytes = result.generated_images[0].image.image_bytes
            output_path.write_bytes(img_bytes)
            _normalize_image_to_resolution(output_path, aspect_ratio, force_crop=True)
            logger.success("Imagen guardada con Google Imagen 3: {}", output_path)
            return True
        return False
    except Exception as e:
        logger.error("Error al generar con Google Imagen: {}", e)
        return False


def _generate_with_fal(prompt: str, output_path: Path, aspect_ratio: str = "16:9") -> bool:
    """Genera imagen usando Fal.ai (Flux Schnell) en 16:9 o 9:16."""
    fal_size = "portrait_16_9" if aspect_ratio == "9:16" else "landscape_16_9"
    logger.info("Generando imagen con Fal.ai Flux (Formato: {})...", fal_size)
    url = "https://fal.run/fal-ai/flux/schnell"
    headers = {
        "Authorization": f"Key {settings.IMAGE_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "prompt": prompt,
        "image_size": fal_size,
        "num_inference_steps": 4,
        "enable_safety_checker": True,
    }

    try:
        response = requests.post(url, json=payload, headers=headers, timeout=30)
        if response.status_code == 200:
            data = response.json()
            image_url = data.get("images", [{}])[0].get("url")
            if image_url:
                img_resp = requests.get(image_url, timeout=30)
                if img_resp.status_code == 200:
                    output_path.write_bytes(img_resp.content)
                    _normalize_image_to_resolution(output_path, aspect_ratio, force_crop=True)
                    logger.success("Imagen guardada con Fal.ai: {}", output_path)
                    return True
        return False
    except Exception as e:
        logger.error("Excepción en Fal.ai: {}", e)
        return False


def _sanitize_ai_prompt(prompt: str, max_words: int = 85) -> str:
    clean = re.sub(r"\bportraits?\b", "cinematic framing", prompt or "", flags=re.IGNORECASE)
    clean = re.sub(r"[^\w\s,.:;-]", " ", clean)
    return " ".join(clean.split()[:max_words])


def _decode_cloudflare_image_response(resp: requests.Response) -> Optional[bytes]:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if ctype.startswith("image/") and len(resp.content) > 5000:
        return resp.content
    try:
        payload = resp.json()
    except Exception:
        return None
    b64 = (payload.get("result") or {}).get("image")
    if not b64 or not isinstance(b64, str):
        return None
    if "," in b64 and b64.strip().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    try:
        raw = base64.b64decode(b64)
        return raw if len(raw) > 5000 else None
    except Exception:
        return None


def _generate_with_cloudflare_ai(
    prompt: str,
    output_path: Path,
    aspect_ratio: str = "16:9",
) -> bool:
    """
    Genera imagen en Cloudflare Workers AI (nivel gratuito 10k neuronas/día):
    intenta primero el modelo FLUX.2 configurado (multipart con width/height 9:16 o 16:9)
    y si no está soportado cae a @cf/black-forest-labs/flux-1-schnell (JSON prompt+steps).
    """
    global _CLOUDFLARE_EXHAUSTED
    with _PROVIDER_STATE_LOCK:
        if _CLOUDFLARE_EXHAUSTED:
            return False

    account_id = getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = getattr(settings, "CLOUDFLARE_API_TOKEN", "") or os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not account_id or not api_token:
        return False

    clean_prompt = _sanitize_ai_prompt(prompt, max_words=85)
    primary_model = (
        getattr(settings, "CLOUDFLARE_AI_MODEL", "")
        or os.getenv("CLOUDFLARE_AI_MODEL", "")
        or "@cf/black-forest-labs/flux-2-klein-4b"
    ).strip()
    schnell_model = "@cf/black-forest-labs/flux-1-schnell"
    models_to_try = [primary_model]
    if primary_model != schnell_model:
        models_to_try.append(schnell_model)

    w, h = (768, 1344) if aspect_ratio == "9:16" else (1344, 768)
    headers = {"Authorization": f"Bearer {api_token}"}

    for model in models_to_try:
        url = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/{model}"
        try:
            logger.info("Generando visual con Cloudflare Workers AI ({}, {})...", model.split("/")[-1], aspect_ratio)
            if "flux-2" in model:
                files = {
                    "prompt": (None, clean_prompt),
                    "width": (None, str(w)),
                    "height": (None, str(h)),
                    "steps": (None, "4"),
                }
                resp = requests.post(url, headers=headers, files=files, timeout=60)
            else:
                resp = requests.post(url, headers=headers, json={"prompt": clean_prompt, "steps": 4}, timeout=60)

            if resp.status_code == 200:
                img_bytes = _decode_cloudflare_image_response(resp)
                if img_bytes:
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(img_bytes)
                    _normalize_image_to_resolution(output_path, aspect_ratio, force_crop=True)
                    logger.success("Visual generado con Cloudflare Workers AI ({}): {}", model.split("/")[-1], output_path.name)
                    return True
                logger.warning("Cloudflare AI ({}) respondió 200 pero sin bytes de imagen válidos.", model)
                continue

            if resp.status_code in (401, 403):
                with _PROVIDER_STATE_LOCK:
                    _CLOUDFLARE_EXHAUSTED = True
                logger.warning("Cloudflare Workers AI rechazó credenciales (HTTP {}); desactivado para la sesión.", resp.status_code)
                return False

            if resp.status_code in (402, 429):
                with _PROVIDER_STATE_LOCK:
                    _CLOUDFLARE_EXHAUSTED = True
                logger.warning("Cloudflare Workers AI alcanzó límite/cuota (HTTP {}); desactivado para la sesión.", resp.status_code)
                return False

            logger.warning("Cloudflare AI ({}) respondió HTTP {}; probando alternativa...", model, resp.status_code)
        except Exception as e:
            logger.warning("Fallo consultando Cloudflare AI ({}): {}", model, e)

    return False


ARCHIVE_WIDTH = 2400  # ancho de las fotos de archivo: recortadas en vertical aún llenan los 1080 px
MAX_CROP_RATIO = 1.25  # por encima, recortar perdería demasiado: se usa encuadre editorial de museo


def keep(before: dict, after: dict) -> dict:
    """La ficha nueva de una escena, con las fotos que ya la acompañaban (src/more_photos.py)."""
    return {**after, "more": before["more"]} if before.get("more") else after


def _shared_entry(shared: dict) -> dict:
    """De la caché común se aprovecha la foto de la escena, no las que otro video le añadió."""
    return {key: value for key, value in shared.items() if key != "more"}


def raw_source_path(image_path: Path) -> Path:
    """Ruta del sidecar JPEG horizontal crudo para paneos panorámicos en 9:16."""
    return image_path.with_name(f"{image_path.stem}_raw.jpg")


def _fit_with_blurred_background(im, target_w: int, target_h: int):
    """Conserva los cuatro extremos del original, sin biseles ni marcos artificiales."""
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps

    background = ImageOps.fit(im, (target_w, target_h), method=Image.Resampling.LANCZOS)
    background = background.filter(ImageFilter.GaussianBlur(radius=52))
    background = ImageEnhance.Color(background).enhance(0.50)
    background = ImageEnhance.Brightness(background).enhance(0.24)

    # Viñeta radial hacia obsidiana profunda en las esquinas
    sw, sh = (108, 192) if target_h > target_w else (192, 108)
    vig = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
    px = vig.load()
    cx, cy = (sw - 1) / 2.0, (sh - 1) / 2.0
    max_r = (cx ** 2 + cy ** 2) ** 0.5
    for y in range(sh):
        for x in range(sw):
            dist = (((x - cx) ** 2 + (y - cy) ** 2) ** 0.5) / max(max_r, 1.0)
            alpha = int(min(210, 48 + 165 * (dist ** 1.45)))
            px[x, y] = (10, 9, 13, alpha)
    vig_full = vig.resize((target_w, target_h), Image.Resampling.BICUBIC)
    canvas = Image.alpha_composite(background.convert("RGBA"), vig_full)

    bounds = (int(target_w * .94), int(target_h * .90))
    original = ImageOps.contain(im, bounds, method=Image.Resampling.LANCZOS)
    canvas.paste(original, ((target_w - original.width) // 2,
                            int((target_h - original.height) * (.46 if target_h > target_w else .5))))
    return canvas.convert("RGB")


def _normalize_image_to_resolution(
    image_path: Path,
    aspect_ratio: str = "16:9",
    force_crop: bool = False,
) -> bool:
    """
    Garantiza que la imagen esté exactamente en resolución requerida:
    1920x1080 (16:9) o 1080x1920 (9:16 vertical), sin bordes negros ni distorsión.
    Si el formato de origen difiere mucho y force_crop=False, coloca la lámina editorial
    sobre fondo oscuro. Con force_crop=False guarda además el original completo en *_raw.jpg.
    """
    try:
        from PIL import Image, ImageOps, ImageEnhance
        target_w, target_h = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
        raw_sidecar = raw_source_path(image_path)
        with Image.open(image_path) as im:
            im = im.convert("RGB")
            src_ratio, dst_ratio = im.width / max(im.height, 1), target_w / target_h

            if force_crop:
                raw_sidecar.unlink(missing_ok=True)
            else:
                # El montaje recorta, encuadra y rotula a partir del original, no de esta copia ya encajada.
                full = im.copy()
                full.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
                full.save(raw_sidecar, format="JPEG", quality=92, optimize=True)

            if not force_crop and max(src_ratio, dst_ratio) / min(src_ratio, dst_ratio) > MAX_CROP_RATIO:
                fitted = _fit_with_blurred_background(im, target_w, target_h)
            else:
                fitted = ImageOps.fit(im, (target_w, target_h), method=Image.Resampling.LANCZOS)

            if getattr(settings, "ENABLE_IMAGE_ENHANCEMENT", True):
                try:
                    fitted = ImageEnhance.Sharpness(fitted).enhance(1.12)
                    fitted = ImageEnhance.Contrast(fitted).enhance(1.06)
                except Exception as enh_e:
                    logger.debug("Omitiendo mejora estética: {}", enh_e)

            fitted.save(image_path, format="PNG", optimize=True)
            return True
    except Exception as e:
        logger.warning("No se pudo normalizar imagen {} a {}: {}", image_path.name, aspect_ratio, e)
        return False


def _extract_keywords_from_prompt(prompt: str) -> str:
    """Extrae las palabras clave esenciales del prompt descartando términos de estilo genéricos."""
    cleaned = re.split(r",\s*cinematic\b|,\s*photorealistic\b|,\s*volumetric\b|,\s*16:9\b|,\s*9:16\b|,\s*vertical\b", prompt, flags=re.IGNORECASE)[0]
    cleaned = re.sub(r"[^\w\s]", " ", cleaned)
    words = [
        w for w in cleaned.split()
        if len(w) > 3 and w.lower() not in {"with", "that", "from", "into", "over", "under", "dramatic", "hyper", "style", "view", "shot", "scene", "mobile", "safe", "zone", "framing"}
    ]
    return " ".join(words[:4]) or "history documentary"


_HUMAN_MENTION_RE = re.compile(
    r"\b(hands?|fingers?|person|people|human|silhouette|soldier|officer|man|woman|crowd|squad|figure|sailor|rider|execution)\b",
    re.IGNORECASE,
)


def _build_cohesive_prompt(
    base_prompt: str,
    visual_contract: Optional[object] = None,
    shot_type: Optional[str] = None,
    aspect_ratio: str = "9:16",
) -> str:
    """
    Combina el prompt de la escena con la biblia visual global (VisualContract)
    garantizando coherencia de paleta, iluminación y estilo cinematográfico sin contradicciones.
    """
    if not visual_contract:
        return base_prompt

    style_anchor = getattr(visual_contract, "art_style", "")
    palette = getattr(visual_contract, "color_palette", "")
    lighting = getattr(visual_contract, "lighting_atmosphere", "")
    era = getattr(visual_contract, "era_setting", "")

    components = [base_prompt.rstrip(". ")]
    if era and era.lower() not in base_prompt.lower():
        components.append(f"Era: {era}")
    if shot_type and shot_type.replace("_", " ") not in base_prompt.lower():
        components.append(f"Cinematography: {shot_type.replace('_', ' ')}")
    if style_anchor and style_anchor.lower() not in base_prompt.lower():
        components.append(f"Aesthetic: {style_anchor}")
    if palette and palette.lower() not in base_prompt.lower():
        components.append(f"Color palette: {palette}")
    if lighting and lighting.lower() not in base_prompt.lower():
        components.append(f"Lighting: {lighting}")

    mentions_human = bool(_HUMAN_MENTION_RE.search(base_prompt))
    if shot_type == "environmental_wide" and not mentions_human:
        components.append("uninhabited scene, empty surroundings, no humans, no people, clean archival focus")
    elif shot_type == "macro_detail" and not mentions_human:
        components.append("inanimate subject, uninhabited close-up, no people, clean archival focus")
    elif shot_type == "silhouette_backlight":
        components.append("shadow silhouette from behind, back view, no frontal face visible")
    elif shot_type == "over_the_shoulder":
        components.append("over the shoulder camera angle, looking away from camera, anonymous back perspective")

    ratio_tag = (
        "vertical 9:16 framing, mobile safe zone, full height composition"
        if aspect_ratio == "9:16"
        else "cinematic 16:9 widescreen"
    )
    components.append(f"{ratio_tag}, authentic documentary film still, 35mm fine grain, no text, no captions, no watermark")

    raw_prompt = ". ".join(components)
    return re.sub(r"\bportraits?\b", "cinematic framing", raw_prompt, flags=re.IGNORECASE)


def _pollinations_key() -> str:
    """Clave de Pollinations: POLLINATIONS_API_KEY o, si no, IMAGE_API_KEY cuando no es el valor de ejemplo."""
    return getattr(settings, "POLLINATIONS_API_KEY", "") or (
        settings.IMAGE_API_KEY if settings.IMAGE_API_KEY and not settings.IMAGE_API_KEY.startswith("tu_clave") else ""
    )


def _generate_with_pollinations_flux(
    prompt: str,
    output_path: Path,
    aspect_ratio: str = "16:9",
    seed: Optional[int] = None,
) -> bool:
    """Genera imagen cinemática vía Pollinations AI con cortocircuito de sesión ante HTTP 402."""
    global _POLLINATIONS_EXHAUSTED
    with _PROVIDER_STATE_LOCK:
        if _POLLINATIONS_EXHAUSTED:
            return False

    clean_prompt = _sanitize_ai_prompt(prompt, max_words=65)
    encoded = urllib.parse.quote(clean_prompt)

    target_w, target_h = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
    seed_param = f"&seed={seed}" if seed is not None else ""

    api_key = _pollinations_key()
    if not api_key:
        return False
    headers = dict(BROWSER_HEADERS)
    headers["Authorization"] = f"Bearer {api_key}"
    url = f"https://gen.pollinations.ai/image/{encoded}?model=flux&width={target_w}&height={target_h}{seed_param}&nologo=true"

    try:
        logger.info("Intentando generación vía Pollinations ({}) [{}] (seed: {})...", aspect_ratio, f"{target_w}x{target_h}", seed or "auto")
        resp = requests.get(url, headers=headers, timeout=60)
        if resp.status_code == 200 and len(resp.content) > 10000:
            output_path.write_bytes(resp.content)
            _normalize_image_to_resolution(output_path, aspect_ratio, force_crop=True)
            logger.success("Visual cinemático generado con Pollinations: {}", output_path.name)
            return True
        if resp.status_code == 402:
            with _PROVIDER_STATE_LOCK:
                _POLLINATIONS_EXHAUSTED = True
            logger.warning("Pollinations: saldo de Pollen insuficiente (HTTP 402); desactivado para el resto de la sesión.")
        else:
            logger.warning("Pollinations respondió HTTP {}", resp.status_code)
        return False
    except Exception as e:
        logger.warning("Timeout o fallo en Pollinations: {}", e)
        return False


_WIKIMEDIA_HEADERS = WIKI_HEADERS
_BLOCKED_LICENSE = re.compile(r"\b(NC|ND)\b|non-?commercial|no derivatives|non-?free|fair\s*use", re.IGNORECASE)
_ARCHIVE_TRANSLATIONS = {
    "agujeros negros": "black hole",
    "agujero negro": "black hole",
    "segunda guerra mundial": "world war ii",
    "primera guerra mundial": "world war i",
    "biblioteca de alejandria": "library of alexandria ancient",
    "multiverso": "multiverse physics",
    "inmortalidad cuantica": "quantum physics",
}


def _strip_html(value: str) -> str:
    value = re.sub(r'<span style="display: ?none;?">.*?</span>', "", value or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", value)).strip()


_COMMONS_TURN = threading.Lock()
_COMMONS_REST_S = 20
_commons_rest_until = 0.0


def _wikimedia_search(query: str, target_width: int, *, category: bool = False) -> tuple[dict, ...]:
    """
    Busca en Commons de una en una: su buscador rechaza las consultas simultáneas («too busy»). Si aun así se satura,
    las siguientes consultas pasan directamente a otra fuente durante unos segundos, en lugar de esperar una por una.
    """
    global _commons_rest_until
    with _COMMONS_TURN:
        for attempt in range(2):
            if time.monotonic() < _commons_rest_until:
                return ()
            try:
                # lru_cache no conserva excepciones: una saturación no equivale a cero resultados.
                return _commons_results(query, target_width, category)
            except (requests.RequestException, ValueError) as exc:
                if attempt:
                    logger.warning("Commons no disponible para '{}': {}. Se usan otras fuentes durante {} s.", query, exc, _COMMONS_REST_S)
                    _commons_rest_until = time.monotonic() + _COMMONS_REST_S
                else:
                    time.sleep(1.5)
    return ()


@lru_cache(maxsize=256)
def _commons_results(query: str, target_width: int, category: bool = False) -> tuple[dict, ...]:
    """
    Busca imágenes JPEG/PNG en Wikimedia Commons con autor y licencia (en caché por sesión).
    Descarta licencias no comerciales (NC), sin obras derivadas (ND) o sin licencia declarada.
    """
    params = dict(action="query", format="json", prop="imageinfo", iiprop="url|mime|size|extmetadata",
                  iiurlwidth=target_width,
                  iiextmetadatafilter="LicenseShortName|Artist|LicenseUrl|AttributionRequired|ImageDescription")
    if category:
        params.update(generator="categorymembers", gcmtitle=f"Category:{query}", gcmtype="file", gcmlimit=50)
    else:
        params.update(generator="search", gsrsearch=query, gsrnamespace=6, gsrlimit=10)
    resp = requests.get("https://commons.wikimedia.org/w/api.php", params=params, headers=_WIKIMEDIA_HEADERS, timeout=12)
    resp.raise_for_status()
    payload = resp.json()
    if "error" in payload:
        raise ValueError(payload["error"].get("code", "error de búsqueda"))
    pages = sorted(payload.get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
    results = []
    for page in pages:
        info = page.get("imageinfo", [{}])[0]
        img_url = info.get("thumburl") or info.get("url")
        mime = info.get("mime", "")
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        md = info.get("extmetadata", {})
        license_name = _strip_html(md.get("LicenseShortName", {}).get("value", ""))
        if not img_url or not ("image/jpeg" in mime or "image/png" in mime):
            continue
        if (width and width < 400) or (height and height < 300):
            continue
        if not license_name or _BLOCKED_LICENSE.search(license_name):
            continue
        results.append({
            "url": img_url,
            "title": page.get("title", ""),
            "description": _strip_html(md.get("ImageDescription", {}).get("value", ""))[:250],
            "page_url": info.get("descriptionurl", ""),
            "author": _strip_html(md.get("Artist", {}).get("value", "")) or "Autor desconocido",
            "license": license_name,
            "license_url": md.get("LicenseUrl", {}).get("value", ""),
            "attribution_required": md.get("AttributionRequired", {}).get("value", "true") != "false",
            "width": width,
            "height": height,
        })
    return tuple(results)


def _scene_archive_queries(
    prompt: str,
    keywords: Optional[str],
    decade: Optional[str],
    archive_queries: Optional[list[str]] = None,
    places: Optional[list[str]] = None,
) -> list[str]:
    """
    Consultas por escena, de más específica a más general: consultas bilingües del guion,
    palabras clave limpias con década, sin ella, simplificadas, y por último lugar + década.
    """
    raw_kw = re.sub(r"[,;]+", " ", (keywords or "")).strip()
    query = " ".join((raw_kw or _extract_keywords_from_prompt(prompt)).split())
    q_clean = query.lower()
    for es_term, en_term in _ARCHIVE_TRANSLATIONS.items():
        if es_term in q_clean:
            query = q_clean.replace(es_term, en_term)
            break
    queries = []
    for term in archive_queries or []:
        if term and term.strip():
            queries.append(term.strip())
            timeless = re.sub(r"\s+(?:1\d{3}|20\d{2})s?$", "", term.strip())
            if timeless != term.strip() and len(timeless.split()) >= 2:
                queries.append(timeless)
    if decade and decade not in query and not re.search(r"\b1[0-9]{3}s?\b", query):
        queries.append(f"{query} {decade}")
    if query:
        queries.append(query)
    words = query.split()
    if len(words) > 3:
        queries.append(" ".join(words[:3]))
    for place in places or []:
        queries.append(f"{place} {decade}" if decade else place)
    return list(dict.fromkeys(queries))


def _era_places(era: str) -> list[str]:
    """Lugares mencionados en era_setting (partes sin años), ej. 'Western Australian Outback'."""
    parts = [p.strip() for p in era.split(",")]
    return [p for p in parts if p and not re.search(r"\d", p)][:2]


def _download_candidate(meta: dict, output_path: Path, aspect_ratio: str, headers: Optional[dict] = None) -> Optional[dict]:
    try:
        dl = requests.get(meta["url"], headers=headers, timeout=15)
        if dl.status_code == 200 and len(dl.content) > 10000:
            output_path.write_bytes(dl.content)
            _normalize_image_to_resolution(output_path, aspect_ratio)
            return meta
    except Exception as e:
        logger.warning("Fallo al descargar candidato {}: {}", meta.get("url", "")[:80], e)
    return None


def _asset_key(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.hostname in {"upload.wikimedia.org", "thumb.wikimedia.org"}:
        if "/thumb/" in parsed.path:
            return parsed.path.replace("/thumb/", "/").rsplit("/", 1)[0]
        return parsed.path
    return url


def _is_url_available(url: str, seen_urls: Optional[set[str]], claim_lock: Optional[threading.Lock]) -> bool:
    if seen_urls is None:
        return True
    url = _asset_key(url)
    if claim_lock:
        with claim_lock:
            return url not in seen_urls
    return url not in seen_urls


def _claim_url(url: str, seen_urls: Optional[set[str]], claim_lock: Optional[threading.Lock]) -> bool:
    if seen_urls is None:
        return True
    url = _asset_key(url)
    if claim_lock:
        with claim_lock:
            if url in seen_urls:
                return False
            seen_urls.add(url)
            return True
    if url in seen_urls:
        return False
    seen_urls.add(url)
    return True


def _rank_archive(scene: Scene, candidates: list[dict]) -> list[dict]:
    queries = list(scene.archive_queries or [])
    keywords = scene.search_keywords or ""
    if scene.subject_name:
        queries.insert(0, scene.subject_name)
        keywords = ""  # El encuadre genérico no identifica a una persona.
    leads = [m for m in candidates if not scene.subject_name and m.get("article_query") in queries
             and m.get("article_title")]
    ranked = rank_wiki_images_for_scene([m for m in candidates if not m.get("article_query")],
                                        scene.narration_text, queries, keywords, scene.scene_id)
    ranked.extend(leads)
    return [meta for meta in ranked if not _archive_conflict(image_context(scene, "wikimedia_scene", meta))]


def _fetch_from_archive(
    search: Callable[[str], tuple[dict, ...]],
    label: str,
    queries: list[tuple[str, int]],
    output_path: Path,
    aspect_ratio: str = "16:9",
    index: int = 0,
    seen_urls: Optional[set[str]] = None,
    claim_lock: Optional[threading.Lock] = None,
    scene: Optional[Scene] = None,
) -> Optional[dict]:
    """
    Descarga un candidato válido de un archivo combinando varias consultas sin repetir URLs ya probadas.
    Si un candidato falla al descargar, salta hasta 3 candidatos siguientes antes de abandonar la fuente.
    """
    candidates: list[dict] = []
    local_seen: set[str] = set()
    if seen_urls is not None:
        index = 0
    for q, rotate in queries:
        found = list(search(q))
        if rotate and found:
            k = rotate % len(found)
            found = found[k:] + found[:k]
        for c in found:
            u = c["url"]
            if u not in local_seen and _is_url_available(u, seen_urls, claim_lock):
                local_seen.add(u)
                candidates.append(c)
        if scene and found:
            candidates = _rank_archive(scene, candidates)
        if len(candidates) > index + 2:
            break

    if index >= len(candidates):
        return None

    tried = 0
    for meta in candidates[index:]:
        if tried >= 3:
            break
        if not _claim_url(meta["url"], seen_urls, claim_lock):
            continue
        tried += 1
        logger.info("Descargando de {}: {} ({})", label, meta["title"], meta["license"])
        downloaded = _download_candidate(meta, output_path, aspect_ratio, headers=_WIKIMEDIA_HEADERS)
        if downloaded:
            return downloaded
    return None


def _fetch_from_wikimedia_commons(
    queries: list[tuple[str, int]],
    output_path: Path,
    aspect_ratio: str = "16:9",
    index: int = 0,
    seen_urls: Optional[set[str]] = None,
    claim_lock: Optional[threading.Lock] = None,
    scene: Optional[Scene] = None,
) -> Optional[dict]:
    target_width = ARCHIVE_WIDTH
    return _fetch_from_archive(
        lambda q: _wikimedia_search(q, target_width),
        "Wikimedia Commons",
        queries,
        output_path,
        aspect_ratio,
        index,
        seen_urls=seen_urls,
        claim_lock=claim_lock,
        scene=scene,
    )


_OPENVERSE_PUBLIC_DOMAIN = {"cc0", "pdm"}


@lru_cache(maxsize=256)
def _openverse_search(query: str) -> tuple[dict, ...]:
    """
    Busca en Openverse (Flickr Commons, bibliotecas y museos; sin cuenta) solo licencias que permiten
    uso comercial y modificación.
    """
    url = (
        f"https://api.openverse.org/v1/images/?q={urllib.parse.quote(query)}"
        f"&license_type=commercial,modification&page_size=10"
    )
    data = None
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=_WIKIMEDIA_HEADERS, timeout=20)
            if resp.status_code == 429 and attempt == 0:
                time.sleep(3)
                continue
            if resp.status_code == 200:
                data = resp.json()
            break
        except Exception as e:
            logger.warning("Fallo al consultar Openverse ('{}'): {}", query, e)
            break
    if not data:
        return ()
    results = []
    for x in data.get("results", []):
        if not x.get("url") or (x.get("filetype") or "jpg").lower() not in ("jpg", "jpeg", "png"):
            continue
        lic = (x.get("license") or "").lower()
        license_name = "Dominio público" if lic in _OPENVERSE_PUBLIC_DOMAIN else f"CC {lic.upper()} {x.get('license_version') or ''}".strip()
        results.append({
            "url": x["url"],
            "title": x.get("title") or "",
            "page_url": x.get("foreign_landing_url") or "",
            "author": x.get("creator") or "Autor desconocido",
            "license": license_name,
            "license_url": x.get("license_url") or "",
            "attribution_required": lic not in _OPENVERSE_PUBLIC_DOMAIN,
        })
    return tuple(results)


def _fetch_from_openverse(
    queries: list[tuple[str, int]],
    output_path: Path,
    aspect_ratio: str = "16:9",
    index: int = 0,
    seen_urls: Optional[set[str]] = None,
    claim_lock: Optional[threading.Lock] = None,
    scene: Optional[Scene] = None,
) -> Optional[dict]:
    return _fetch_from_archive(
        _openverse_search,
        "Openverse",
        queries,
        output_path,
        aspect_ratio,
        index,
        seen_urls=seen_urls,
        claim_lock=claim_lock,
        scene=scene,
    )


@lru_cache(maxsize=256)
def _pexels_search(query: str, orientation: str) -> tuple[dict, ...]:
    """Busca en Pexels API y retorna las fotos con su autor (en caché por sesión)."""
    api_key = getattr(settings, "PEXELS_API_KEY", "") or os.getenv("PEXELS_API_KEY", "")
    headers = {"Authorization": api_key, "User-Agent": "VideosEducativosBot/2.0 (educational documentary video)"}
    orient_param = f"&orientation={orientation}" if orientation else ""
    url = f"https://api.pexels.com/v1/search?query={urllib.parse.quote(query)}{orient_param}&per_page=5"
    try:
        resp = requests.get(url, headers=headers, timeout=8)
        if resp.status_code != 200:
            return ()
        photos = resp.json().get("photos", [])
    except Exception as e:
        logger.debug("Error en búsqueda Pexels ('{}'): {}", query, e)
        return ()
    results = []
    for p in photos:
        src = p.get("src", {})
        img_url = src.get("large2x") or src.get("large") or src.get("portrait") or src.get("original")
        if img_url:
            results.append({
                "url": img_url,
                "title": p.get("alt", ""),
                "page_url": p.get("url", ""),
                "author": p.get("photographer", ""),
                "license": "Pexels License",
                "license_url": "https://www.pexels.com/license/",
                "attribution_required": False,
            })
    return tuple(results)


def _fetch_from_pexels(
    prompt: str,
    keywords: str,
    output_path: Path,
    aspect_ratio: str = "16:9",
    index: int = 0,
    seen_urls: Optional[set[str]] = None,
    claim_lock: Optional[threading.Lock] = None,
    scene: Optional[Scene] = None,
) -> Optional[dict]:
    """
    Descarga un candidato de Pexels limpiando comas de keywords para evitar búsquedas rotas por nombres propios.
    """
    api_key = getattr(settings, "PEXELS_API_KEY", "") or os.getenv("PEXELS_API_KEY", "")
    if not api_key:
        logger.debug("Pexels API key no configurada (PEXELS_API_KEY). Saltando Pexels.")
        return None

    clean_phrases = [re.sub(r"[^\w\s-]", " ", part).strip() for part in (keywords or "").split(",")]
    clean_phrases = [" ".join(p.split()[:4]) for p in clean_phrases if p.strip()]
    extracted_prompt_query = _extract_keywords_from_prompt(prompt)

    query_candidates: list[str] = []
    for ph in clean_phrases:
        if ph and ph not in query_candidates:
            query_candidates.append(ph)
    if extracted_prompt_query and extracted_prompt_query not in query_candidates:
        query_candidates.append(extracted_prompt_query)

    target_orientation = "portrait" if aspect_ratio == "9:16" else "landscape"
    search_strategies: list[tuple[str, str]] = []
    if query_candidates:
        search_strategies.append((query_candidates[0], target_orientation))
        if len(query_candidates) > 1:
            search_strategies.append((query_candidates[1], target_orientation))
        search_strategies.append((query_candidates[0], ""))

    candidates: list[dict] = []
    local_seen: set[str] = set()
    if seen_urls is not None:
        index = 0
    for query, orientation in search_strategies:
        for c in _pexels_search(query, orientation):
            if scene and _archive_conflict(image_context(scene, "pexels", c)):
                continue
            u = c["url"]
            if u not in local_seen and _is_url_available(u, seen_urls, claim_lock):
                local_seen.add(u)
                candidates.append(c)
        if len(candidates) > index + 1:
            break
    if index >= len(candidates):
        return None

    logger.info("Descargando candidato #{} de Pexels para '{}'...", index + 1, query_candidates[0] if query_candidates else extracted_prompt_query)
    tried = 0
    for meta in candidates[index:]:
        if tried >= 2:
            break
        if not _claim_url(meta["url"], seen_urls, claim_lock):
            continue
        tried += 1
        dl = _download_candidate(meta, output_path, aspect_ratio)
        if dl:
            return dl
    return None


@lru_cache(maxsize=64)
def _nasa_search(query: str) -> tuple[dict, ...]:
    resp = requests.get("https://images-api.nasa.gov/search", headers=BROWSER_HEADERS, timeout=12,
                        params={"q": query, "media_type": "image", "page_size": 20})
    resp.raise_for_status()
    results = []
    for record in resp.json().get("collection", {}).get("items", []):
        if not record.get("data"):
            continue
        data = record["data"][0]
        identifier, center = data.get("nasa_id"), data.get("center")
        description = _strip_html(data.get("description") or "")
        if (not identifier or not center or data.get("secondary_creator") or data.get("photographer")
                or re.search(r"copyright|©|courtesy|all rights reserved", description, re.I)):
            continue
        url = next((link.get("href") for link in record.get("links", [])
                    if link.get("render") == "image" and "~medium.jpg" in (link.get("href") or "")), None)
        if url:
            results.append(dict(url=url, title=data.get("title") or identifier, description=description[:250],
                                page_url=f"https://images.nasa.gov/details/{identifier}", author=f"NASA/{center}",
                                license="NASA Media Usage Guidelines", attribution_required=True))
    return tuple(results)


def _generate_procedural_fallback_image(scene_id: int, prompt: str, output_path: Path, aspect_ratio: str = "16:9") -> bool:
    """
    Genera un fondo procedural (gradiente oscuro) como último recurso para que el montaje no se rompa.
    El control de calidad (src/quality_gate.py) lo detecta y bloquea la publicación.
    """
    try:
        from PIL import Image, ImageDraw
        target_w, target_h = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
        img = Image.new("RGB", (target_w, target_h), (12, 16, 24))
        draw = ImageDraw.Draw(img)

        color_palettes = [
            ((15, 23, 42), (30, 41, 59)),
            ((24, 24, 27), (39, 39, 42)),
            ((10, 18, 30), (20, 35, 60)),
            ((28, 15, 19), (45, 20, 25)),
            ((18, 22, 25), (32, 44, 48)),
            ((25, 20, 15), (42, 32, 22)),
        ]
        top_col, bot_col = color_palettes[scene_id % len(color_palettes)]

        for y in range(target_h):
            factor = y / float(target_h)
            r = int(top_col[0] * (1 - factor) + bot_col[0] * factor)
            g = int(top_col[1] * (1 - factor) + bot_col[1] * factor)
            b = int(top_col[2] * (1 - factor) + bot_col[2] * factor)
            draw.line([(0, y), (target_w, y)], fill=(r, g, b))

        output_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(output_path, format="PNG")
        raw_source_path(output_path).unlink(missing_ok=True)
        logger.warning("Fondo procedural generado como salvaguarda para escena #{:03d}: {}", scene_id, output_path.name)
        return True
    except Exception as e:
        logger.error("Error al generar fondo procedural: {}", e)
        return False


_SOURCE_LIMITS = {
    "archive_catalog": 1,
    "archive_reserve": 2,
    "wikimedia_category": 2,
    "wikipedia_article": 2,
    "wikimedia_topic": 1,
    "wikimedia_scene": 2,
    "openverse": 1,
    "pexels": 1,
    "nasa": 1,
    "cloudflare_ai": 2,
    "fal": 1,
    "imagen": 1,
    "pollinations": 2,
}
MAX_AUDIT_ROUNDS = 8
REPAIR_BONUS = {
    "wikimedia_category": 2,
    "wikipedia_article": 2,
    "wikimedia_topic": 2,
    "wikimedia_scene": 2,
    "openverse": 2,
    "cloudflare_ai": 2,
    "pollinations": 3,
}

FetchFn = Callable[[Path, int], Optional[dict]]


def _ai_meta(provider_name: str, ok: bool) -> Optional[dict]:
    return {"title": "", "author": provider_name, "license": "Generada por IA", "attribution_required": False} if ok else None


def _archive_terms_list(visual_contract: Optional[object]) -> list[str]:
    raw = getattr(visual_contract, "archive_search_terms", None)
    if not raw:
        return []
    if isinstance(raw, str):
        return [p.strip() for p in re.split(r"[,;]+", raw) if p.strip()]
    return [str(p).strip() for p in raw if str(p).strip()]


def _fetch_from_wiki_pool(
    ranked_candidates: list[dict],
    output_path: Path,
    aspect_ratio: str,
    index: int,
    seen_urls: set[str],
    claim_lock: Optional[threading.Lock] = None,
) -> Optional[dict]:
    tried = 0
    for meta in ranked_candidates:
        if tried >= 3:
            break
        if not _claim_url(meta["url"], seen_urls, claim_lock):
            continue
        tried += 1
        logger.info("Descargando de Wikipedia: {} ({})", meta["title"], meta["license"])
        downloaded = _download_candidate(meta, output_path, aspect_ratio, headers=_WIKIMEDIA_HEADERS)
        if downloaded:
            return downloaded
    return None


def _tells_itself(scene: Scene) -> bool:
    """La cuenta atrás y el veredicto llevan su propio rótulo: solo tienen foto si el guion eligió una. Buscarla traía imágenes que no venían a cuento."""
    return not scene.archive_file and (scene.part or "").startswith(("cuenta", "veredicto"))


def _catalog_for(scene: Scene, catalog: Optional[list[dict]]) -> list[dict]:
    """Las fotos del guion que valen para esta escena: antes de la respuesta, ninguna que la dé; en un ranking, las de su puesto."""
    place = re.fullmatch(r"puesto (\d+)", scene.part or "")
    if scene.hide:
        return [e for e in catalog or [] if not e["code"].startswith("A") and not gives_away(scene.hide, f"{e['title']} {e.get('label', '')}", loose=True)]
    return [e for e in catalog or [] if not place or e.get("item") in (None, int(place[1]))]


def _build_source_plan(
    scene: Scene,
    provider: Optional[str],
    aspect_ratio: str,
    visual_contract: Optional[object],
    topic_seed: Optional[int],
    wiki_pool: Optional[list[dict]] = None,
    seen_urls: Optional[set[str]] = None,
    claim_lock: Optional[threading.Lock] = None,
    catalog: Optional[list[dict]] = None,
) -> list[tuple[str, FetchFn]]:
    """
    Define el orden de fuentes para una escena:
    Foto asignada por el guion -> resto de fuentes de archivo -> reserva del protagonista -> stock e IA.
    Categoría biográfica si procede -> Wikipedia -> NASA -> Wikimedia por escena y por tema -> Openverse.
    Solo si no exige archivo: Pexels -> Cloudflare Workers AI -> Fal/Imagen/Pollinations.
    """
    selected_provider = (provider or settings.IMAGE_PROVIDER).lower()
    shot_type = scene.shot_type or "macro_detail"
    prompt = scene.visual_prompt
    keywords = scene.search_keywords or ""
    cohesive_prompt = _build_cohesive_prompt(prompt, visual_contract, shot_type=shot_type, aspect_ratio=aspect_ratio)
    scene_seed = (topic_seed + scene.scene_id * 31) if topic_seed is not None else None
    url_tracker = seen_urls if seen_urls is not None else set()

    era = getattr(visual_contract, "era_setting", "") or ""
    year = re.search(r"\b(1[0-9]{3})s?\b", era)
    decade = f"{int(year.group(1)) // 10 * 10}s" if year else None
    topic_terms = _archive_terms_list(visual_contract)

    plan: list[tuple[str, FetchFn]] = []
    catalog = _catalog_for(scene, catalog)
    if scene.hide:
        wiki_pool = [e for e in wiki_pool or [] if not _archive_conflict(image_context(scene, "wikipedia_article", e))]

    assigned = next((e for e in catalog or [] if scene.archive_file and e["title"] == scene.archive_file), None)
    if assigned:
        # Ya está reservada para esta escena desde el guion: no hay que buscarla ni disputarla.
        plan.append(("archive_catalog", lambda out, i: _download_candidate(assigned, out, aspect_ratio, headers=_WIKIMEDIA_HEADERS)))

    category = biography_category(scene.subject_name or "", scene.narration_text, scene.archive_queries or [],
                                  getattr(visual_contract, "wikipedia_titles", None) or [])
    if category:
        width = 1080 if aspect_ratio == "9:16" else 1920
        plan.append(("wikimedia_category", lambda out, i: _fetch_from_archive(
            lambda q: _wikimedia_search(q, width, category=True), "Commons por categoría",
            [(category, 0)], out, aspect_ratio, i, url_tracker, claim_lock, scene,
        )))

    # 1. Imágenes reales curadas de artículos de Wikipedia (ES + EN)
    if wiki_pool:
        ranked_wiki = _rank_archive(scene, wiki_pool)
        plan.append((
            "wikipedia_article",
            lambda out, i, rw=ranked_wiki: _fetch_from_wiki_pool(rw, out, aspect_ratio, i, url_tracker, claim_lock),
        ))

    space_queries = [(q, 0) for q in (scene.archive_queries or [keywords])
                     if re.search(r"\b(nasa|apollo|lunar|moon|galaxy|nebula|hubble|astronomy|telescope|solar system)\b", q, re.I)]
    if space_queries:
        plan.append(("nasa", lambda out, i: _fetch_from_archive(
            _nasa_search, "NASA", space_queries[:2], out, aspect_ratio, i, url_tracker, claim_lock, scene
        )))

    # 2. Antes del tema general, buscar el objeto o lugar concreto de la escena.
    scene_queries = [
        (q, 0) for q in _scene_archive_queries(prompt, keywords, decade, scene.archive_queries, _era_places(era))
    ]
    plan.append((
        "wikimedia_scene",
        lambda out, i: _fetch_from_wikimedia_commons(
            scene_queries, out, aspect_ratio, index=i, seen_urls=url_tracker, claim_lock=claim_lock, scene=scene
        ),
    ))

    # 3. Wikimedia por tema y Openverse.
    if topic_terms:
        clean_kw = re.sub(r"[,;]+", " ", keywords).strip()
        scene_word = " ".join(clean_kw.split()[:2])
        topic_queries: list[tuple[str, int]] = []
        if scene_word:
            topic_queries.append((f"{topic_terms[0]} {scene_word}".strip(), 0))
        for term in topic_terms[:3]:
            topic_queries.append((term, scene.scene_id - 1))
        plan.append((
            "wikimedia_topic",
            lambda out, i, tq=topic_queries: _fetch_from_wikimedia_commons(
                tq, out, aspect_ratio, index=i, seen_urls=url_tracker, claim_lock=claim_lock, scene=scene
            ),
        ))

    plan.append((
        "openverse",
        lambda out, i, sq=scene_queries: _fetch_from_openverse(
            sq, out, aspect_ratio, index=i, seen_urls=url_tracker, claim_lock=claim_lock, scene=scene
        ),
    ))
    reserve = [e for e in catalog or [] if e["code"].startswith("A")
               and not _archive_conflict(image_context(scene, "archive_reserve", e))]
    if reserve:
        plan.append(("archive_reserve", lambda out, i: _fetch_from_wiki_pool(reserve, out, aspect_ratio, i, url_tracker, claim_lock)))
    if requires_archive(scene):
        return plan

    # 4. Pexels API (stock contemporáneo atemporal)
    plan.append((
        "pexels",
        lambda out, i: _fetch_from_pexels(
            prompt, keywords, out, aspect_ratio=aspect_ratio, index=i, seen_urls=url_tracker, claim_lock=claim_lock,
            scene=scene,
        ),
    ))

    # 6. Cloudflare Workers AI (FLUX gratuito para huecos narrativos sin archivo)
    if (getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID", "")) and (
        getattr(settings, "CLOUDFLARE_API_TOKEN", "") or os.getenv("CLOUDFLARE_API_TOKEN", "")
    ):
        remedy_cf = f"{cohesive_prompt}, clean composition, authentic period detail, no modern objects, no text, no watermark"

        def _cloudflare_fetch(out: Path, i: int) -> Optional[dict]:
            p = cohesive_prompt if i == 0 else remedy_cf
            return _ai_meta("Cloudflare Workers AI", _generate_with_cloudflare_ai(p, out, aspect_ratio=aspect_ratio))

        plan.append(("cloudflare_ai", _cloudflare_fetch))

    # 7. Fal.ai Flux-Schnell
    if selected_provider == "fal" or (settings.IMAGE_API_KEY and settings.IMAGE_API_KEY.startswith("fal_")):
        plan.append(("fal", lambda out, i: _ai_meta("Fal.ai Flux", _generate_with_fal(cohesive_prompt, out, aspect_ratio=aspect_ratio))))

    # 8. Google Imagen
    if selected_provider == "imagen" or (settings.IMAGE_API_KEY and "AIza" in settings.IMAGE_API_KEY):
        plan.append(("imagen", lambda out, i: _ai_meta("Google Imagen", _generate_with_google_imagen(cohesive_prompt, out, aspect_ratio=aspect_ratio))))

    # 9. Pollinations (FLUX) si tiene clave y saldo activo
    if _pollinations_key():
        remedy_prompt = f"{cohesive_prompt}, clean frame, no watermarks, no logos, no text"

        def _pollinations(out: Path, i: int) -> Optional[dict]:
            if i == 0:
                ok = _generate_with_pollinations_flux(cohesive_prompt, out, aspect_ratio=aspect_ratio, seed=scene_seed)
            else:
                remedy_seed = (scene_seed + 101 * i) if scene_seed is not None else None
                ok = _generate_with_pollinations_flux(remedy_prompt, out, aspect_ratio=aspect_ratio, seed=remedy_seed)
            return _ai_meta("Pollinations", ok)

        plan.append(("pollinations", _pollinations))

    return plan


def _fetch_next_candidate(state: dict, output_path: Path) -> Optional[str]:
    """
    Descarga el siguiente candidato del plan de fuentes de la escena.
    Retorna el nombre de la fuente (y deja sus metadatos en state["meta"]) o None si no quedan candidatos.
    """
    plan = state["plan"]
    while state["pos"] < len(plan):
        name, fetch = plan[state["pos"]]
        tries = state["tries"].get(name, 0)
        if tries >= _SOURCE_LIMITS[name] + state.get("bonus", {}).get(name, 0):
            state["pos"] += 1
            continue
        state["tries"][name] = tries + 1
        try:
            meta = fetch(output_path, tries)
        except Exception as e:
            logger.warning("Fuente '{}' falló para escena #{:03d}: {}", name, state["idx"], e)
            meta = None
        if meta is not None and output_path.exists() and output_path.stat().st_size > 10000:
            state["meta"] = meta
            return name
        state["pos"] += 1
    return None


def _previous_signature(scene: Scene, aspect_ratio: str) -> str:
    key = f"qa3|{aspect_ratio}|{scene.visual_prompt}|{scene.narration_text}|{scene.subject_name}|{scene.shot_type}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _prompt_signature(scene: Scene, aspect_ratio: str) -> str:
    key = f"qa4|{_previous_signature(scene, aspect_ratio)}|{scene.archive_queries}|{scene.search_keywords}"
    if scene.archive_file:
        key += f"|{scene.archive_file}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]


def _collect_wiki_pool(
    topic: Optional[str],
    visual_contract: Optional[object],
    aspect_ratio: str,
    scenes: Optional[list[Scene]] = None,
) -> list[dict]:
    terms: list[str] = []
    for t in (getattr(visual_contract, "wikipedia_titles", None) or []):
        if t and str(t).strip() not in terms:
            terms.append(str(t).strip())
    for t in _archive_terms_list(visual_contract):
        if t not in terms:
            terms.append(t)
    if topic and topic.strip() not in terms:
        terms.append(topic.strip())
    queries = [q for scene in scenes or [] if not scene.subject_name for q in (scene.archive_queries or [])[:2]]
    target_width = ARCHIVE_WIDTH
    try:
        pool = fetch_wikipedia_article_images(terms, target_width=target_width)
        pool.extend(scene_article_leads(queries, target_width))
        if pool:
            logger.info("Pool de imágenes curadas en Wikipedia (ES/EN): {} candidatas.", len(pool))
        return pool
    except Exception as e:
        logger.debug("No se pudo construir pool de Wikipedia: {}", e)
        return []


def fetch_single_scene_with_query(
    scene: Scene,
    query: str,
    output_path: Path,
    aspect_ratio: str = "9:16",
    visual_contract: Optional[object] = None,
    use_ai: bool = False,
) -> Optional[dict]:
    """
    Busca o genera una imagen para una única escena usando una consulta manual del usuario
    (usado por el inspector de escenas de la interfaz y CLI --search-scene).
    Retorna {"source": ..., "meta": ...} o None.
    """
    clean_query = (query or "").strip() or (scene.search_keywords or scene.visual_prompt)
    if use_ai:
        prompt = f"{clean_query}. {_build_cohesive_prompt(scene.visual_prompt, visual_contract, shot_type=scene.shot_type, aspect_ratio=aspect_ratio)}"
        if _generate_with_cloudflare_ai(prompt, output_path, aspect_ratio=aspect_ratio):
            return {"source": "cloudflare_ai", "meta": _ai_meta("Cloudflare Workers AI", True)}
        if _pollinations_key() and _generate_with_pollinations_flux(prompt, output_path, aspect_ratio=aspect_ratio):
            return {"source": "pollinations", "meta": _ai_meta("Pollinations", True)}
        return None

    target_w = ARCHIVE_WIDTH
    search_scene = scene.model_copy(update={"archive_queries": [clean_query], "search_keywords": clean_query})
    wiki_pool = fetch_wikipedia_article_images([clean_query], target_width=target_w)
    if wiki_pool:
        ranked = _rank_archive(search_scene, wiki_pool)
        meta = _fetch_from_wiki_pool(ranked, output_path, aspect_ratio, 0, set())
        if meta:
            return {"source": "wikipedia_article", "meta": meta}

    q_list = [(clean_query, 0)]
    for source_name, fn in (
        ("wikimedia_scene", lambda: _fetch_from_wikimedia_commons(q_list, output_path, aspect_ratio, scene=search_scene)),
        ("openverse", lambda: _fetch_from_openverse(q_list, output_path, aspect_ratio, scene=search_scene)),
        ("pexels", lambda: _fetch_from_pexels(clean_query, clean_query, output_path, aspect_ratio=aspect_ratio,
                                            scene=search_scene)),
    ):
        meta = fn()
        if meta:
            return {"source": source_name, "meta": meta}
    return None


def generate_images_for_scenes(
    scenes: List[Scene],
    output_dir: Optional[Path] = None,
    provider: Optional[str] = None,
    topic: Optional[str] = None,
    aspect_ratio: str = "16:9",
    visual_contract: Optional[object] = None,
    repair: bool = False,
    catalog: Optional[list[dict]] = None,
) -> List[Path]:
    """
    Obtiene y audita visualmente una imagen por escena en output_dir/scene_{idx:03d}.png.
    Con repair=True rehace únicamente las escenas no aprobadas ampliando sus límites.
    """
    target_dir = output_dir or settings.IMAGES_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    total = len(scenes)
    workers = getattr(settings, "CONCURRENT_IMAGE_WORKERS", 4)
    qa_enabled = getattr(settings, "ENABLE_IMAGE_QA_GATEKEEPER", True)
    era = getattr(visual_contract, "era_setting", "") if visual_contract else ""
    topic_terms = _archive_terms_list(visual_contract)
    topic_label = topic or (topic_terms[0] if topic_terms else "")
    logger.info("Iniciando obtención de {} imágenes (Workers: {}, Formato: {}, Tema: '{}')...", total, workers, aspect_ratio, topic or "General")

    manifest = load_manifest(target_dir)
    cache_manifest = load_manifest(settings.IMAGES_DIR) if target_dir != settings.IMAGES_DIR else manifest
    entries: dict[int, dict] = {}
    to_fetch: list[int] = []
    to_audit: set[int] = set()

    for idx, scene in enumerate(scenes, start=1):
        filename = f"scene_{idx:03d}.png"
        img_path = target_dir / filename
        sig = _prompt_signature(scene, aspect_ratio)
        cached = manifest["scenes"].get(str(idx), {})
        shared = cache_manifest["scenes"].get(str(idx), {})
        shared_path = settings.IMAGES_DIR / filename

        if _tells_itself(scene) and cached.get("audit") != "approved":
            _generate_procedural_fallback_image(idx, scene.visual_prompt, img_path, aspect_ratio=aspect_ratio)
            entries[idx] = keep(cached, {"prompt_sig": sig, "source": "procedural", "audit": "graphic", "reason": "", "issues": []})
            continue
        legacy = repair and cached.get("prompt_sig") == _previous_signature(scene, aspect_ratio)
        if img_path.exists() and img_path.stat().st_size > 10000 and (
                cached.get("prompt_sig") == sig or legacy or (repair and cached.get("source") == "manual")):
            logger.info("Reutilizando imagen en caché para escena #{:03d} (auditoría previa: {})", idx, cached.get("audit"))
            entries[idx] = cached
            if legacy and cached.get("source") != "manual":
                cached["prompt_sig"] = sig
                if cached.get("audit") == "approved":
                    cached["audit"] = "pending"
        elif shared_path.exists() and shared_path.stat().st_size > 10000 and shared.get("prompt_sig") == sig:
            shutil.copy2(shared_path, img_path)
            shared_raw = raw_source_path(shared_path)
            dst_raw = raw_source_path(img_path)
            if shared_raw.exists():
                shutil.copy2(shared_raw, dst_raw)
            else:
                dst_raw.unlink(missing_ok=True)
            logger.info("Reutilizando imagen de assets/images/ para escena #{:03d} (auditoría previa: {})", idx, shared.get("audit"))
            entries[idx] = _shared_entry(shared)
        else:
            entries[idx] = keep(cached, {"prompt_sig": sig, "source": None, "audit": "pending", "reason": "", "issues": []})
            to_fetch.append(idx)
            continue
        entry = entries[idx]
        context = image_context(scene, entry.get("source"), entry.get("credit") or {})
        conflict = _archive_conflict({**context, "reason": entry.get("reason")}, topic_label)
        if conflict:
            logger.warning("Escena #{:03d}: descartando imagen en caché: {}", idx, conflict)
            entry.update(audit="rejected", reason=conflict, issues=["ARCHIVE_CONFLICT"], impact=0)
        if entry.get("audit") in ("rejected", "duplicate", "no_source"):
            to_fetch.append(idx)
        elif entries[idx].get("audit") != "approved":
            to_audit.add(idx)

    paths = {idx: target_dir / f"scene_{idx:03d}.png" for idx in range(1, total + 1)}
    topic_seed = int(hashlib.sha1(topic.lower().strip().encode("utf-8")).hexdigest(), 16) % 500000 if topic else 12345
    wiki_pool = None

    states = {}
    shared_claimed_urls: set[str] = set()
    claim_lock = threading.Lock()
    for e in entries.values():
        prev_u = (e.get("credit") or {}).get("url")
        if prev_u:
            shared_claimed_urls.add(_asset_key(prev_u))
    assigned_files = {scene.archive_file for scene in scenes if scene.archive_file}
    shared_claimed_urls.update(_asset_key(e["url"]) for e in catalog or [] if e["title"] in assigned_files)

    def _prepare_retry(idx: int) -> None:
        nonlocal wiki_pool
        if wiki_pool is None:
            wiki_pool = _collect_wiki_pool(topic, visual_contract, aspect_ratio, scenes)
        plan = _build_source_plan(
            scenes[idx - 1], provider, aspect_ratio, visual_contract, topic_seed,
            wiki_pool=wiki_pool, seen_urls=shared_claimed_urls, claim_lock=claim_lock, catalog=catalog,
        )
        state = {"idx": idx, "pos": 0, "tries": {}, "plan": plan}
        saved = entries[idx].get("cascade")
        if saved:
            names = [name for name, _ in plan]
            state["pos"] = names.index(saved["source"]) if saved.get("source") in names else 0
            state["tries"] = dict(saved.get("tries", {}))
            state["meta"] = entries[idx].get("credit")
            if repair:
                # Reabrir fuentes agotadas sin gastar las ocho rondas en las dos primeras.
                state["pos"] = 0
                state["bonus"] = {
                    name: min(extra, state["tries"].get(name, 0))
                    for name, extra in REPAIR_BONUS.items()
                }
        states[idx] = state

    def _fetch_worker(idx: int) -> tuple[int, Optional[str]]:
        scene = scenes[idx - 1]
        state = states[idx]
        logger.info("[{}/{}] Buscando candidato para Escena #{:03d} (Plano: '{}'): '{}...'", idx, total, idx, scene.shot_type, scene.visual_prompt[:60])
        source = _fetch_next_candidate(state, paths[idx])
        if source is None and state.get("meta") is not None:
            return idx, "keep"
        if source is None:
            _generate_procedural_fallback_image(idx, scene.visual_prompt, paths[idx], aspect_ratio=aspect_ratio)
        return idx, source

    vision_down = False
    for round_no in range(1, MAX_AUDIT_ROUNDS + 1):
        if to_fetch:
            for i in to_fetch:
                if i not in states:
                    _prepare_retry(i)
            logger.info("Ronda {}/{}: descargando candidatos para {} escena(s)...", round_no, MAX_AUDIT_ROUNDS, len(to_fetch))
            with ThreadPoolExecutor(max_workers=workers) as executor:
                for future in as_completed([executor.submit(_fetch_worker, i) for i in to_fetch]):
                    idx, source = future.result()
                    if source == "keep":
                        continue
                    if source is None:
                        entries[idx].update(source="procedural", audit="no_source", reason="Ninguna fuente entregó un candidato", issues=[])
                    else:
                        entries[idx].update(source=source, credit=states[idx]["meta"], audit="pending", reason="", issues=[])
                        to_audit.add(idx)

        retry: set[int] = set()
        candidates = {i: p for i, p in paths.items() if entries[i]["audit"] not in ("no_source", "graphic")}
        for dup, orig in find_duplicates(candidates).items():
            entries[dup].update(audit="duplicate", reason=f"Duplicado de la escena {orig}", issues=["DUPLICATE"])
            to_audit.discard(dup)
            retry.add(dup)

        if to_audit:
            if not qa_enabled:
                for i in to_audit:
                    entries[i].update(audit="disabled", reason="Auditoría de visión deshabilitada")
            elif vision_down:
                for i in to_audit:
                    entries[i].update(audit="unaudited", reason="Visión no disponible (fail-closed)")
            else:
                items = [
                    {"idx": i, "path": paths[i],
                     **image_context(scenes[i - 1], entries[i].get("source"), entries[i].get("credit") or {})}
                    for i in sorted(to_audit)
                ]
                verdicts = audit_images_batch(items, era=era, topic=topic_label)
                if verdicts is not None:
                    verdicts = vote_on_doubtful(items, verdicts, era=era, topic=topic_label)
                if verdicts is None:
                    vision_down = True
                    verdicts = {}
                    for i in to_audit:
                        entries[i].update(audit="unaudited", reason="Visión no disponible (fail-closed)")
                for i, (approved, reason, issues, impact) in verdicts.items():
                    entries[i].update(audit="approved" if approved else "rejected", reason=reason, issues=issues, impact=impact)
                    if not approved:
                        retry.add(i)
        to_audit = set()

        to_fetch = sorted(i for i in retry if i not in states or states[i]["pos"] < len(states[i]["plan"]))
        if not to_fetch:
            break

    for i, state in states.items():
        plan = state["plan"]
        entries[i]["cascade"] = {
            "source": plan[state["pos"]][0] if state["pos"] < len(plan) else None,
            "tries": state["tries"],
        }
    manifest = {"topic": topic, "aspect_ratio": aspect_ratio, "scenes": {str(i): e for i, e in entries.items()}}
    save_manifest(target_dir, manifest)

    image_paths = [paths[i] for i in range(1, total + 1)]
    statuses = [e["audit"] for e in entries.values() if e["audit"] != "graphic"]
    logger.info(
        "Imágenes listas: {} aprobadas, {} sin aprobar ({}).",
        statuses.count("approved") + statuses.count("disabled"),
        len(statuses) - statuses.count("approved") - statuses.count("disabled"),
        ", ".join(f"#{i}:{e['audit']}" for i, e in sorted(entries.items()) if e["audit"] not in ("approved", "disabled", "graphic")) or "ninguna",
    )
    return image_paths

"""Dirección de cámara y anotaciones en coordenadas del archivo, antes de los rótulos."""
import io
import json
import math
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.image_generator import raw_source_path
from src.job_version import digest
from src.logger import logger
from src.quality_gate import load_manifest
from src.script_generator import Scene

_MAP = re.compile(r"\b(maps?|mapas?|carte|atlas|chart|viajes|tierra ?firme|cartograf[ií]a)\b", re.I)
_PAPER = re.compile(r"\b(documento?s?|manuscripts?|manuscritos?|newspaper|periódico|portada|"
                    r"pergamino|titular|headline|book cover|printed page|decreto)\b", re.I)

# Viajes de Alonso de Ojeda, 914 x 524. Seguir solo la línea roja ya impresa,
# desde el extremo oriental del mapa hasta la entrada del lago de Maracaibo.
_OJEDA = "4ef6ae03e4b7c4e6f8c9203b54e47d22b4f326252663ed46759d091215da5ca9"
_COAST = [(913, 393), (810, 417), (730, 435), (639, 456), (631, 448), (620, 438),
          (610, 430), (600, 424), (590, 418), (580, 407), (555, 395), (565, 387),
          (564, 382), (509, 385), (501, 394), (495, 394), (471, 384), (463, 384),
          (442, 389), (438, 379), (428, 368), (413, 363), (403, 355), (391, 352),
          (390, 362), (387, 368), (371, 376), (370, 387)]


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    kind: str = Field(pattern="^route$")
    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    cue: str = Field(min_length=1)
    points: list[tuple[float, float]] = Field(min_length=2, max_length=256)


@dataclass(frozen=True)
class Motion:
    kind: str
    duration: float
    reveal: float = 0
    points: tuple = ()
    cue: str = ""


def _ocr_words(path: Path) -> list:
    if os.name != "nt":
        return []
    script = Path(__file__).parent / "templates/read_document.ps1"
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
                                 str(script), str(path.resolve())], capture_output=True, timeout=12,
                                encoding="utf-8", errors="replace", check=True)
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Documento sin lectura local: {} ({})", path.name, type(exc).__name__)
        return []


def _key(word):
    return re.sub(r"^\W+|\W+$", "", word.casefold())


def _detail_anchor(image):
    # Enfocar textura local en vez de dirigir la cámara al centro en todos los planos.
    edges = ImageOps.grayscale(image).resize((96, 96)).filter(ImageFilter.FIND_EDGES)
    def score(point):
        x, y = point
        return ImageStat.Stat(edges.crop((x-14, y-14, x+14, y+14))).mean[0]
    candidates = [(x, y) for x in (48, 30, 66) for y in (44, 28, 60)]
    x, y = max(candidates, key=score)
    return x/96, y/96


def plan_scene(scene: Scene, image: Path, title: str, words: list, start: float):
    duration = float(scene.duration or 6)
    if duration < 1.5 or not image.is_file():
        return None
    hints = f"{title} {scene.search_keywords or ''} {scene.visual_prompt}".replace("_", " ")
    raw = raw_source_path(image)
    source = raw if raw.is_file() and raw.stat().st_size > 10000 else image
    spoken = [token for w in scene.narration_text.split() if (token := _key(w))]

    def cue_time(cue, lead):
        time = next((w["start"] - start for w in words if start <= w["start"] < start + duration
                     and _key(w.get("text") or w.get("word", "")) == cue), None)
        if time is None:
            time = duration * spoken.index(cue) / len(spoken)
        return max(.12, min(time - lead, duration - 1.35))

    sidecar = image.with_suffix(".motion.json")
    if sidecar.exists() or _MAP.search(hints):
        checksum = digest(source)
        if sidecar.exists():
            try:
                route = Route.model_validate_json(sidecar.read_bytes())
            except (OSError, ValidationError):
                logger.warning("Anotación inválida en {}; se omite.", sidecar.name)
                return None
            cue = _key(route.cue)
            points = tuple(route.points)
            if (route.sha256 != checksum or any(not 0 <= v <= 1 for p in points for v in p)
                    or len(set(points)) < 2):
                logger.warning("Ruta obsoleta o fuera del mapa: {}", sidecar.name)
                return None
        elif checksum == _OJEDA:
            cue = next((w for w in ("laguna", "maracaibo", "costas", "costa") if w in spoken), "")
            points = tuple((x/914, y/524) for x, y in _COAST)
        else:
            logger.debug("Mapa sin recorrido revisado: {}", image.name)
            return None
        if cue and cue in spoken:
            return Motion("route", duration, cue_time(cue, min(duration * .43, 2.4)), points, cue)
        return None
    if _PAPER.search(hints):
        matches = {}
        for item in _ocr_words(source):
            if not item:
                continue
            token = _key(item["text"])
            if token in spoken and (len(token) >= 6 or (len(token) >= 3 and token == _key(scene.highlight_word or ""))):
                matches.setdefault(token, []).append(item["box"])
        for cue in [_key(scene.highlight_word or ""), *spoken]:
            if len(matches.get(cue, [])) != 1:
                continue
            x, y, right, bottom = matches[cue][0]
            if .04 <= x < right <= .96 and .06 <= y < bottom <= .64 and right - x >= .045:
                return Motion("underline", duration, cue_time(cue, .38),
                              ((x, y), (right, bottom)), cue)
        return None
    if source != image:
        return None
    if (scene.subject_name and scene.shot_type in ("medium_action", "dramatic_close_up")
            or re.search(r"\b(portrait|retrato|busto)\b", title, re.I)):
        return Motion("depth", duration)
    if scene.shot_type == "macro_detail" and "shot_type" in scene.model_fields_set:
        return Motion("detail", duration)
    return None


def plan_motion(scenes, images, subtitles):
    entries = load_manifest(images[0].parent).get("scenes", {})
    words = []
    blocks = subtitles.with_suffix(".blocks.json") if subtitles else None
    if blocks and blocks.is_file():
        try:
            words = [w for b in json.loads(blocks.read_text(encoding="utf8")) for w in b["words"]
                     if isinstance(w.get("start"), (int, float)) and isinstance(w.get("text"), str)]
        except (KeyError, ValueError, TypeError, AttributeError, OSError):
            logger.warning("Sin marcas de palabras; se estima el instante por posición en la frase.")
    plans = {}
    start = 0
    for i, (sc, image) in enumerate(zip(scenes, images)):
        entry = entries.get(str(sc.scene_id), {})
        title = (entry.get("credit") or {}).get("title", "")
        plan = plan_scene(sc, image, title, words, start)
        if plan:
            plans[i] = plan
        start += float(sc.duration or 6)
    return plans


def trace(points, progress):
    """Recorrido a velocidad uniforme, independiente de la densidad de vértices."""
    remaining = math.fsum(math.dist(a, b) for a, b in zip(points, points[1:])) * progress
    line = [points[0]]
    for a, b in zip(points, points[1:]):
        distance = math.dist(a, b)
        if distance > remaining:
            line.append(tuple(x + (y-x)*remaining/distance for x, y in zip(a, b)))
            break
        line.append(b)
        remaining -= distance
    return line


def _ease(t):
    t = min(1, max(0, t))
    return t*t*(3 - 2*t)


class Plate:
    """Una lámina por plano. El reloj es local y no depende del orden de los fotogramas."""
    def __init__(self, path, plan, size):
        self.plan = plan
        self.size = size
        with Image.open(path) as src:
            self.photo = src.convert("RGB")
        if plan.kind in ("detail", "depth") and self.photo.size != size:
            self.photo = ImageOps.fit(self.photo, size)
        self.center = (.5, .4)
        if plan.kind == "detail":
            self.center = _detail_anchor(self.photo)
        if plan.kind == "depth":
            # Máscara óptica suave: no segmentar siluetas ni reconstruir píxeles del rostro.
            self.soft = self.photo.filter(ImageFilter.GaussianBlur(7))
            mask = Image.new("L", (160, 160))
            ImageDraw.Draw(mask).ellipse((23, 0, 137, 137), fill=255)
            self.mask = mask.filter(ImageFilter.GaussianBlur(13)).resize(size)

    def frame(self, t):
        w, h = self.size
        plan = self.plan
        u = _ease(t / plan.duration)
        if plan.kind in ("depth", "detail"):
            def push(photo, zoom):
                x, y = self.center
                scale = 1 / zoom
                return photo.transform(self.size, Image.Transform.AFFINE,
                    (scale, 0, w*x*(1-scale), 0, scale, h*y*(1-scale)), Image.Resampling.BILINEAR)
            if plan.kind == "detail":
                return push(self.photo, 1 + .26*u)
            return Image.composite(push(self.photo, 1 + .115*u), push(self.soft, 1.06 - .045*u), self.mask)

        route = plan.kind == "route"
        margin = .94 if route else 1
        scale = min(w/self.photo.width, h/self.photo.height) * margin * (1 + (.045 if route else .075)*u)
        sw, sh = round(self.photo.width*scale), round(self.photo.height*scale)
        left, top = (w-sw)//2, (h-sh)//2
        photo = self.photo.resize((sw, sh), Image.Resampling.BILINEAR)
        points = [(x*sw, y*sh) for x, y in plan.points]
        span = min(plan.duration - plan.reveal - .35, 3.8 if route else .64)
        progress = _ease((t - plan.reveal)/span)
        if progress > 0:
            draw = ImageDraw.Draw(photo, "RGBA")
            if route:
                line = trace(points, progress)
                draw.line(line, fill="#412514", width=10, joint="curve")
                draw.line(line, fill="#ffce68", width=5, joint="curve")
                draw.circle(line[-1], radius=10, fill="#fff4ce", outline="#412514", width=4)
            else:
                (x, y), (right, bottom) = points
                end = x + (right-x)*progress
                draw.rectangle((x, y, end, bottom+4), fill=(235, 167, 48, 80))
                draw.line((x, bottom+7, end, bottom+7), fill="#9c471b", width=5)
        frame = Image.new("RGB", (w, h), "#11110f")
        frame.paste(photo, (left, top))
        return frame

    def jpeg(self, t):
        buffer = io.BytesIO()
        self.frame(t).save(buffer, format="JPEG", quality=94, subsampling=0)
        return buffer.getvalue()

"""
Módulo de Integración Oficial y Publicación con Buffer GraphQL API.
Permite publicar simultáneamente videos verticales (Shorts, Reels, TikTok) en:
1. YouTube Shorts (con título, descripción, categoría y privacidad)
2. Instagram Reels (con gancho, caption completo, feed habilitado y hashtags)
3. TikTok (con copy viral y hashtags de tendencia)

El usuario solo provee su BUFFER_ACCESS_TOKEN y este módulo descubre automáticamente
los canales conectados y ejecuta las publicaciones con sus metadatos específicos.
"""
import base64
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import time
from typing import Dict, List, Optional
import requests

from src.config import settings
from src.job_version import digest
from src.logger import logger
from src.social_copywriter import SocialBundle, youtube_description
from src.video_assembler import _detect_video_encoder

BUFFER_GRAPHQL_ENDPOINT = "https://api.buffer.com"
BUFFER_UPLOADS = "https://uploads.buffer.com/uploads"
FACEBOOK_REEL_S = 90
PART_BYTES = 16 * 1024 * 1024  # Buffer admite 100 MB por parte; así un corte solo repite una parte pequeña


import subprocess

UPLOAD_LIMIT_MB = 22  # tope de la API de GitHub, desde donde Buffer lee el video
FULL_HD_RATE = 1_400_000  # por debajo de esta tasa, 1080p se llena de bloques y 720p se ve mejor


def _video_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return float(out.stdout.strip() or 0)


def _get_upload_ready_video(video_path: Path) -> Path:
    """
    Copia para las redes que aprovecha todo el peso admitido. Conserva 1080p siempre que la duración lo permita
    (hasta unos dos minutos). Con el chip de Intel, VMAF 95 frente al 86 de la antigua copia a 720p, y en la mitad de tiempo.
    """
    size_mb = video_path.stat().st_size / (1024 * 1024)
    if size_mb <= UPLOAD_LIMIT_MB:
        return video_path

    opt_path = video_path.parent / f"{video_path.stem}_web.mp4"
    # Un remontaje puede conservar nombre, tamaño e incluso fecha del máster.
    stamp = opt_path.with_suffix(".sha256")
    master_hash = f"{digest(video_path)} v2".encode("ascii")
    if (opt_path.is_file() and stamp.is_file() and stamp.read_bytes() == master_hash
            and opt_path.stat().st_size <= UPLOAD_LIMIT_MB * 1024 * 1024 and _is_readable_video(opt_path)):
        return opt_path
    stamp.unlink(missing_ok=True)
    opt_path.unlink(missing_ok=True)  # restos de un intento fallido (p. ej. disco lleno)

    rate = int((UPLOAD_LIMIT_MB - .8) * 8 * 1024 * 1024 / max(1.0, _video_seconds(video_path))) - 200_000
    full = rate >= FULL_HD_RATE
    scale = [] if full else ["-vf", "scale='if(gt(iw,ih),-2,720)':'if(gt(iw,ih),720,-2)'"]
    label = "1080p" if full else "720p"
    encoders = [["-c:v", "libx264", "-preset", "faster", "-pix_fmt", "yuv420p"]]
    if _detect_video_encoder() == "h264_qsv":
        encoders.insert(0, ["-c:v", "h264_qsv", "-preset", "veryslow", "-look_ahead", "1", "-look_ahead_depth", "40", "-pix_fmt", "nv12"])
    logger.info("Preparando la copia para redes en {} ({:.0f} MB en origen)...", label, size_mb)
    for encoder in encoders:
        for target in (rate, int(rate * .86)):  # la segunda, si el codificador se pasó del peso
            res = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(video_path), *scale, *encoder, "-b:v", str(target), "-maxrate", str(int(target * 1.8)),
                 "-bufsize", str(target * 3), "-c:a", "copy", "-movflags", "+faststart", str(opt_path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if res.returncode or not _is_readable_video(opt_path):
                logger.warning("No se pudo comprimir con {}: {}", encoder[1], res.stderr.decode(errors="ignore")[-250:])
                break
            new_mb = opt_path.stat().st_size / (1024 * 1024)
            if new_mb <= UPLOAD_LIMIT_MB:
                stamp.write_bytes(master_hash)
                logger.success("Copia para redes lista: {} y {:.1f} MB.", label, new_mb)
                return opt_path
        opt_path.unlink(missing_ok=True)
    return video_path


def _is_readable_video(path: Path) -> bool:
    """True si FFmpeg puede leer la duración del archivo (descarta MP4 truncados)."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    return probe.returncode == 0 and bool(probe.stdout.strip())


def _cdn_repo() -> str:
    return os.getenv("GITHUB_CDN_REPO", "") or "simonbermudez480-prog/video-assets"


def _get_gh_cli_token() -> Optional[str]:
    """Obtiene el token activo de la sesión local de gh CLI, o None si no está disponible."""
    gh_path = shutil.which("gh")
    if not gh_path:
        return None
    try:
        res = subprocess.run(
            [gh_path, "auth", "token"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        tok = (res.stdout or "").strip()
        return tok if res.returncode == 0 and tok else None
    except Exception:
        return None


def _is_buffer_readable_url(url: str) -> bool:
    """Comprueba que la URL pública responda con binario descargable y no con una página HTML."""
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        resp = requests.head(url, headers=headers, allow_redirects=True, timeout=15)
        if resp.status_code == 405:
            resp = requests.get(
                url,
                headers={**headers, "Range": "bytes=0-0"},
                allow_redirects=True,
                stream=True,
                timeout=15,
            )
            resp.close()
        ctype = (resp.headers.get("Content-Type") or "").lower()
        return resp.status_code in (200, 206) and "text/html" not in ctype
    except requests.RequestException:
        return False


def _upload_to_github_api(
    target_path: Path,
    token: str,
    source_label: str = "GITHUB_CDN_TOKEN",
) -> Optional[str]:
    """
    Sube el video al repo de alojamiento con la API de contenidos de GitHub.
    Falla rápido en HTTP 401/403 (token vencido o sin permiso Contents: write) y reintenta fallos de red.
    """
    repo = _cdn_repo()
    dest_filename = f"{target_path.stem}.mp4"
    api_url = f"https://api.github.com/repos/{repo}/contents/{dest_filename}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        existing = requests.get(api_url, headers=headers, params={"ref": "main"}, timeout=30)
        if existing.status_code in (401, 403):
            reason = (
                "token vencido o inválido"
                if existing.status_code == 401
                else f"token sin permiso 'Contents: Read and write' sobre {repo}"
            )
            logger.warning("GitHub API rechazó {} (HTTP {}): {}.", source_label, existing.status_code, reason)
            return None

        payload = {
            "message": f"Upload {dest_filename} for Buffer delivery",
            "content": base64.b64encode(target_path.read_bytes()).decode("ascii"),
            "branch": "main",
        }
        if existing.status_code == 200:
            payload["sha"] = existing.json().get("sha")

        uploaded = False
        for attempt in range(2):
            try:
                resp = requests.put(api_url, headers=headers, json=payload, timeout=300)
            except requests.RequestException as exc:
                if attempt == 0:
                    logger.warning("Corte de red subiendo con {} ({}); reintentando...", source_label, exc)
                    time.sleep(3.0)
                    continue
                logger.warning("Fallo al subir con {} tras reintento: {}", source_label, exc)
                return None

            if resp.status_code in (200, 201):
                uploaded = True
                break
            if resp.status_code in (401, 403):
                reason = (
                    "token vencido o inválido"
                    if resp.status_code == 401
                    else f"token sin permiso 'Contents: Read and write' sobre {repo}"
                )
                logger.warning("GitHub API rechazó subida con {} (HTTP {}): {}.", source_label, resp.status_code, reason)
                return None
            if attempt == 0 and resp.status_code in (400, 500, 502, 503, 504):
                logger.warning("GitHub API devolvió HTTP {} con {}; reintentando en 3s...", resp.status_code, source_label)
                time.sleep(3.0)
                continue
            logger.warning("GitHub API rechazó la subida con {} (HTTP {}): {}", source_label, resp.status_code, resp.text[:200])
            return None

        if not uploaded:
            return None

        direct_url = f"https://raw.githubusercontent.com/{repo}/main/{dest_filename}"
        for _ in range(12):
            try:
                if requests.head(direct_url, timeout=20).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(5)
        logger.success("Video hosteado en GitHub ({}) para Buffer: {}", source_label, direct_url)
        return direct_url
    except Exception as e:
        logger.warning("Fallo al subir con la API de GitHub ({}): {}", source_label, e)
        return None


def _upload_to_github_cdn(target_path: Path) -> Optional[str]:
    """
    Sube el video al repositorio público de alojamiento para obtener una URL directa
    de raw.githubusercontent.com. Intenta primero GITHUB_CDN_TOKEN, luego la sesión de gh CLI
    por API (sin clonar el repo), y por último el clon git de gh CLI.
    """
    token = os.getenv("GITHUB_CDN_TOKEN", "").strip()
    if token:
        url = _upload_to_github_api(target_path, token, "GITHUB_CDN_TOKEN")
        if url:
            return url

    gh_token = _get_gh_cli_token()
    if gh_token and gh_token != token:
        logger.info("Intentando subida a GitHub API usando la sesión activa de gh CLI...")
        url = _upload_to_github_api(target_path, gh_token, "gh CLI")
        if url:
            return url

    try:
        gh_path = shutil.which("gh")
        if not gh_path:
            return None

        cdn_dir = settings.TEMP_DIR / "video_assets_cdn"
        if not cdn_dir.exists():
            res_clone = subprocess.run(
                ["gh", "repo", "clone", _cdn_repo(), str(cdn_dir)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            if res_clone.returncode != 0 and not cdn_dir.exists():
                return None
        else:
            subprocess.run(["git", "-C", str(cdn_dir), "pull", "origin", "main"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        dest_filename = f"{target_path.stem}.mp4"
        dest_file = cdn_dir / dest_filename
        shutil.copy2(target_path, dest_file)

        subprocess.run(["git", "-C", str(cdn_dir), "add", dest_filename], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "-C", str(cdn_dir), "commit", "-m", f"Upload {dest_filename} for Buffer delivery"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        push_res = subprocess.run(["git", "-C", str(cdn_dir), "push", "origin", "main"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        if push_res.returncode == 0:
            direct_url = f"https://raw.githubusercontent.com/{_cdn_repo()}/main/{dest_filename}"
            logger.success("Video hosteado en GitHub CDN para Buffer: {}", direct_url)
            return direct_url
    except Exception as e:
        logger.warning("Fallo al alojar en GitHub CDN (intentando alternativa): {}", e)

    return None


def upload_video_to_public_host(video_path: Path) -> str:
    """
    Sube el video a un servicio de almacenamiento temporal público con HTTPS directo,
    cumpliendo con el requerimiento de Buffer de acceder al archivo vía URL.
    """
    target_path = _get_upload_ready_video(video_path)
    logger.info("Alojando video ({:.2f} MB) para entrega a Buffer...", target_path.stat().st_size / (1024 * 1024))

    # 1. Intento primario: GitHub CDN oficial del usuario (token o gh CLI)
    gh_url = _upload_to_github_cdn(target_path)
    if gh_url:
        return gh_url

    ua_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    }

    # 2. Intento secundario: Litterbox (catbox.moe con retención de 24 horas)
    try:
        logger.info("Enviando archivo a Litterbox (24h)...")
        with open(target_path, "rb") as f:
            data = {"reqtype": "fileupload", "time": "24h"}
            files = {"fileToUpload": (f"{target_path.stem}.mp4", f, "video/mp4")}
            resp = requests.post(
                "https://litterbox.catbox.moe/resources/internals/api.php",
                data=data,
                files=files,
                headers=ua_headers,
                timeout=300
            )
        body = (resp.text or "").strip()
        if resp.status_code == 200 and body.startswith("http"):
            if _is_buffer_readable_url(body):
                logger.success("Video hosteado temporalmente en Litterbox: {}", body)
                return body
            logger.warning("Litterbox devolvió URL no descargable directamente por Buffer: {}", body[:160])
        else:
            logger.warning("Litterbox rechazó la subida (HTTP {}): {}", resp.status_code, body[:160])
    except Exception as e:
        logger.warning("Fallo al subir a Litterbox: {}.", e)

    raise RuntimeError(
        "No fue posible alojar el video en un servidor temporal público para Buffer (GitHub CDN y Litterbox fallaron)."
    )


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BufferPublisher:
    """Gestiona la publicación automatizada en múltiples redes a través de Buffer GraphQL API."""

    def __init__(self, token: Optional[str] = None):
        self.token = token or getattr(settings, "BUFFER_ACCESS_TOKEN", "")
        if not self.token:
            raise ValueError("No se ha configurado BUFFER_ACCESS_TOKEN en el entorno ni en Settings.")
        
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json"
        }
        self._cached_channels: Optional[Dict[str, Dict[str, str]]] = None
        self._due: Optional[datetime] = None  # fecha de publicación; sin ella sale al momento

    def _post_with_retry(self, json_data: dict, timeout: int = 45, max_retries: int = 3) -> requests.Response:
        """Envía una petición POST a Buffer GraphQL con reintentos automáticos ante cortes SSL o conexión."""
        for attempt in range(max_retries):
            try:
                resp = requests.post(BUFFER_GRAPHQL_ENDPOINT, headers=self.headers, json=json_data, timeout=timeout)
                return resp
            except (requests.exceptions.SSLError, requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
                if attempt == max_retries - 1:
                    logger.error("Error persistente al conectar con Buffer API tras {} intentos: {}", max_retries, e)
                    raise
                logger.warning(
                    "Fallo transitorio de conexión con Buffer API (intento {}/{}): {}. Reintentando en 2.5s...",
                    attempt + 1, max_retries, e
                )
                time.sleep(2.5)

    def _organization(self) -> str:
        resp = self._post_with_retry(json_data={"query": "{account{organizations{id}}}"}, timeout=20)
        if resp.status_code != 200:
            raise RuntimeError(f"Error al conectar con Buffer API (HTTP {resp.status_code}): {resp.text}")
        orgs = ((resp.json().get("data") or {}).get("account") or {}).get("organizations")
        if not orgs:
            raise RuntimeError(f"No se encontraron organizaciones para la cuenta de Buffer: {resp.text}")
        return orgs[0]["id"]

    def upload_file(self, path: Path) -> str:
        """Entrega el archivo a Buffer por partes y devuelve su identificador. Así no hace falta alojarlo en otro sitio."""
        size = path.stat().st_size
        fields = {"filename": f"{path.stem[:80]}.mp4", "organizationId": self._organization()}
        headers = {"Authorization": f"Bearer {self.token}", "Tus-Resumable": "1.0.0"}
        logger.info("Enviando el video completo a Buffer ({:.0f} MB)...", size / 1024 ** 2)
        created = requests.post(BUFFER_UPLOADS, timeout=60, headers={
            **headers, "Upload-Length": str(size),
            "Upload-Metadata": ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in fields.items())})
        if created.status_code != 201:
            raise RuntimeError(f"Buffer no admitió el archivo (HTTP {created.status_code}): {created.text[:200]}")
        place, offset, failures = created.headers["Location"], 0, 0
        with path.open("rb") as stream:
            while True:
                stream.seek(offset)
                part = stream.read(PART_BYTES)
                try:
                    answer = requests.patch(place, timeout=300, data=part, headers={
                        **headers, "Upload-Offset": str(offset), "Content-Type": "application/offset+octet-stream"})
                    if answer.status_code == 200:
                        return answer.json()["id"]
                    if answer.status_code == 204:
                        offset, failures = offset + len(part), 0
                        logger.info("Progreso de envío a Buffer: {}%", offset * 100 // size)
                        continue
                    problem = f"HTTP {answer.status_code}: {answer.text[:200]}"
                    if answer.status_code < 500 and answer.status_code != 409:
                        raise RuntimeError(f"Buffer rechazó el video ({problem})")
                except requests.RequestException as exc:
                    problem = str(exc)
                failures += 1
                if failures > 4:
                    raise RuntimeError(f"Buffer dejó de responder durante el envío ({problem})")
                logger.warning("Corte al enviar a Buffer ({}). Se retoma en {} s.", problem[:120], 2 ** failures)
                time.sleep(2 ** failures)
                # Tras un corte, Buffer dice hasta dónde llegó.
                state = requests.head(place, headers=headers, timeout=60)
                offset = int(state.headers.get("Upload-Offset", offset))

    def get_channels(self) -> Dict[str, Dict[str, str]]:
        """Descubre automáticamente los canales y cuentas vinculadas en la organización de Buffer."""
        if self._cached_channels is not None:
            return self._cached_channels

        org_id = self._organization()

        q_channels = f"""
        query {{
          channels(input: {{ organizationId: "{org_id}" }}) {{
            id
            name
            service
            serviceId
            displayName
          }}
        }}
        """
        resp_ch = self._post_with_retry(json_data={"query": q_channels}, timeout=20)
        channels_list = resp_ch.json().get("data", {}).get("channels", [])

        discovered = {}
        for ch in channels_list:
            service = ch.get("service", "").lower()
            discovered[service] = ch

        self._cached_channels = discovered
        logger.info("Canales detectados en Buffer: {}", ", ".join(discovered.keys()).upper())
        return discovered

    def _when(self, mode: str) -> Dict[str, str]:
        return {"mode": "customScheduled", "dueAt": _iso(self._due)} if self._due else {"mode": mode}

    def _execute_create_post(self, variables: dict) -> Dict[str, any]:
        """Ejecuta la mutación createPost en Buffer GraphQL."""
        mutation = """
        mutation CreatePost($input: CreatePostInput!) {
          createPost(input: $input) {
            __typename
            ... on PostActionSuccess {
              post {
                id
                status
                text
              }
            }
            ... on MutationError {
              message
            }
          }
        }
        """
        resp = self._post_with_retry(
            json_data={"query": mutation, "variables": variables},
            timeout=45
        )
        data = resp.json()
        result = data.get("data", {}).get("createPost", {})
        typename = result.get("__typename", "")

        if typename == "PostActionSuccess":
            post_data = result.get("post", {})
            # Sin fecha, Buffer lo envía enseguida y `results.sync` comprueba después si llegó.
            when = {"status": "scheduled", "due_at": _iso(self._due)} if self._due else {"status": "success"}
            return {**when, "post_id": post_data.get("id"), "post_status": post_data.get("status"), "message": None}
        else:
            err_msg = result.get("message") or f"Error GraphQL: {typename}"
            return {
                "status": "error",
                "message": err_msg,
            }

    def publish_youtube(
        self,
        channel_id: str,
        video: Dict[str, str] | str,
        bundle: SocialBundle,
        share_mode: str = "shareNow",
        privacy: str = "public",
        ai_generated: bool = False,
    ) -> Dict[str, any]:
        """Publica el video en YouTube Shorts con metadatos optimizados."""
        logger.info("Buffer: Enviando video a YouTube Shorts...")
        yt = bundle.youtube_shorts
        description_text = youtube_description(yt)

        valid_privacy = privacy if privacy in ["public", "private", "unlisted"] else "public"
        mode_val = "shareNow" if share_mode == "shareNow" else "addToQueue"
        save_draft = (share_mode == "draft")

        variables = {
            "input": {
                "channelId": channel_id,
                "text": description_text,
                **self._when(mode_val),
                "schedulingType": "automatic",
                "saveToDraft": save_draft,
                "needsApproval": False,
                "assets": [{"video": {"url": video} if isinstance(video, str) else video}],
                "metadata": {
                    "youtube": {
                        "title": yt.title,
                        "privacy": valid_privacy,
                        "categoryId": "27",  # Educación
                        "isAiGenerated": ai_generated,
                    }
                }
            }
        }
        res = self._execute_create_post(variables)
        if (
            res.get("status") != "success"
            and mode_val == "shareNow"
            and "maximum number of posts" in str(res.get("message", "")).lower()
        ):
            logger.warning("Buffer: límite diario de YouTube alcanzado (2/día); reintentando en cola programada (addToQueue)...")
            variables["input"]["mode"] = "addToQueue"
            retry_res = self._execute_create_post(variables)
            if retry_res.get("status") == "success":
                retry_res["message"] = "Programado en cola de Buffer (límite diario de YouTube alcanzado)"
            res = retry_res
        res["title"] = yt.title
        return res

    def publish_instagram(
        self,
        channel_id: str,
        video: Dict[str, str] | str,
        bundle: SocialBundle,
        share_mode: str = "shareNow",
        ai_generated: bool = False,
        allow_first_comment: Optional[bool] = None,
        trial: bool = False,
    ) -> Dict[str, any]:
        """Publica el video en Instagram Reels con caption completo y hashtags. De prueba, lo ve primero quien no sigue la cuenta."""
        logger.info("Buffer: Enviando video a Instagram Reels...")
        ig = bundle.instagram_reels
        full_caption = f"{ig.caption}\n\n{' '.join(ig.hashtags)}"

        mode_val = "shareNow" if share_mode == "shareNow" else "addToQueue"
        save_draft = (share_mode == "draft")
        send_first_comment = getattr(settings, "BUFFER_ALLOW_FIRST_COMMENT", True) if allow_first_comment is None else allow_first_comment
        ig_meta_payload = {
            "shouldShareToFeed": True,
            "type": "reel",
            "isAiGenerated": ai_generated,
        }
        if trial:
            # «manual»: el que gane lo comparte el usuario desde Instagram, no lo decide la red.
            ig_meta_payload.update(shouldShareToFeed=False, trialReelGraduationStrategy="manual")
        if send_first_comment and bundle.youtube_shorts.pinned_comment:
            ig_meta_payload["firstComment"] = bundle.youtube_shorts.pinned_comment

        variables = {
            "input": {
                "channelId": channel_id,
                "text": full_caption,
                **self._when(mode_val),
                "schedulingType": "automatic",
                "saveToDraft": save_draft,
                "needsApproval": False,
                "assets": [{"video": {"url": video} if isinstance(video, str) else video}],
                "metadata": {
                    "instagram": ig_meta_payload
                }
            }
        }
        res = self._execute_create_post(variables)
        ig_meta = variables["input"]["metadata"]["instagram"]
        if res.get("status") != "success" and "firstComment" in ig_meta and "paid plan" in str(res.get("message", "")).lower():
            # El plan gratuito de Buffer no admite primer comentario: sin este reintento se pierde todo el post
            logger.warning("Buffer: el primer comentario requiere plan de pago; publicando Instagram sin él...")
            ig_meta.pop("firstComment")
            res = self._execute_create_post(variables)
        res["hook"] = ig.hook_line
        return res

    def publish_tiktok(
        self,
        channel_id: str,
        video: Dict[str, str] | str,
        bundle: SocialBundle,
        share_mode: str = "shareNow",
        ai_generated: bool = False,
    ) -> Dict[str, any]:
        """Publica el video en TikTok con copy corto y hashtags virales."""
        logger.info("Buffer: Enviando video a TikTok...")
        tk = bundle.tiktok
        full_caption = f"{tk.caption} {' '.join(tk.hashtags)}"

        mode_val = "shareNow" if share_mode == "shareNow" else "addToQueue"
        save_draft = (share_mode == "draft")

        variables = {
            "input": {
                "channelId": channel_id,
                "text": full_caption,
                **self._when(mode_val),
                "schedulingType": "automatic",
                "saveToDraft": save_draft,
                "needsApproval": False,
                "assets": [{"video": {"url": video} if isinstance(video, str) else video}],
                "metadata": {
                    "tiktok": {
                        "title": tk.hook,
                        "isAiGenerated": ai_generated,
                    }
                }
            }
        }
        res = self._execute_create_post(variables)
        res["hook"] = tk.hook
        return res

    def publish_facebook(self, channel_id: str, video: Dict[str, str] | str, bundle: SocialBundle, share_mode: str = "shareNow", seconds: float = 60.0) -> Dict[str, any]:
        """Publica en la página de Facebook: como Reel si cabe en 90 segundos y, si no, como video."""
        logger.info("Buffer: Enviando video a Facebook...")
        ig = bundle.instagram_reels
        return self._execute_create_post({"input": {
            "channelId": channel_id,
            "text": f"{ig.caption}\n\n{' '.join(ig.hashtags[:3])}",
            **self._when("shareNow" if share_mode == "shareNow" else "addToQueue"),
            "schedulingType": "automatic",
            "saveToDraft": share_mode == "draft",
            "needsApproval": False,
            "assets": [{"video": {"url": video} if isinstance(video, str) else video}],
            "metadata": {"facebook": {"type": "reel" if seconds <= FACEBOOK_REEL_S else "post"}},
        }})

    def publish_all_platforms(
        self,
        video_path: Path,
        bundle: SocialBundle,
        platforms: Optional[List[str]] = None,
        share_mode: Optional[str] = None,
        privacy: Optional[str] = None,
        ai_generated: bool = False,
        publish_at: Optional[datetime] = None,
        trial: bool = False,
    ) -> Dict[str, any]:
        """
        Orquesta la subida pública del video y publica automáticamente en todas las
        redes solicitadas conectadas en Buffer.
        """
        selected_mode = share_mode or getattr(settings, "BUFFER_SHARE_MODE", "shareNow")
        selected_privacy = privacy or getattr(settings, "YOUTUBE_PRIVACY_STATUS", "public")

        target_platforms = [p.lower() for p in (platforms or ["youtube", "instagram", "tiktok"])]
        if "all" in target_platforms:
            target_platforms = ["youtube", "instagram", "tiktok"]

        channels = self.get_channels()
        try:
            video = {"id": self.upload_file(video_path)}
        except (RuntimeError, OSError) as exc:
            logger.warning("{} Se usa el alojamiento de reserva.", exc)
            video = {"url": upload_video_to_public_host(video_path)}
        self._due = publish_at

        results = {
            "mode": "customScheduled" if publish_at else selected_mode,
            "platforms": {}
        }

        # 1. YouTube Shorts
        if "youtube" in target_platforms:
            if "youtube" in channels:
                yt_id = channels["youtube"]["id"]
                res = self.publish_youtube(yt_id, video, bundle, share_mode=selected_mode, privacy=selected_privacy,
                                           ai_generated=ai_generated)
                results["platforms"]["youtube"] = res
                if res.get("status") in ("success", "scheduled"):
                    logger.success("Buffer -> YouTube Shorts publicado exitosamente! (Post ID: {})", res.get("post_id"))
                else:
                    logger.error("Buffer -> Error publicando en YouTube Shorts: {}", res.get("message"))
            else:
                logger.warning("No se encontró canal de YouTube conectado en tu cuenta de Buffer.")
                results["platforms"]["youtube"] = {"status": "not_connected", "message": "Canal no conectado en Buffer"}

        # 2. Instagram Reels
        if "instagram" in target_platforms:
            if "instagram" in channels:
                ig_id = channels["instagram"]["id"]
                res = self.publish_instagram(ig_id, video, bundle, share_mode=selected_mode, ai_generated=ai_generated, trial=trial)
                results["platforms"]["instagram"] = res
                if res.get("status") in ("success", "scheduled"):
                    logger.success("Buffer -> Instagram Reels publicado exitosamente! (Post ID: {})", res.get("post_id"))
                else:
                    logger.error("Buffer -> Error publicando en Instagram Reels: {}", res.get("message"))
            else:
                logger.warning("No se encontró cuenta de Instagram conectada en tu cuenta de Buffer.")
                results["platforms"]["instagram"] = {"status": "not_connected", "message": "Cuenta no conectada en Buffer"}

        # 3. TikTok
        if "tiktok" in target_platforms:
            if "tiktok" in channels:
                tk_id = channels["tiktok"]["id"]
                res = self.publish_tiktok(tk_id, video, bundle, share_mode=selected_mode, ai_generated=ai_generated)
                results["platforms"]["tiktok"] = res
                if res.get("status") in ("success", "scheduled"):
                    logger.success("Buffer -> TikTok publicado exitosamente! (Post ID: {})", res.get("post_id"))
                else:
                    logger.error("Buffer -> Error publicando en TikTok: {}", res.get("message"))
            else:
                logger.warning("No se encontró cuenta de TikTok conectada en tu cuenta de Buffer.")
                results["platforms"]["tiktok"] = {"status": "not_connected", "message": "Cuenta no conectada en Buffer"}

        # 4. Facebook
        if "facebook" in target_platforms:
            if "facebook" in channels:
                res = self.publish_facebook(channels["facebook"]["id"], video, bundle, share_mode=selected_mode, seconds=_video_seconds(video_path))
                results["platforms"]["facebook"] = res
                if res.get("status") in ("success", "scheduled"):
                    logger.success("Buffer -> Facebook recibido. (Post ID: {})", res.get("post_id"))
                else:
                    logger.error("Buffer -> Error publicando en Facebook: {}", res.get("message"))
            else:
                results["platforms"]["facebook"] = {"status": "not_connected", "message": "No hay ninguna página de Facebook conectada en Buffer."}

        return results

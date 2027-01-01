"""
YouTube sin intermediarios: la cuenta se conecta una vez desde la aplicación y desde entonces los videos
se suben, se programan y se consultan con la API oficial.
"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time
from typing import List, Optional

from google.auth.exceptions import GoogleAuthError, RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload
from oauthlib.oauth2 import OAuth2Error

from src.config import CACHE_DIR, ROOT_DIR, settings
from src.logger import logger

# Subir videos, leer su estado y sus cifras y saber en qué segundo se va la gente; nada más de la cuenta.
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.readonly", "https://www.googleapis.com/auth/yt-analytics.readonly"]
SECRETS_FILE = ROOT_DIR / settings.YOUTUBE_CLIENT_SECRET_FILE
TOKEN_FILE = ROOT_DIR / settings.YOUTUBE_TOKEN_FILE
CHANNEL_FILE = CACHE_DIR / "youtube.json"  # nombre del canal conectado, para enseñarlo en la aplicación
WATCH_URL = "https://youtu.be/{}"
RECONNECT = "YouTube pide que vuelvas a conectar la cuenta. Hazlo en Ajustes."
CHUNK_BYTES = 4 * 1024 * 1024
MAX_RETRIES = 5
_REASONS = {
    "uploadLimitExceeded": "YouTube no admite más videos hoy en este canal. Prueba mañana.",
    "quotaExceeded": "Se agotó el cupo diario de la API de YouTube. Prueba mañana.",
    "rateLimitExceeded": "YouTube recibió demasiadas peticiones seguidas. Prueba en unos minutos.",
    "youtubeSignupRequired": "Esa cuenta de Google no tiene un canal de YouTube. Crea el canal o conecta la cuenta que lo tiene.",
    "accessNotConfigured": "Falta activar «YouTube Data API v3» en tu proyecto de Google. El enlace está en Ajustes.",
    "authError": RECONNECT,
    "insufficientPermissions": RECONNECT,
}


class NotConnected(RuntimeError):
    """Falta el permiso del usuario; el mensaje dice qué hacer."""


def is_connected() -> bool:
    return TOKEN_FILE.is_file()


def _save(credentials: Credentials) -> None:
    tmp = TOKEN_FILE.with_suffix(".json.tmp")
    tmp.write_text(credentials.to_json(), encoding="utf-8")
    tmp.replace(TOKEN_FILE)


def service(name: str = "youtube", version: str = "v3"):
    """Cliente de YouTube, o de sus estadísticas, con el permiso guardado. Publicar nunca abre el navegador: eso solo lo hace `connect`."""
    if not is_connected():
        raise NotConnected("YouTube no está conectado. Conéctalo en Ajustes.")
    try:
        credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
        if not credentials.valid:
            credentials.refresh(Request())
            _save(credentials)
    except (RefreshError, ValueError) as exc:
        logger.warning("El permiso de YouTube ya no vale: {}", exc)
        raise NotConnected(RECONNECT) from exc
    return build(name, version, credentials=credentials, cache_discovery=False)


def connect() -> str:
    """Pide permiso en el navegador y lo guarda. Devuelve el nombre del canal."""
    if not SECRETS_FILE.is_file():
        raise NotConnected("Falta la clave de Google. Sigue los pasos de Ajustes.")
    logger.info("Abriendo el navegador. Elige la cuenta de tu canal y pulsa Permitir.")
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"  # si falta una casilla se explica abajo, en vez de fallar con un aviso técnico
    done = "Listo. YouTube ya está conectado: puedes cerrar esta pestaña y volver a Videos Educativos."
    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(SECRETS_FILE), SCOPES)
        credentials = flow.run_local_server(port=0, timeout_seconds=300, success_message=done, authorization_prompt_message="",
                                            access_type="offline", prompt="consent")
    except (AttributeError, GoogleAuthError, OAuth2Error) as exc:  # sin respuesta en cinco minutos, o cancelado
        raise NotConnected("No llegó el permiso de Google. Vuelve a intentarlo.") from exc
    except ValueError as exc:
        raise NotConnected("Esa clave no es de una aplicación de escritorio. Descárgala otra vez siguiendo los pasos de Ajustes.") from exc
    if not set(SCOPES) <= set(credentials.granted_scopes or credentials.scopes or []):
        raise NotConnected("Falta un permiso. Vuelve a conectar y marca las tres casillas.")
    channels = build("youtube", "v3", credentials=credentials, cache_discovery=False).channels()
    try:
        found = channels.list(part="snippet", mine=True).execute().get("items") or []
    except HttpError as exc:
        raise NotConnected(explain(exc)) from exc
    if not found:
        raise NotConnected(_REASONS["youtubeSignupRequired"])
    _save(credentials)
    title = found[0]["snippet"]["title"]
    CHANNEL_FILE.parent.mkdir(parents=True, exist_ok=True)
    CHANNEL_FILE.write_text(json.dumps({"channel": title}, ensure_ascii=False), encoding="utf-8")
    return title


def explain(error: Exception) -> str:
    """Motivo de YouTube en lenguaje llano."""
    if not isinstance(error, HttpError):
        return str(error)
    try:
        details = json.loads(error.content.decode("utf-8"))["error"]
        reason = (details.get("errors") or [{}])[0].get("reason", "")
        return _REASONS.get(reason) or f"YouTube rechazó el video: {details.get('message') or reason or error.resp.status}"
    except (ValueError, KeyError, AttributeError, TypeError):
        return f"YouTube rechazó el video (HTTP {error.resp.status})."


def _plain(text: str, limit: int) -> str:
    """YouTube rechaza el video entero si el texto lleva < o >."""
    return re.sub(r" *[<>]+ *", " ", text).strip()[:limit]


def _tags(tags: List[str]) -> List[str]:
    """Las etiquetas caben hasta 500 letras; las que llevan espacios cuentan dos más."""
    kept, used = [], 0
    for tag in dict.fromkeys(_plain(t, 100).lstrip("#") for t in tags):
        size = len(tag) + (2 if " " in tag else 0) + 1
        if tag and used + size <= 500:
            kept.append(tag)
            used += size
    return kept


def upload_video_to_youtube(video_path: Path, title: str, description: str, tags: List[str], privacy_status: Optional[str] = None,
                            publish_at: Optional[datetime] = None, ai_generated: bool = False, category_id: str = "27") -> str:
    """Sube el video por partes y devuelve su identificador. Con `publish_at` queda privado hasta esa hora."""
    if not video_path.is_file():
        raise FileNotFoundError(f"El archivo de video a subir no existe: {video_path}")
    status = {"privacyStatus": privacy_status or settings.YOUTUBE_PRIVACY_STATUS, "selfDeclaredMadeForKids": False, "containsSyntheticMedia": ai_generated}
    if publish_at:
        status.update(privacyStatus="private", publishAt=publish_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    body = {"snippet": {"title": _plain(title, 100), "description": _plain(description, 4900), "tags": _tags(tags), "categoryId": category_id,
                        "defaultLanguage": "es", "defaultAudioLanguage": "es"}, "status": status}
    media = MediaFileUpload(str(video_path), chunksize=CHUNK_BYTES, resumable=True, mimetype="video/mp4")
    request = service().videos().insert(part="snippet,status", body=body, media_body=media)
    logger.info("Subiendo a YouTube: {} ({})", body["snippet"]["title"], status.get("publishAt") or status["privacyStatus"])
    response, failures = None, 0
    while response is None:
        try:
            progress, response = request.next_chunk()
            failures = 0
            if progress:
                logger.info("Progreso de subida a YouTube: {}%", int(progress.progress() * 100))
        except (HttpError, OSError) as exc:
            failures += 1
            if failures > MAX_RETRIES or (isinstance(exc, HttpError) and exc.resp.status < 500):
                raise
            logger.warning("Corte al subir a YouTube ({}). Se retoma en {} s.", exc, 2 ** failures)
            time.sleep(2 ** failures)
    logger.success("YouTube recibió el video: {}", WATCH_URL.format(response["id"]))
    return response["id"]

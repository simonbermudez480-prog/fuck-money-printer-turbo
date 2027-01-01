"""
Configuración centralizada del pipeline de automatización multimedia.
Carga variables de entorno desde .env y valida rutas y parámetros del sistema.
"""
import os
import re
import threading
import time
from pathlib import Path
from typing import Literal, Optional
from dotenv import load_dotenv

# Cargar variables de entorno
load_dotenv(override=True)

ROOT_DIR = Path(__file__).resolve().parent.parent

# El FFmpeg que descarga instalar.bat, también al usar la terminal
if (ROOT_DIR / "tools/ffmpeg/bin").is_dir():
    os.environ["PATH"] = f"{ROOT_DIR / 'tools/ffmpeg/bin'}{os.pathsep}{os.environ.get('PATH', '')}"

# Rutas estándar del proyecto
ASSETS_DIR = ROOT_DIR / "assets"
IMAGES_DIR = ASSETS_DIR / "images"
AUDIO_DIR = ASSETS_DIR / "audio"
SUBTITLES_DIR = ASSETS_DIR / "subtitles"
# Carpeta de trabajo pesada (FR-19.2): con WORK_DIR en .env, trabajos, temporales y videos viven fuera
# de la carpeta del programa (p. ej. fuera de OneDrive); sin ella se mantiene la estructura de siempre.
# ESTUDIO_WORK_DIR la cambia solo para una prueba, sin tocar .env (la aplicación también la respeta).
_WORK = (os.getenv("ESTUDIO_WORK_DIR") or os.getenv("WORK_DIR", "")).strip()
WORK_DIR = Path(os.path.expandvars(_WORK)).expanduser() if _WORK else None
JOBS_DIR = WORK_DIR / "jobs" if WORK_DIR else ASSETS_DIR / "jobs"
TEMP_DIR = WORK_DIR / "temp" if WORK_DIR else ASSETS_DIR / "temp"
OUTPUT_DIR = WORK_DIR / "output" if WORK_DIR else ROOT_DIR / "output"
CACHE_DIR = (WORK_DIR or ROOT_DIR) / "cache"
SOCIAL_PACKAGES_DIR = OUTPUT_DIR / "social_packages"
LOGS_DIR = ROOT_DIR / "logs"

# Asegurar existencia de directorios operativos
for directory in [ASSETS_DIR, JOBS_DIR, IMAGES_DIR, AUDIO_DIR, SUBTITLES_DIR, TEMP_DIR, OUTPUT_DIR, SOCIAL_PACKAGES_DIR, LOGS_DIR]:
    directory.mkdir(parents=True, exist_ok=True)


# Descubrimiento de modelos de Gemini (FR-19.11): una consulta por proceso a la lista de modelos de la API
TEXT_MODEL_PATTERN = re.compile(r"^gemini-(\d+(\.\d+)?-)?flash(-lite)?(-preview|-latest)?$")
TTS_MODEL_PATTERN = re.compile(r"^gemini-\d+(\.\d+)?-flash(-lite)?(-preview)?-tts(-preview)?$")
_AVAILABLE_MODELS: list = []

# Salud compartida de modelos Gemini en la sesión (evita esperar timeouts repetidos en modelos 429/503)
_HEALTH_LOCK = threading.Lock()
_PERMANENTLY_UNHEALTHY_MODELS: set[str] = set()
_TRANSIENT_FAILURES: dict[str, list[float]] = {}
_TRANSIENT_DEMOTE_THRESHOLD = 2
TRANSIENT_DEMOTE_S = 60  # la saturación de Google dura un momento: después, el modelo recupera su puesto


def mark_model_unhealthy(model: str, permanent: bool = False) -> None:
    """Registra fallos de un modelo Gemini en sesión: cuota diaria lo descarta; 2+ fallos 503/timeout lo degradan al final."""
    if not model:
        return
    with _HEALTH_LOCK:
        if permanent:
            _PERMANENTLY_UNHEALTHY_MODELS.add(model)
        else:
            _TRANSIENT_FAILURES.setdefault(model, []).append(time.monotonic())


def _saturated(model: str) -> bool:
    recent = [t for t in _TRANSIENT_FAILURES.get(model, ()) if time.monotonic() - t <= TRANSIENT_DEMOTE_S]
    return len(recent) >= _TRANSIENT_DEMOTE_THRESHOLD


def is_model_unhealthy(model: str) -> bool:
    """True si el modelo agotó la cuota diaria en esta sesión o acaba de fallar varias veces seguidas."""
    with _HEALTH_LOCK:
        return model in _PERMANENTLY_UNHEALTHY_MODELS or _saturated(model)


def is_model_permanently_exhausted(model: str) -> bool:
    """True solo si el modelo agotó cuota diaria en esta sesión."""
    with _HEALTH_LOCK:
        return model in _PERMANENTLY_UNHEALTHY_MODELS


def reset_model_health() -> None:
    """Limpia el estado de salud de modelos (útil en tests o al reiniciar sesión)."""
    with _HEALTH_LOCK:
        _PERMANENTLY_UNHEALTHY_MODELS.clear()
        _TRANSIENT_FAILURES.clear()


def _apply_model_health(models: list[str]) -> list[str]:
    """Excluye modelos descartados por cuota diaria y mueve al final los modelos con fallos transitorios repetidos."""
    with _HEALTH_LOCK:
        perm = set(_PERMANENTLY_UNHEALTHY_MODELS)
        demoted = {m for m in _TRANSIENT_FAILURES if _saturated(m)}
    healthy = [m for m in models if m not in perm and m not in demoted]
    degraded = [m for m in models if m not in perm and m in demoted]
    return healthy + degraded


def available_gemini_models() -> list[str] | None:
    """Modelos con generateContent que ofrece la API, o None si no se pudieron listar (sin clave o sin red)."""
    if not _AVAILABLE_MODELS:
        try:
            from google import genai

            client = genai.Client(api_key=os.getenv("GEMINI_API_KEY", ""), http_options={"timeout": 15000})
            _AVAILABLE_MODELS.append([m.name.removeprefix("models/") for m in client.models.list()
                                      if "generateContent" in (m.supported_actions or [])])
        except Exception:
            _AVAILABLE_MODELS.append(None)
    return _AVAILABLE_MODELS[0]


def _model_rank(name: str) -> tuple:
    """Más reciente primero, flash antes que flash-lite, versiones fijas antes que alias y previews."""
    version = re.search(r"-(\d+(?:\.\d+)?)-", name)
    return ("lite" in name, -float(version.group(1)) if version else 0.0, "preview" in name, name)


def with_discovered_models(configured: list[str], pattern: re.Pattern, available: list[str] | None) -> list[str]:
    """Quita de la cascada los modelos que ya no existen y añade al final los nuevos que encajan con el patrón."""
    if not available:
        return configured
    kept = [m for m in configured if m in available]
    extra = sorted((m for m in available if pattern.match(m) and m not in kept), key=_model_rank)
    return kept + extra


def thinking_for(model: str) -> Optional[dict]:
    """
    Razonamiento que hay que pedir a los modelos Lite. Sin él contestan al momento, pero aprueban fotos que no corresponden
    a la frase y no ven un dato exagerado. Los demás ya razonan por defecto.
    """
    return {"thinking_budget": 16384} if "lite" in model else None


def normalize_render_engine(value: Optional[str]) -> str:
    """Normaliza el selector de motor: 'estudio' (motor propio), 'motion_html' (Ruta B) o 'ffmpeg' (Ruta A)."""
    token = (value or "").strip().lower()
    if token in ("estudio", "studio", "ruta_c"):
        return "estudio"
    if token in ("motion_html", "ruta_b", "html", "motion"):
        return "motion_html"
    return "ffmpeg"


def text_cover_for(engine: str) -> str:
    """Huecos que el motor sabe contar sin foto: 'all' con mapas, cifras y texto; 'few' solo con texto; '' ninguno."""
    return {"estudio": "all", "motion_html": "few"}.get(engine, "")


class Settings:
    # --- Rutas de Directorios ---
    ROOT_DIR = ROOT_DIR
    ASSETS_DIR = ASSETS_DIR
    IMAGES_DIR = IMAGES_DIR
    AUDIO_DIR = AUDIO_DIR
    SUBTITLES_DIR = SUBTITLES_DIR
    WORK_DIR = WORK_DIR
    JOBS_DIR = JOBS_DIR
    TEMP_DIR = TEMP_DIR
    OUTPUT_DIR = OUTPUT_DIR
    SOCIAL_PACKAGES_DIR = SOCIAL_PACKAGES_DIR
    LOGS_DIR = LOGS_DIR

    # --- LLM / Guion ---
    LLM_PROVIDER: Literal["gemini", "deepseek"] = os.getenv("LLM_PROVIDER", "gemini").lower() # type: ignore
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    # Segundo lector de las respuestas a comentarios (src/openrouter.py). Hasta tres modelos, del preferido al último.
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "").strip()
    OPENROUTER_MODELS: list = [m.strip() for m in (os.getenv("OPENROUTER_MODELS") or "nvidia/nemotron-3.5-super-vl:free,google/gemma-4-31b-it:free,prime-intellect/intellect-4:free").split(",") if m.strip()][:3]
    DEEPSEEK_BASE_URL: str = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    GEMINI_REQUEST_TIMEOUT_MS: int = int(os.getenv("GEMINI_REQUEST_TIMEOUT_MS", "90000"))
    # El guion decide si el video se ve entero: lo escriben los modelos más nuevos del plan gratuito, aunque tarden minutos.
    # Cada uno admite 20 peticiones al día. Los dos superiores, gemini-4-carbon y gemini-4-neon, exigen una cuenta de pago.
    GEMINI_WRITER_MODELS: tuple[str, ...] = tuple((
        os.getenv("GEMINI_WRITER_MODELS") or "gemini-helium,gemini-4-hydrogen,gemini-3.8-flash,gemini-3.6-flash").replace(" ", "").split(","))
    GEMINI_WRITER_TIMEOUT_MS: int = int(os.getenv("GEMINI_WRITER_TIMEOUT_MS", "200000"))
    GEMINI_FALLBACK_MODELS: list[str] = ["gemini-3.5-flash-lite", "gemini-2.5-flash-lite", *GEMINI_WRITER_MODELS]

    def gemini_timeout_ms(self, model: str) -> int:
        """Espera por petición: los modelos nuevos tardan minutos en el plan gratuito; los rápidos, segundos."""
        return self.GEMINI_WRITER_TIMEOUT_MS if model in self.GEMINI_WRITER_MODELS else self.GEMINI_REQUEST_TIMEOUT_MS

    def get_gemini_model_candidates(self) -> list[str]:
        """
        Retorna la lista ordenada y sin duplicados de modelos de Gemini a intentar,
        priorizando GEMINI_MODEL y siguiendo con la cascada de fallbacks y salud de sesión.
        """
        env_cascade = os.getenv("GEMINI_FALLBACK_MODELS", "")
        if env_cascade:
            candidates = [m.strip() for m in env_cascade.split(",") if m.strip()]
        else:
            candidates = list(self.GEMINI_FALLBACK_MODELS)

        ordered: list[str] = []
        if self.GEMINI_MODEL and self.GEMINI_MODEL not in ordered:
            ordered.append(self.GEMINI_MODEL)
        for m in candidates:
            if m not in ordered:
                ordered.append(m)
        resolved = ordered if env_cascade else with_discovered_models(ordered, TEXT_MODEL_PATTERN, available_gemini_models())
        return _apply_model_health(resolved)


    # --- TTS / Síntesis de Voz ---
    TTS_PROVIDER: Literal["gemini", "elevenlabs", "edge-tts"] = os.getenv("TTS_PROVIDER", "gemini").lower() # type: ignore
    GEMINI_TTS_MODEL: str = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts")
    GEMINI_TTS_VOICE: str = os.getenv("GEMINI_TTS_VOICE", "Puck")
    GEMINI_TTS_FALLBACK_MODELS: list[str] = [
        "gemini-3.8-flash-tts",
        "gemini-3.8-flash-lite-tts",
        "gemini-3.1-flash-tts-preview",
        "gemini-2.5-flash-preview-tts",
    ]
    ELEVENLABS_API_KEY: str = os.getenv("ELEVENLABS_API_KEY", "")
    ELEVENLABS_VOICE_ID: str = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
    EDGE_TTS_VOICE: str = os.getenv("EDGE_TTS_VOICE", "es-MX-DaliaNeural")
    EDGE_TTS_RATE: str = os.getenv("EDGE_TTS_RATE", "+10%")
    ENABLE_AUDIO_MASTERING: bool = os.getenv("ENABLE_AUDIO_MASTERING", "true").lower() == "true"
    ENABLE_PHONETIC_CORRECTION: bool = os.getenv("ENABLE_PHONETIC_CORRECTION", "true").lower() == "true"
    ENABLE_DIRECTION: bool = os.getenv("ENABLE_DIRECTION", "true").lower() in ("true", "1", "yes")  # tono y sonido de cada escena (src/direction.py)
    NARRATION_WPM: int = int(os.getenv("NARRATION_WPM", "160"))
    ENABLE_TEST_VIEWER: bool = os.getenv("ENABLE_TEST_VIEWER", "true").lower() in ("true", "1", "yes")  # alguien lee el guion antes de grabarlo (src/viewer.py)

    def get_gemini_tts_candidates(self) -> list[str]:
        """Retorna la lista ordenada de modelos Gemini TTS a intentar."""
        env_cascade = os.getenv("GEMINI_TTS_FALLBACK_MODELS", "")
        if env_cascade:
            candidates = [m.strip() for m in env_cascade.split(",") if m.strip()]
        else:
            candidates = list(self.GEMINI_TTS_FALLBACK_MODELS)
        ordered: list[str] = []
        if self.GEMINI_TTS_MODEL and self.GEMINI_TTS_MODEL not in ordered:
            ordered.append(self.GEMINI_TTS_MODEL)
        for m in candidates:
            if m not in ordered:
                ordered.append(m)
        return ordered if env_cascade else with_discovered_models(ordered, TTS_MODEL_PATTERN, available_gemini_models())


    # --- Audio Alignment & Whisper ---
    WHISPER_MODEL: str = os.getenv("WHISPER_MODEL", "tiny")
    WHISPER_DEVICE: str = os.getenv("WHISPER_DEVICE", "cpu")
    WHISPER_BEAM_SIZE: int = int(os.getenv("WHISPER_BEAM_SIZE", "1"))

    # --- Generación de Imágenes y Recursos Visuales ---
    IMAGE_PROVIDER: Literal["pollinations", "imagen", "fal", "replicate", "stability", "pexels"] = os.getenv( # type: ignore
        "IMAGE_PROVIDER", "pollinations"
    ).lower()
    IMAGE_API_KEY: str = os.getenv("IMAGE_API_KEY", "")
    POLLINATIONS_API_KEY: str = os.getenv("POLLINATIONS_API_KEY", "")
    PEXELS_API_KEY: str = os.getenv("PEXELS_API_KEY", "")
    CLOUDFLARE_ACCOUNT_ID: str = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    CLOUDFLARE_API_TOKEN: str = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    CLOUDFLARE_AI_MODEL: str = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/black-forest-labs/flux-2-klein-4b").strip()
    IMAGE_ASPECT_RATIO: str = os.getenv("IMAGE_ASPECT_RATIO", "16:9")
    CONCURRENT_IMAGE_WORKERS: int = int(os.getenv("CONCURRENT_IMAGE_WORKERS", "2"))
    ENABLE_IMAGE_ENHANCEMENT: bool = os.getenv("ENABLE_IMAGE_ENHANCEMENT", "true").lower() in ("true", "1", "yes")
    ENABLE_IMAGE_QA_GATEKEEPER: bool = os.getenv("ENABLE_IMAGE_QA_GATEKEEPER", "true").lower() in ("true", "1", "yes")
    # Sin Helium: revisar las fotos de un video puede gastar diez peticiones, la mitad de las que tiene al día para guiones.
    GEMINI_VISION_FALLBACK_MODELS: list[str] = [
        "gemini-3.5-flash-lite",
        "gemini-2.5-flash-lite",
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.6-flash",
    ]

    def get_gemini_vision_candidates(self) -> list[str]:
        """Retorna la lista ordenada de modelos Gemini con capacidad de visión para auditoría QA."""
        env_cascade = os.getenv("GEMINI_VISION_MODELS", "")
        if env_cascade:
            return [m.strip() for m in env_cascade.split(",") if m.strip()]
        return list(self.GEMINI_VISION_FALLBACK_MODELS)

    # --- Duración y Estructura ---
    DEFAULT_DURATION_MINUTES: float = float(os.getenv("DEFAULT_DURATION_MINUTES", "1.15"))

    DEFAULT_ASPECT_RATIO: str = os.getenv("DEFAULT_ASPECT_RATIO", "9:16")

    # --- Montaje de Video (Optimización de Rendimiento) ---
    OUTPUT_RESOLUTION: str = os.getenv("OUTPUT_RESOLUTION", "1080x1920")
    OUTPUT_FPS: int = int(os.getenv("OUTPUT_FPS", "30"))
    CONCURRENT_CLIP_WORKERS: int = int(os.getenv("CONCURRENT_CLIP_WORKERS", "2"))
    FFMPEG_PRESET: str = os.getenv("FFMPEG_PRESET", "veryfast")
    FFMPEG_CRF: str = os.getenv("FFMPEG_CRF", "19")
    ENABLE_BACKGROUND_MUSIC: bool = os.getenv("ENABLE_BACKGROUND_MUSIC", "true").lower() in ("true", "1", "yes")
    MUSIC_VOLUME_DB: float = float(os.getenv("MUSIC_VOLUME_DB", "-22.0"))
    ENABLE_HARDWARE_ACCEL: bool = os.getenv("ENABLE_HARDWARE_ACCEL", "true").lower() in ("true", "1", "yes")
    ENABLE_KARAOKE_SUBTITLES: bool = os.getenv("ENABLE_KARAOKE_SUBTITLES", "true").lower() in ("true", "1", "yes")
    ENABLE_PANORAMIC_PAN: bool = os.getenv("ENABLE_PANORAMIC_PAN", "true").lower() in ("true", "1", "yes")
    CHANNEL_WATERMARK: str = os.getenv("CHANNEL_WATERMARK", "").strip()
    RENDER_ENGINE: str = normalize_render_engine(os.getenv("RENDER_ENGINE", "estudio"))

    @staticmethod
    def get_dimensions(aspect_ratio: str = "16:9") -> tuple[int, int]:
        """Devuelve (ancho, alto) para la resolución de salida según el aspect ratio."""
        if aspect_ratio == "9:16":
            return 1080, 1920
        return 1920, 1080

    @staticmethod
    def get_zoom_buffer(aspect_ratio: str = "16:9") -> tuple[int, int]:
        """Devuelve (ancho, alto) para el búfer intermedio de zoom según el aspect ratio."""
        if aspect_ratio == "9:16":
            return 1440, 2560
        return 2560, 1440

    # --- YouTube API ---
    YOUTUBE_CLIENT_SECRET_FILE: str = os.getenv("YOUTUBE_CLIENT_SECRET_FILE", "client_secrets.json")
    YOUTUBE_TOKEN_FILE: str = os.getenv("YOUTUBE_TOKEN_FILE", "token.json")
    YOUTUBE_PRIVACY_STATUS: Literal["private", "unlisted", "public"] = os.getenv( # type: ignore
        "YOUTUBE_PRIVACY_STATUS", "private"
    ).lower()

    # --- Instagram Reels (Meta Graph API) ---
    INSTAGRAM_ACCESS_TOKEN: str = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")
    INSTAGRAM_BUSINESS_ACCOUNT_ID: str = os.getenv("INSTAGRAM_BUSINESS_ACCOUNT_ID", "")

    # --- TikTok Content Posting API ---
    TIKTOK_ACCESS_TOKEN: str = os.getenv("TIKTOK_ACCESS_TOKEN", "")
    TIKTOK_CREATOR_ID: str = os.getenv("TIKTOK_CREATOR_ID", "")

    # --- Webhooks Multi-Plataforma (Metricool, Buffer, Make, n8n) ---
    SOCIAL_WEBHOOK_URL: str = os.getenv("SOCIAL_WEBHOOK_URL", "")

    # --- Buffer GraphQL API (YouTube, Instagram, TikTok) ---
    BUFFER_ACCESS_TOKEN: str = os.getenv("BUFFER_ACCESS_TOKEN", "")
    BUFFER_SHARE_MODE: str = os.getenv("BUFFER_SHARE_MODE", "shareNow")
    BUFFER_ALLOW_FIRST_COMMENT: bool = os.getenv("BUFFER_ALLOW_FIRST_COMMENT", "true").lower() in ("true", "1", "yes")

    # Archivos clave de salida
    SCRIPT_JSON_PATH = ASSETS_DIR / "script.json"
    ALIGNED_SCENES_PATH = ASSETS_DIR / "aligned_scenes.json"
    NARRATION_AUDIO_PATH = AUDIO_DIR / "narration.mp3"
    SUBTITLES_SRT_PATH = SUBTITLES_DIR / "subtitles.srt"
    FINAL_VIDEO_PATH = OUTPUT_DIR / "video_final.mp4"


settings = Settings()

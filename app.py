"""
Interfaz de escritorio de Videos Educativos (Fases 18 y 21).
Permite crear, revisar, publicar y seguir videos sin usar comandos.
Se abre con doble clic en Abrir_Videos_Educativos.bat. Por debajo ejecuta main.py.
Diseño oscuro con CustomTkinter; tokens inspirados en el DESIGN.md de Linear (un solo acento, grises fríos).
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from src.config import JOBS_DIR, OUTPUT_DIR, WORK_DIR, normalize_render_engine, settings  # noqa: E402  (respeta WORK_DIR del .env)

QUEUE_DIR = OUTPUT_DIR / "queue"
PLATFORMS = ("youtube", "instagram", "tiktok")
PLATFORM_NAMES = {"youtube": "YouTube", "instagram": "Instagram", "tiktok": "TikTok"}
STEPS_INFO = [
    ("Guion", "Narrativa IA"),
    ("Voz", "Audio neural"),
    ("Subtítulos", "Whisper"),
    ("Imágenes", "Curaduría visual"),
    ("Montaje", "Edición FFmpeg"),
    ("Listo", "Distribución"),
]
STEPS = [s[0] for s in STEPS_INFO]
DURATIONS = {"1 min": "1.0", "1,5 min": "1.5", "2 min": "2.0", "2,5 min": "2.5", "3 min": "3.0"}
RENDER_ENGINES = {"Estudio": "estudio", "Ruta A · FFmpeg": "ffmpeg", "Ruta B · Motion": "motion_html"}
RENDER_ENGINE_LABELS = {v: k for k, v in RENDER_ENGINES.items()}
ENGINE_HINTS = {
    "estudio": "Estudio (predeterminado): cámara 3D sobre las fotos, mapas de satélite, música y efectos.",
    "ffmpeg": "Ruta A: Full-bleed cinematográfico, paneo panorámico, riel cronológico y cajas 2x.",
    "motion_html": "Ruta B (Motion HTML): Tablero espacial con rutas SVG animadas, flip 3D y caja héroe en subtítulos.",
}
LOW_DISK_GB = 3.0
MIN_APPROVED_RATIO = 0.8  # por debajo, publicar pide una confirmación reforzada (FR-19.3)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# Tokens de diseño (Pro Max Studio Dark - paleta refinada estilo Linear/Raycast)
# WCAG AAA comprobado: texto primario 18.2:1, texto secundario 10.4:1, texto muted 6.2:1 (AAA grande / AA cuerpo)
C = {
    "canvas": "#07080A",
    "sidebar": "#0C0D11",
    "surface": "#12141B",
    "surface2": "#181B24",
    "surface3": "#202532",
    "hairline": "#1F232F",
    "hairline2": "#2B3243",
    "ink": "#FFFFFF",
    "ink_muted": "#CBD5E1",
    "muted": "#8E99AA",
    "submuted": "#64748B",
    "accent": "#4F46E5",
    "accent_hover": "#6366F1",
    "accent_text": "#A5B4FC",
    "accent_bg": "#151833",
    "accent_border": "#2B326B",
    "ok": "#10B981",
    "ok_hover": "#059669",
    "ok_bg": "#092218",
    "ok_border": "#134E37",
    "warn": "#F59E0B",
    "warn_hover": "#D97706",
    "warn_bg": "#241806",
    "warn_border": "#4D330C",
    "error": "#F43F5E",
    "error_hover": "#E11D48",
    "error_bg": "#240B12",
    "error_border": "#4C1622",
}
FONT = "Segoe UI"
FONT_SEMI = "Segoe UI Semibold"
ICONS_FONT = "Segoe MDL2 Assets"
ICON = {
    "create": "", "review": "", "history": "", "status": "", "play": "",
    "send": "", "copy": "", "refresh": "", "folder": "", "check": "",
    "error": "", "warn": "", "close": "", "link": "", "dot": "",
}

STATUS = {  # estado: (texto, color de texto, fondo de la píldora)
    "passed": ("Listo para publicar", C["ok"], C["ok_bg"]),
    "needs_review": ("No superó el control", C["warn"], C["warn_bg"]),
    "queued": ("En cola", C["accent_text"], C["accent_bg"]),
    "published": ("Publicado", C["ok"], C["ok_bg"]),
    "partial": ("Publicado con errores", C["warn"], C["warn_bg"]),
    "publish_failed": ("Error al publicar", C["error"], C["error_bg"]),
    "discarded": ("Descartado", C["submuted"], C["surface2"]),
    "": ("Sin revisar", C["submuted"], C["surface2"]),
}


# ---------------------------------------------------------------------------
# Datos: trabajos, cola y estado
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def publication_status(publication: dict) -> str:
    """'published' si todas las plataformas salieron, 'partial' si alguna falló, 'publish_failed' si ninguna, '' si no hay datos."""
    states = [i.get("status") == "success" for i in publication.get("platforms", {}).values()]
    if not states:
        return ""
    return "published" if all(states) else ("partial" if any(states) else "publish_failed")


def load_jobs() -> list[dict]:
    """Trabajos producidos (carpetas de jobs con reporte de calidad o publicación), del más nuevo al más viejo."""
    jobs = []
    for d in JOBS_DIR.glob("*/"):
        report = _read_json(d / "quality_report.json")
        publication = _read_json(d / "publication.json")
        if not report and not publication:
            continue
        script = _read_json(d / "script.json")
        title = report.get("title") or script.get("metadata", {}).get("title") or d.name
        title = re.sub(r"\s*\|?\s*#\w+", "", title)
        title = "".join(ch for ch in title if ord(ch) <= 0xFFFF and not 0x2600 <= ord(ch) <= 0x27BF and ord(ch) != 0xFE0F).strip()
        status = report.get("status", "")
        pub_status = publication_status(publication)
        if status != "discarded" and pub_status:
            status = pub_status
        created = report.get("created_at") or datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec="seconds")
        jobs.append({"dir": d, "title": title, "status": status, "created": created, "report": report, "publication": publication})
    return sorted(jobs, key=lambda j: j["created"], reverse=True)


def _gate_passed(report: dict) -> bool:
    """True si el control de calidad aprobó el video (sin motivos de bloqueo)."""
    return not report.get("reasons") and report.get("status") in ("passed", "published")


def approved_images(job: dict) -> tuple[int, int]:
    """(imágenes aprobadas por la revisión visual, total de escenas) según el manifiesto del trabajo."""
    scenes = _read_json(job["dir"] / "images" / "image_manifest.json").get("scenes", {})
    return sum(1 for e in scenes.values() if e.get("audit") == "approved"), len(scenes)


def load_queue() -> list[dict]:
    return [{"file": p, **_read_json(p)} for p in sorted(QUEUE_DIR.glob("*.json"))]


def run_diagnostics() -> list[tuple[str, bool, bool, str]]:
    """Comprueba lo necesario para funcionar: (nombre, correcto, obligatorio, qué hacer si falta)."""
    from dotenv import dotenv_values
    env_path = ROOT / ".env"
    env = dotenv_values(env_path) if env_path.exists() else {}

    def has(key: str) -> bool:
        value = (env.get(key) or "").strip()
        return bool(value) and not value.startswith("tu_")

    gh_cdn_ok, gh_cdn_hint = _check_github_cdn_health()
    return [
        ("FFmpeg (montaje de video)", bool(shutil.which("ffmpeg")), True, "Vuelve a ejecutar instalar.bat."),
        ("Archivo de claves (.env)", env_path.exists(), True, "Copia el archivo .env en la carpeta del programa."),
        ("Clave de Gemini (guion, voz y revisión)", has("GEMINI_API_KEY"), True, "Falta GEMINI_API_KEY en el archivo .env."),
        ("Token de Buffer (publicar)", has("BUFFER_ACCESS_TOKEN"), True, "Falta BUFFER_ACCESS_TOKEN en el archivo .env."),
        ("Subida del video a GitHub (para Buffer)", gh_cdn_ok, True, gh_cdn_hint),
        ("Clave de Pollinations (imágenes con IA)", has("POLLINATIONS_API_KEY") or has("IMAGE_API_KEY"), False,
         "Opcional: sin ella no se generan imágenes con Pollinations."),
        ("Cloudflare Workers AI (IA gratuita)", has("CLOUDFLARE_ACCOUNT_ID") and has("CLOUDFLARE_API_TOKEN"), False,
         "Opcional: añade CLOUDFLARE_ACCOUNT_ID y CLOUDFLARE_API_TOKEN en .env para huecos IA gratis."),
        ("Clave de Pexels (fotos de stock)", has("PEXELS_API_KEY"), False, "Opcional: sin ella no se usan fotos de stock."),
        ("Aceleración GPU Intel Quick Sync (h264_qsv)", _check_qsv_available(), False,
         "Opcional: el montaje usa CPU (libx264) si no hay Intel QSV."),
        ("Motor Motion HTML · Ruta B (Playwright + Edge)", _check_motion_html_available(), False,
         "Opcional para Ruta B: instala playwright o Microsoft Edge."),
        ("Videos guardados fuera de OneDrive", "onedrive" not in str(WORK_DIR or ROOT).lower(), False,
         "Recomendado: ejecuta 'python mover_carpeta_trabajo.py' para no llenar OneDrive."),
    ]


_QSV_CHECK_CACHE: list[bool] = []
_MOTION_CHECK_CACHE: list[bool] = []
_GH_CDN_CHECK_CACHE: list[tuple[bool, str]] = []


def _check_github_cdn_health() -> tuple[bool, str]:
    """Comprueba acceso real a video-assets y su peso sin bloquear el arranque si no hay red."""
    if _GH_CDN_CHECK_CACHE:
        return _GH_CDN_CHECK_CACHE[0]

    from dotenv import dotenv_values
    import requests

    env_path = ROOT / ".env"
    env = dotenv_values(env_path) if env_path.exists() else {}
    token = (env.get("GITHUB_CDN_TOKEN") or os.getenv("GITHUB_CDN_TOKEN") or "").strip()
    repo = (env.get("GITHUB_CDN_REPO") or os.getenv("GITHUB_CDN_REPO") or "simonbermudez480-prog/video-assets").strip()
    gh_cli = bool(shutil.which("gh"))

    if not token and not gh_cli:
        result = (False, "Falta GITHUB_CDN_TOKEN en el archivo .env (ver INSTALACION.md).")
        _GH_CDN_CHECK_CACHE.append(result)
        return result

    if token:
        try:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
            resp = requests.get(f"https://api.github.com/repos/{repo}", headers=headers, timeout=5)
            if resp.status_code == 200:
                active_mb = 0.0
                c_resp = requests.get(f"https://api.github.com/repos/{repo}/contents/", headers=headers, timeout=5)
                if c_resp.status_code == 200 and isinstance(c_resp.json(), list):
                    active_mb = sum(
                        float(item.get("size", 0) or 0)
                        for item in c_resp.json()
                        if str(item.get("name", "")).endswith(".mp4")
                    ) / (1024.0 * 1024.0)
                else:
                    active_mb = float(resp.json().get("size", 0) or 0) / 1024.0
                if active_mb > 800.0:
                    result = (False, f"Videos activos en {repo}: {active_mb:.0f} MB (>800 MB). Ejecuta 'python limpiar_cdn.py 7 --aplicar'.")
                else:
                    result = (True, "")
            elif resp.status_code in (401, 403):
                hint_extra = " (gh CLI cubrirá el respaldo mientras tanto)." if gh_cli else " y no hay gh CLI."
                result = (False, f"GITHUB_CDN_TOKEN rechazado (HTTP {resp.status_code}); renuévalo con permiso Contents write{hint_extra}")
            else:
                result = (True, "")
            _GH_CDN_CHECK_CACHE.append(result)
            return result
        except requests.RequestException:
            pass

    result = (bool(token or gh_cli), "Falta GITHUB_CDN_TOKEN en el archivo .env (ver INSTALACION.md).")
    _GH_CDN_CHECK_CACHE.append(result)
    return result


def _check_qsv_available() -> bool:
    if not _QSV_CHECK_CACHE:
        try:
            from src.video_assembler import _detect_video_encoder
            _QSV_CHECK_CACHE.append(_detect_video_encoder() == "h264_qsv")
        except Exception:
            _QSV_CHECK_CACHE.append(False)
    return _QSV_CHECK_CACHE[0]


def _check_motion_html_available() -> bool:
    if not _MOTION_CHECK_CACHE:
        try:
            from src.motion_assembler import is_motion_html_available
            _MOTION_CHECK_CACHE.append(is_motion_html_available()[0])
        except Exception:
            _MOTION_CHECK_CACHE.append(False)
    return _MOTION_CHECK_CACHE[0]


def free_disk_gb() -> float:
    return shutil.disk_usage(WORK_DIR or ROOT).free / 1024 ** 3


def disk_usage_ratio() -> float:
    usage = shutil.disk_usage(WORK_DIR or ROOT)
    return usage.used / usage.total


def fetch_pollen_balance() -> tuple[float, str]:
    import requests
    from src.config import settings
    key = getattr(settings, "POLLINATIONS_API_KEY", "") or (
        settings.IMAGE_API_KEY if settings.IMAGE_API_KEY and not settings.IMAGE_API_KEY.startswith("tu_clave") else ""
    )
    if not key:
        return -1.0, "Sin clave configurada"
    data = requests.get("https://gen.pollinations.ai/account/balance", headers={"Authorization": f"Bearer {key}"}, timeout=20).json()
    balance = float(data.get("balance", 0))
    paid = data.get("accountBalance", {}).get("paid", 0)
    return balance, f"≈ {int(balance / 0.002)} imágenes" + (f" · pagado {paid}" if paid else " · saldo gratuito")


def refresh_links(jobs: list[dict]) -> int:
    """Consulta a Buffer los enlaces públicos de las publicaciones que aún no los tienen. Retorna cuántos encontró."""
    import requests
    from src.buffer_publisher import BUFFER_GRAPHQL_ENDPOINT, BufferPublisher
    headers = BufferPublisher().headers
    query = "query P($id: PostId!){ post(input:{id:$id}){ status externalLink } }"
    found = 0
    for job in jobs:
        pub = job["publication"]
        changed = False
        for info in pub.get("platforms", {}).values():
            if info.get("post_id") and not info.get("link"):
                resp = requests.post(BUFFER_GRAPHQL_ENDPOINT, headers=headers, timeout=30,
                                     json={"query": query, "variables": {"id": info["post_id"]}}).json()
                post = (resp.get("data") or {}).get("post") or {}
                info["buffer_status"] = post.get("status")
                if post.get("externalLink"):
                    info["link"] = post["externalLink"]
                    found += 1
                changed = True
        if changed:
            (job["dir"] / "publication.json").write_text(json.dumps(pub, ensure_ascii=False, indent=2), encoding="utf-8")
    return found


def friendly_error(message: str) -> str:
    """Explica en español los errores frecuentes de publicación."""
    m = (message or "").lower()
    if "not accessible by personal access token" in m or ("403" in m and "github" in m):
        return "El token GITHUB_CDN_TOKEN no tiene permiso 'Contents: Read and write' sobre video-assets (HTTP 403). Actívalo en GitHub o usa 'gh auth login'."
    if "bad credentials" in m or ("401" in m and ("github" in m or "cdn" in m)) or "github_cdn_token" in m:
        return "El token GITHUB_CDN_TOKEN venció o fue rechazado (HTTP 401). Renuévalo en GitHub o inicia sesión con 'gh auth login'."
    if "maximum number of posts" in m or "allows in a day" in m:
        return "YouTube alcanzó el límite diario de 2 Shorts en Buffer. Se programará en cola o reintenta mañana."
    if "first comment requires a paid plan" in m:
        return "Buffer no permite el primer comentario en el plan gratuito. Ya está corregido: reintenta para publicarlo."
    if "could not be read from its url" in m:
        return "Buffer no pudo leer el video. Revisa tu conexión y el espacio en disco, y reintenta."
    if "not_connected" in m or "no conectad" in m:
        return "La cuenta no está conectada en Buffer."
    if "no fue posible alojar" in m:
        return "No se pudo subir el video a internet para Buffer. Revisa la conexión y el token de GitHub, y reintenta."
    if "redactar los textos" in m:
        return "No se pudieron redactar los textos ni publicar. Revisa la conexión y la clave de Gemini, y reintenta."
    if "limit" in m and ("reach" in m or "límite" in m):
        return "Buffer alcanzó el límite de publicaciones del plan gratuito. Espera o libera la cola de Buffer."
    if "unauthorized" in m or "401" in m:
        return "Buffer rechazó el token. Revisa BUFFER_ACCESS_TOKEN en el archivo .env."
    return message or "Error desconocido."


# ---------------------------------------------------------------------------
# Ejecución de main.py en segundo plano
# ---------------------------------------------------------------------------

class PipelineRunner:
    """Ejecuta main.py en un proceso aparte y entrega cada línea del registro por una cola."""

    def __init__(self):
        self.proc = None
        self.lines: "queue.Queue[tuple[str, object]]" = queue.Queue()

    @property
    def busy(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, args: list[str], script: str = "main.py") -> None:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
        python = Path(sys.executable)
        if python.name.lower() == "pythonw.exe":  # el proceso hijo necesita salida de texto
            python = python.with_name("python.exe")
        cmd = [str(python), script, *args] if not (args and args[0] == script) else [str(python), *args]
        self.proc = subprocess.Popen(
            cmd, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
            creationflags=NO_WINDOW,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            self.lines.put(("line", ANSI.sub("", line.rstrip())))
        self.lines.put(("exit", self.proc.wait()))

    def cancel(self) -> None:
        if self.busy:
            self.proc.terminate()


def friendly(line: str) -> str:
    """Convierte una línea del registro técnico en un mensaje corto: 'hora  mensaje'."""
    m = re.match(r"\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2})\.?\d* \| \w+ +\| [^-]+- (.*)", line)
    return f"{m.group(1)}  {m.group(2)}" if m else line


# ---------------------------------------------------------------------------
# Componentes visuales
# ---------------------------------------------------------------------------

def font(size: int = 13, semibold: bool = False) -> tuple:
    return (FONT_SEMI if semibold else FONT, size)


def card(parent, **kw) -> ctk.CTkFrame:
    return ctk.CTkFrame(parent, fg_color=C["surface"], border_color=C["hairline"], border_width=1, corner_radius=12, **kw)


def pill(parent, status: str) -> ctk.CTkLabel:
    text, color, bg = STATUS.get(status, STATUS[""])
    return ctk.CTkLabel(parent, text=f"  {text}  ", font=font(12, True), text_color=color, fg_color=bg, corner_radius=6, height=24)


def button(parent, text: str, command, kind: str = "secondary", icon: str = "", **kw) -> ctk.CTkButton:
    styles = {
        "primary": dict(fg_color=C["accent"], hover_color=C["accent_hover"], text_color="#FFFFFF", border_width=0),
        "secondary": dict(fg_color=C["surface2"], hover_color=C["surface3"], text_color=C["ink"], border_width=1, border_color=C["hairline2"]),
        "ghost": dict(fg_color="transparent", hover_color=C["surface2"], text_color=C["muted"], border_width=0),
        "danger": dict(fg_color=C["error_bg"], hover_color="#36171B", text_color=C["error"], border_width=1, border_color=C["error_border"]),
        "accent": dict(fg_color=C["accent_bg"], hover_color=C["surface3"], text_color=C["accent_text"], border_width=1, border_color=C["accent_border"]),
    }
    label = f"{icon}  {text}" if icon else text
    return ctk.CTkButton(parent, text=label, command=command, corner_radius=8, height=kw.pop("height", 38),
                         font=kw.pop("font", font(13, kind == "primary")), **styles[kind], **kw)


def icon_text(icon: str, text: str) -> str:
    return f"{icon}  {text}"


# ---------------------------------------------------------------------------
# Ventana
# ---------------------------------------------------------------------------

class App(ctk.CTk):
    PAGES = (("create", "Crear video"), ("review", "Revisar y publicar"), ("history", "Historial"), ("status", "Estado"))

    def __init__(self):
        ctk.set_appearance_mode("dark")
        super().__init__(fg_color=C["canvas"])
        self.title("Videos Educativos")
        self.geometry("1280x840")
        self.minsize(1120, 740)
        self.runner = PipelineRunner()
        self.current_task = None  # "create" | "publish" | "queue"
        self.current_page = "create"
        self.selected_review = None
        self.selected_scene_idx: int | None = None
        self.review_jobs: dict[str, dict] = {}
        self._sheet_image = None
        self._scene_thumb_refs: list = []
        self._scene_cards: dict[int, ctk.CTkFrame] = {}
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self.main = ctk.CTkFrame(self, fg_color=C["canvas"], corner_radius=0)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(0, weight=1)
        self.pages = {
            "create": self._build_create_page(),
            "review": self._build_review_page(),
            "history": self._build_history_page(),
            "status": self._build_status_page(),
        }
        self.show_page("create")
        self.after(200, self._poll_runner)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------------- Menú lateral ----------------
    def _build_sidebar(self):
        side = ctk.CTkFrame(self, fg_color=C["sidebar"], corner_radius=0, width=252)
        side.grid(row=0, column=0, sticky="nsw")
        side.grid_propagate(False)

        brand = ctk.CTkFrame(side, fg_color="transparent")
        brand.pack(fill="x", padx=18, pady=(24, 18))
        ctk.CTkLabel(brand, text="● STUDIO EDUCATIVO", font=font(10, True), text_color=C["accent_text"], anchor="w").pack(anchor="w", pady=(0, 6))

        brand_row = ctk.CTkFrame(brand, fg_color="transparent")
        brand_row.pack(fill="x")
        ctk.CTkLabel(brand_row, text="", font=(ICONS_FONT, 16), text_color=C["accent_text"], fg_color=C["accent_bg"],
                     corner_radius=8, width=36, height=36).pack(side="left")
        names = ctk.CTkFrame(brand_row, fg_color="transparent")
        names.pack(side="left", padx=10)
        ctk.CTkLabel(names, text="Videos Educativos", font=font(14, True), text_color=C["ink"], anchor="w").pack(anchor="w")
        ctk.CTkLabel(names, text="Documentales 9:16", font=font(11), text_color=C["muted"], anchor="w").pack(anchor="w")

        ctk.CTkLabel(side, text="ESPACIO DE TRABAJO", font=font(10, True), text_color=C["submuted"], anchor="w").pack(fill="x", padx=20, pady=(10, 6))

        self.nav = {}
        for key, label in self.PAGES:
            row = ctk.CTkFrame(side, fg_color="transparent", corner_radius=8, height=44)
            row.pack(fill="x", padx=12, pady=2)
            row.pack_propagate(False)
            indicator = ctk.CTkFrame(row, fg_color="transparent", width=3, corner_radius=2)
            indicator.pack(side="left", fill="y", pady=6)
            btn = ctk.CTkButton(row, text=icon_text(ICON[key], label), anchor="w", command=lambda k=key: self.show_page(k),
                                fg_color="transparent", hover_color=C["surface2"], text_color=C["muted"],
                                font=font(13), corner_radius=8, height=42)
            btn.pack(side="left", fill="both", expand=True, padx=(4, 0))
            badge = ctk.CTkLabel(row, text="", font=font(11, True), text_color="#FFFFFF", fg_color="transparent",
                                 corner_radius=9, width=22, height=18)
            badge.place(relx=1.0, rely=0.5, x=-12, anchor="e")
            self.nav[key] = (row, indicator, btn, badge)

        task = ctk.CTkFrame(side, fg_color=C["surface"], border_color=C["hairline"], border_width=1, corner_radius=10)
        task.pack(side="bottom", fill="x", padx=12, pady=16)
        ctk.CTkLabel(task, text="MOTOR DE PRODUCCIÓN", font=font(10, True), text_color=C["submuted"], anchor="w").pack(fill="x", padx=14, pady=(12, 4))
        self.task_label = ctk.CTkLabel(task, text=icon_text(ICON["dot"], "Sin tareas en curso"), font=font(12),
                                       text_color=C["muted"], anchor="w", justify="left", wraplength=198)
        self.task_label.pack(fill="x", padx=14, pady=(0, 8))
        self.task_bar = ctk.CTkProgressBar(task, height=4, corner_radius=2, fg_color=C["surface2"], progress_color=C["accent"])
        self.task_bar.set(0)
        self.task_bar.pack(fill="x", padx=14, pady=(0, 10))
        default_eng = normalize_render_engine(getattr(settings, "RENDER_ENGINE", "ffmpeg"))
        eng_foot = "Ruta B Motion" if default_eng == "motion_html" else "Ruta A FFmpeg"
        self.sidebar_engine_lbl = ctk.CTkLabel(
            task, text=f"Motor local · {eng_foot} · 1080×1920", font=font(10), text_color=C["submuted"], anchor="w"
        )
        self.sidebar_engine_lbl.pack(fill="x", padx=14, pady=(0, 12))

    def show_page(self, key: str):
        self.current_page = key
        for k, (row, indicator, btn, _) in self.nav.items():
            active = k == key
            row.configure(fg_color=C["surface2"] if active else "transparent")
            indicator.configure(fg_color=C["accent"] if active else "transparent")
            btn.configure(text_color=C["ink"] if active else C["muted"], font=font(13, active),
                          hover_color=C["surface2"] if not active else C["surface3"])
        for k, page in self.pages.items():
            if k == key:
                page.grid(row=0, column=0, sticky="nsew")
            else:
                page.grid_forget()
        {"review": self._refresh_review, "history": self._refresh_history, "status": self._refresh_status}.get(key, lambda: None)()
        self._refresh_badges()

    def _refresh_badges(self):
        jobs = load_jobs()
        pending = sum(1 for j in jobs if j["status"] in ("passed", "needs_review"))
        problems = sum(1 for j in jobs if j["status"] in ("partial", "publish_failed"))
        issues = sum(1 for _, ok, req, _ in run_diagnostics() if req and not ok) + (1 if free_disk_gb() < LOW_DISK_GB else 0)
        badge_specs = {
            "review": (pending, C["accent_text"], C["accent_bg"]),
            "history": (problems, C["error"], C["error_bg"]),
            "status": (issues, C["warn"], C["warn_bg"]),
        }
        for key, (count, color, bg) in badge_specs.items():
            badge = self.nav[key][3]
            badge.configure(text=str(count) if count else "", text_color=color,
                            fg_color=bg if count else "transparent")

    def _page(self, title: str, subtitle: str) -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
        page = ctk.CTkFrame(self.main, fg_color=C["canvas"], corner_radius=0)
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(page, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=32, pady=(28, 16))

        top_row = ctk.CTkFrame(head, fg_color="transparent")
        top_row.pack(fill="x")
        ctk.CTkLabel(top_row, text=title, font=font(24, True), text_color=C["ink"], anchor="w").pack(side="left")

        fmt_pill = ctk.CTkFrame(top_row, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=6)
        fmt_pill.pack(side="right")
        ctk.CTkLabel(fmt_pill, text="  9:16 VERTICAL · FULL HD  ", font=font(10, True), text_color=C["accent_text"], height=24).pack()

        ctk.CTkLabel(head, text=subtitle, font=font(13), text_color=C["muted"], anchor="w").pack(anchor="w", pady=(4, 0))
        body = ctk.CTkFrame(page, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=32, pady=(0, 28))
        return page, body

    # ---------------- Crear video ----------------
    def _build_create_page(self):
        page, body = self._page("Crear video", "Generación automatizada de documental histórico con guion, narración neural, imágenes y montaje.")
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=1)

        form = card(body)
        form.grid(row=0, column=0, sticky="ew")

        form_hdr = ctk.CTkFrame(form, fg_color="transparent")
        form_hdr.pack(fill="x", padx=24, pady=(20, 8))
        ctk.CTkLabel(form_hdr, text="TEMA CENTRAL DEL DOCUMENTAL", font=font(11, True), text_color=C["accent_text"], anchor="w").pack(side="left")
        ctk.CTkLabel(form_hdr, text="Narrativa de retención · Estilo visual de época", font=font(11), text_color=C["submuted"], anchor="e").pack(side="right")

        self.topic_entry = ctk.CTkEntry(form, height=48, font=font(14), fg_color=C["surface2"], border_color=C["hairline2"],
                                        border_width=1, corner_radius=8, text_color=C["ink"],
                                        placeholder_text="Escribe el tema histórico o elige una sugerencia de abajo…", placeholder_text_color=C["submuted"])
        self.topic_entry.pack(fill="x", padx=24)
        self.topic_entry.bind("<Return>", lambda e: self.start_create())

        chips = ctk.CTkFrame(form, fg_color="transparent")
        chips.pack(fill="x", padx=24, pady=(10, 0))
        ctk.CTkLabel(chips, text="Sugerencias:", font=font(11, True), text_color=C["submuted"]).pack(side="left", padx=(0, 8))
        presets = [
            "La explosión de Chernóbil (1986)",
            "Batalla de Carabobo",
            "El Robo al Banco Ueno",
            "El misterio de D.B. Cooper",
        ]
        for p_topic in presets:
            btn = ctk.CTkButton(
                chips, text=p_topic, font=font(11), height=26, corner_radius=6,
                fg_color=C["surface2"], hover_color=C["surface3"], text_color=C["ink_muted"],
                border_width=1, border_color=C["hairline"],
                command=lambda t=p_topic: self._set_suggested_topic(t)
            )
            btn.pack(side="left", padx=4)

        row = ctk.CTkFrame(form, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(16, 10))

        dur_box = ctk.CTkFrame(row, fg_color="transparent")
        dur_box.pack(side="left")
        ctk.CTkLabel(dur_box, text="Duración objetivo", font=font(12, True), text_color=C["muted"]).pack(side="left", padx=(0, 10))
        self.duration_seg = ctk.CTkSegmentedButton(dur_box, values=list(DURATIONS), font=font(12, True), height=36,
                                                   fg_color=C["surface2"], selected_color=C["accent"],
                                                   selected_hover_color=C["accent_hover"], unselected_color=C["surface2"],
                                                   unselected_hover_color=C["surface3"], text_color=C["ink"], corner_radius=8)
        self.duration_seg.set("2,5 min")
        self.duration_seg.pack(side="left")

        row_eng = ctk.CTkFrame(form, fg_color="transparent")
        row_eng.pack(fill="x", padx=24, pady=(2, 6))

        eng_box = ctk.CTkFrame(row_eng, fg_color="transparent")
        eng_box.pack(side="left")
        ctk.CTkLabel(eng_box, text="Motor visual", font=font(12, True), text_color=C["muted"]).pack(side="left", padx=(0, 14))
        default_eng = normalize_render_engine(getattr(settings, "RENDER_ENGINE", "ffmpeg"))
        self.engine_seg = ctk.CTkSegmentedButton(
            eng_box,
            values=list(RENDER_ENGINES),
            font=font(12, True),
            height=36,
            fg_color=C["surface2"],
            selected_color=C["accent"],
            selected_hover_color=C["accent_hover"],
            unselected_color=C["surface2"],
            unselected_hover_color=C["surface3"],
            text_color=C["ink"],
            corner_radius=8,
            command=self._on_engine_change,
        )
        self.engine_seg.set(RENDER_ENGINE_LABELS[default_eng])
        self.engine_seg.pack(side="left")

        self.create_btn = button(row_eng, "Crear documental", self.start_create, "primary", ICON["create"], width=180, height=42)
        self.create_btn.pack(side="right")
        self.cancel_btn = button(row_eng, "Cancelar", self.cancel_task, "ghost", height=42, state="disabled")
        self.cancel_btn.pack(side="right", padx=8)

        self.engine_hint = ctk.CTkLabel(
            form,
            text=ENGINE_HINTS[default_eng],
            font=font(11),
            text_color=C["submuted"],
            anchor="w",
            justify="left",
        )
        self.engine_hint.pack(fill="x", padx=24, pady=(0, 18))

        prog = card(body)
        prog.grid(row=1, column=0, sticky="nsew", pady=(16, 0))

        top = ctk.CTkFrame(prog, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(18, 6))
        ctk.CTkLabel(top, text="PIPELINE DE GENERACIÓN (6 ETAPAS)", font=font(11, True), text_color=C["accent_text"]).pack(side="left")
        self.create_status = ctk.CTkLabel(top, text="En espera de tarea", font=font(12, True), text_color=C["muted"])
        self.create_status.pack(side="right")

        steps = ctk.CTkFrame(prog, fg_color="transparent")
        steps.pack(fill="x", padx=24, pady=(10, 12))
        self.step_widgets = []
        for i, (name, sub) in enumerate(STEPS_INFO):
            steps.grid_columnconfigure(i, weight=1)
            cell = ctk.CTkFrame(steps, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=8, height=62)
            cell.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0))

            icon = ctk.CTkLabel(cell, text=str(i + 1), font=font(11, True), text_color=C["submuted"], width=26, height=26,
                                fg_color=C["surface3"], corner_radius=13)
            icon.pack(side="left", padx=(10, 8), pady=12)

            txt_box = ctk.CTkFrame(cell, fg_color="transparent")
            txt_box.pack(side="left", fill="y", pady=10)
            label = ctk.CTkLabel(txt_box, text=name, font=font(12, True), text_color=C["muted"], anchor="w")
            label.pack(anchor="w")
            sub_label = ctk.CTkLabel(txt_box, text=sub, font=font(10), text_color=C["submuted"], anchor="w")
            sub_label.pack(anchor="w")

            self.step_widgets.append((cell, icon, label, sub_label))

        self.progress = ctk.CTkProgressBar(prog, height=6, corner_radius=3, fg_color=C["surface2"], progress_color=C["accent"])
        self.progress.set(0)
        self.progress.pack(fill="x", padx=24, pady=(6, 12))

        self.create_msg = ctk.CTkLabel(prog, text="Tiempo estimado de producción: 4–8 minutos (con flujo paralelo y GPU). Puedes usar las otras secciones mientras tanto.",
                                       font=font(12), text_color=C["muted"], anchor="w", justify="left", wraplength=820)
        self.create_msg.pack(fill="x", padx=24)

        self.log_toggle = button(prog, "Ver registro técnico del pipeline", self._toggle_log, "ghost", height=32)
        self.log_toggle.pack(anchor="w", padx=18, pady=(10, 4))

        self.log = ctk.CTkTextbox(prog, font=("Consolas", 12), fg_color="#0A0B0E", text_color="#E2E8F0", corner_radius=8,
                                  border_color=C["hairline"], border_width=1, wrap="word")
        self.log.configure(state="disabled")
        self._log_visible = False
        return page

    def _on_engine_change(self, choice: str):
        eng = RENDER_ENGINES.get(choice, "ffmpeg")
        if hasattr(self, "engine_hint"):
            if eng == "motion_html" and not _check_motion_html_available():
                self.engine_hint.configure(
                    text="Aviso: falta Playwright o Edge para Ruta B; se requiere instalarlo para Motion HTML.",
                    text_color=C["warn"],
                )
            else:
                self.engine_hint.configure(text=ENGINE_HINTS[eng], text_color=C["submuted"])
        if hasattr(self, "sidebar_engine_lbl"):
            foot = "Ruta B Motion" if eng == "motion_html" else "Ruta A FFmpeg"
            self.sidebar_engine_lbl.configure(text=f"Motor local · {foot} · 1080×1920")
        if hasattr(self, "step_widgets") and len(self.step_widgets) >= 5:
            self.step_widgets[4][3].configure(text="Motion HTML" if eng == "motion_html" else "Edición FFmpeg")

    def _set_suggested_topic(self, topic: str):
        self.topic_entry.delete(0, "end")
        self.topic_entry.insert(0, topic)
        self.topic_entry.focus_set()

    def _toggle_log(self):
        self._log_visible = not self._log_visible
        if self._log_visible:
            self.log.pack(fill="both", expand=True, padx=24, pady=(0, 20))
            self.log_toggle.configure(text="Ocultar registro técnico")
        else:
            self.log.pack_forget()
            self.log_toggle.configure(text="Ver registro técnico del pipeline")

    def _set_step(self, index: int, state: str):
        cell, icon, label, sub_label = self.step_widgets[index]
        if state == "done":
            icon.configure(text=ICON["check"], font=(ICONS_FONT, 11), text_color="#FFFFFF", fg_color=C["ok"])
            label.configure(text_color=C["ink"], font=font(12, True))
            sub_label.configure(text_color=C["ok"])
            cell.configure(fg_color=C["surface2"], border_color=C["ok_border"])
        elif state == "running":
            icon.configure(text=str(index + 1), font=font(11, True), text_color="#FFFFFF", fg_color=C["accent"])
            label.configure(text_color=C["ink"], font=font(12, True))
            sub_label.configure(text_color=C["accent_text"])
            cell.configure(fg_color=C["accent_bg"], border_color=C["accent_border"])
        elif state == "error":
            icon.configure(text=ICON["close"], font=(ICONS_FONT, 10), text_color="#FFFFFF", fg_color=C["error"])
            label.configure(text_color=C["error"], font=font(12, True))
            sub_label.configure(text_color=C["error"])
            cell.configure(fg_color=C["error_bg"], border_color=C["error_border"])
        else:
            icon.configure(text=str(index + 1), font=font(11, True), text_color=C["submuted"], fg_color=C["surface3"])
            label.configure(text_color=C["muted"], font=font(12))
            sub_label.configure(text_color=C["submuted"])
            cell.configure(fg_color=C["surface2"], border_color=C["hairline"])

    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start_create(self):
        topic = self.topic_entry.get().strip()
        if not topic:
            self.create_msg.configure(text="Escribe el tema del video antes de crearlo.", text_color=C["warn"])
            self.topic_entry.focus_set()
            return
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso. Espera a que termine o cancélala.")
            return
        if free_disk_gb() < LOW_DISK_GB and not messagebox.askyesno(
                "Poco espacio en disco", f"Quedan {free_disk_gb():.1f} GB libres y un video necesita unos 2 GB temporales. ¿Continuar?"):
            return
        for i in range(len(STEPS)):
            self._set_step(i, "pending")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.progress.set(0)
        self._begin_task("create", ["--topic", topic, "--aspect-ratio", "9:16", "--duration-minutes",
                                    DURATIONS[self.duration_seg.get()],
                                    "--render-engine", RENDER_ENGINES.get(self.engine_seg.get(), "ffmpeg"),
                                    "--no-social-pack"])
        self.create_status.configure(text=f"Creando: {topic}", text_color=C["accent_text"])
        self.create_msg.configure(text="Flujo en paralelo activo (~4–8 min). Puedes usar las otras secciones mientras tanto.", text_color=C["muted"])

    # ---------------- Revisar y publicar ----------------
    def _build_review_page(self):
        page, body = self._page("Revisar y publicar", "Inspecciona cada escena, reemplaza imágenes al instante y publica en YouTube, Instagram y TikTok.")
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.review_list = ctk.CTkScrollableFrame(body, width=330, fg_color=C["surface"], corner_radius=12, border_width=1,
                                                  border_color=C["hairline"], scrollbar_button_color=C["surface3"],
                                                  scrollbar_button_hover_color=C["hairline2"])
        self.review_list.grid(row=0, column=0, sticky="nsw")
        self.review_detail = ctk.CTkScrollableFrame(body, fg_color=C["surface"], corner_radius=12, border_width=1,
                                                    border_color=C["hairline"], scrollbar_button_color=C["surface3"],
                                                    scrollbar_button_hover_color=C["hairline2"])
        self.review_detail.grid(row=0, column=1, sticky="nsew", padx=(16, 0))
        return page

    def _refresh_review(self):
        for child in self.review_list.winfo_children():
            child.destroy()
        self.review_jobs = {str(j["dir"]): j for j in load_jobs() if j["status"] in ("passed", "needs_review", "publish_failed", "partial")}
        if self.selected_review not in self.review_jobs:
            self.selected_review = next(iter(self.review_jobs), None)
            self.selected_scene_idx = None
        ctk.CTkLabel(self.review_list, text=f"PENDIENTES · {len(self.review_jobs)}", font=font(11, True),
                     text_color=C["muted"], anchor="w").pack(fill="x", padx=14, pady=(12, 6))
        for key, job in self.review_jobs.items():
            selected = key == self.selected_review
            item = ctk.CTkFrame(self.review_list, fg_color=C["surface2"] if selected else "transparent", corner_radius=10,
                                border_width=1, border_color=C["accent"] if selected else C["hairline"])
            item.pack(fill="x", padx=6, pady=3)
            title = ctk.CTkLabel(item, text=job["title"], font=font(13, True), text_color=C["ink"] if selected else C["ink_muted"], anchor="w",
                                 justify="left", wraplength=270)
            title.pack(fill="x", padx=14, pady=(12, 6))
            meta = ctk.CTkFrame(item, fg_color="transparent")
            meta.pack(fill="x", padx=14, pady=(0, 12))
            pill(meta, job["status"]).pack(side="left")
            ctk.CTkLabel(meta, text=job["created"].replace("T", "  ")[:17], font=font(12), text_color=C["muted"]).pack(side="right")
            for w in (item, title, meta, *meta.winfo_children()):
                w.bind("<Button-1>", lambda e, k=key: self._select_review(k))
                w.configure(cursor="hand2")
        self._render_review_detail()

    def _select_review(self, key: str):
        self.selected_review = key
        self.selected_scene_idx = None
        self._refresh_review()

    def _render_review_detail(self):
        for child in self.review_detail.winfo_children():
            child.destroy()
        self._scene_thumb_refs.clear()
        self._scene_cards.clear()

        job = self.review_jobs.get(self.selected_review) if self.selected_review else None
        if not job:
            empty = ctk.CTkFrame(self.review_detail, fg_color="transparent")
            empty.pack(expand=True, pady=120)
            ctk.CTkLabel(empty, text=ICON["check"], font=(ICONS_FONT, 28), text_color=C["ok"], fg_color=C["ok_bg"],
                         width=60, height=60, corner_radius=30).pack()
            ctk.CTkLabel(empty, text="Bandeja de revisión al día", font=font(17, True), text_color=C["ink"]).pack(pady=(14, 4))
            ctk.CTkLabel(empty, text="No hay documentales pendientes de revisión en este momento.", font=font(13), text_color=C["muted"]).pack()
            button(empty, "Crear documental", lambda: self.show_page("create"), "primary", ICON["create"]).pack(pady=(16, 0))
            return

        report = job["report"]
        manifest = _read_json(job["dir"] / "images" / "image_manifest.json")
        manifest_scenes = manifest.get("scenes", {})
        script_data = _read_json(job["dir"] / "aligned_scenes.json") or _read_json(job["dir"] / "script.json")
        script_scenes = script_data.get("scenes", [])
        merged_map = {int(k): v for k, v in (report.get("merged_scenes") or {}).items()}
        failing_set = set(int(s) for s in (report.get("failing_scenes") or []))
        pad = dict(padx=20)

        ctk.CTkLabel(self.review_detail, text="REVISIÓN MASTER DE PRODUCCIÓN", font=font(10, True),
                     text_color=C["accent_text"], anchor="w").pack(fill="x", pady=(16, 2), **pad)
        ctk.CTkLabel(self.review_detail, text=job["title"], font=font(18, True), text_color=C["ink"], anchor="w",
                     justify="left", wraplength=540).pack(fill="x", pady=(0, 8), **pad)

        job_engine = normalize_render_engine(report.get("render_engine"))
        status_row = ctk.CTkFrame(self.review_detail, fg_color="transparent")
        status_row.pack(fill="x", **pad)
        if _gate_passed(report):
            pill(status_row, "passed").pack(side="left")
            detail = f"Escenas unidas con la anterior: {', '.join(str(k) for k in merged_map)}" if merged_map else "Todas las escenas tienen imagen aprobada."
        else:
            pill(status_row, "needs_review").pack(side="left")
            approved, total = approved_images(job)
            failing = ", ".join(str(s) for s in sorted(failing_set))
            detail = (f"Solo {approved} de {total} imágenes pasaron la revisión visual"
                      + (f" (fallan las escenas {failing})" if failing else "")
                      + ". Haz clic en cualquier escena roja para reemplazarla o usa «Reparar escenas».")
        eng_badge = ctk.CTkLabel(
            status_row,
            text=f"  {RENDER_ENGINE_LABELS[job_engine]}  ",
            font=font(11, True),
            text_color=C["accent_text"] if job_engine == "motion_html" else C["ink_muted"],
            fg_color=C["accent_bg"] if job_engine == "motion_html" else C["surface2"],
            corner_radius=6,
            height=24,
        )
        eng_badge.pack(side="left", padx=(8, 0))
        ctk.CTkLabel(self.review_detail, text=detail, font=font(12), text_color=C["ink_muted"], anchor="w", justify="left",
                     wraplength=540).pack(fill="x", pady=(6, 0), **pad)

        question = (report.get("closing_question") or "").strip()
        if question:
            box = ctk.CTkFrame(self.review_detail, fg_color=C["accent_bg"], border_color=C["accent_border"], border_width=1, corner_radius=10)
            box.pack(fill="x", pady=(12, 0), **pad)
            text = ctk.CTkFrame(box, fg_color="transparent")
            text.pack(side="left", fill="x", expand=True, padx=16, pady=10)
            ctk.CTkLabel(text, text=icon_text(ICON["dot"], "Comentario fijado sugerido (TikTok / YouTube Shorts)"), font=font(11, True),
                         text_color=C["accent_text"], anchor="w").pack(anchor="w")
            ctk.CTkLabel(text, text=f"«{question}»", font=font(13), text_color=C["ink"], anchor="w", justify="left",
                         wraplength=480).pack(anchor="w", pady=(2, 0))
            button(box, "Copiar", lambda q=question: self._copy_comment(q), "secondary", ICON["copy"], width=100, height=32).pack(side="right", padx=14)

        actions = ctk.CTkFrame(self.review_detail, fg_color=C["surface2"], border_color=C["hairline2"], border_width=1, corner_radius=10)
        actions.pack(fill="x", pady=(12, 4), **pad)
        eng_bar = ctk.CTkFrame(actions, fg_color="transparent")
        eng_bar.pack(fill="x", padx=14, pady=(12, 8))
        ctk.CTkLabel(eng_bar, text="Motor de re-montaje:", font=font(12, True), text_color=C["muted"]).pack(side="left", padx=(0, 10))
        self.review_engine_seg = ctk.CTkSegmentedButton(
            eng_bar,
            values=list(RENDER_ENGINES),
            font=font(11, True),
            height=30,
            fg_color=C["surface"],
            selected_color=C["accent"],
            selected_hover_color=C["accent_hover"],
            unselected_color=C["surface"],
            unselected_hover_color=C["surface3"],
            text_color=C["ink"],
            corner_radius=6,
        )
        self.review_engine_seg.set(RENDER_ENGINE_LABELS[job_engine])
        self.review_engine_seg.pack(side="left")

        actions_top = ctk.CTkFrame(actions, fg_color="transparent")
        actions_top.pack(fill="x", padx=14, pady=(0, 8))
        actions_bot = ctk.CTkFrame(actions, fg_color="transparent")
        actions_bot.pack(fill="x", padx=14, pady=(0, 12))

        self.repair_btn = None
        self.reassemble_btn = None
        if _gate_passed(report):
            self.publish_btn = button(actions_top, "Publicar en redes (Shorts/Reels/TikTok)", self._publish_selected, "primary",
                                      ICON["send"], height=38)
            self.publish_btn.pack(side="left", padx=(0, 8))
            self.reassemble_btn = button(actions_top, "Re-montar video", self._reassemble_selected, "secondary", ICON["refresh"], height=38)
            self.reassemble_btn.pack(side="left", padx=(0, 8))
        else:
            self.repair_btn = button(actions_top, "Reparar escenas", self._repair_selected, "primary", height=38)
            self.repair_btn.pack(side="left", padx=(0, 8))
            self.reassemble_btn = button(actions_top, "Re-montar video", self._reassemble_selected, "secondary", ICON["refresh"], height=38)
            self.reassemble_btn.pack(side="left", padx=(0, 8))
            self.publish_btn = button(actions_top, "Publicar igualmente", self._publish_selected, "secondary", ICON["send"], height=38)
            self.publish_btn.pack(side="left")

        button(actions_bot, "Ver video", self._play_selected, "secondary", ICON["play"], height=34).pack(side="left", padx=(0, 8))
        self.web_btn = button(actions_bot, "Crónica web", self._publish_web_story, "accent", ICON["link"], height=34)
        self.web_btn.pack(side="left", padx=(0, 8))
        button(actions_bot, "Descartar", self._discard_selected, "danger", height=34).pack(side="left")

        if self.runner.busy:
            self.publish_btn.configure(state="disabled")
            self.web_btn.configure(state="disabled")
            self.review_engine_seg.configure(state="disabled")
            if self.repair_btn:
                self.repair_btn.configure(state="disabled")
            if self.reassemble_btn:
                self.reassemble_btn.configure(state="disabled")

        self.review_msg = ctk.CTkLabel(self.review_detail, text="", font=font(13), text_color=C["ink_muted"], anchor="w",
                                       justify="left", wraplength=540)
        self.review_msg.pack(fill="x", pady=(4, 4), **pad)

        # Grilla interactiva de escenas (o fallback a hoja de contacto estática)
        images_dir = job["dir"] / "images"
        scene_files = sorted(images_dir.glob("scene_*.png"))
        total_scenes = max(len(script_scenes), len(scene_files))

        if total_scenes and scene_files:
            if self.selected_scene_idx is None or not (1 <= self.selected_scene_idx <= total_scenes):
                self.selected_scene_idx = min(failing_set) if failing_set else 1

            grid_hdr = ctk.CTkFrame(self.review_detail, fg_color="transparent")
            grid_hdr.pack(fill="x", pady=(10, 4), **pad)
            ctk.CTkLabel(grid_hdr, text="ESCENAS (clic para editar)", font=font(10, True),
                         text_color=C["submuted"]).pack(side="left")
            ctk.CTkLabel(grid_hdr, text="● Ok   ● Unida   ● Problema",
                         font=font(11), text_color=C["muted"]).pack(side="right")

            grid_box = ctk.CTkFrame(self.review_detail, fg_color="#0A0B0E", border_color=C["hairline"], border_width=1, corner_radius=10)
            grid_box.pack(fill="x", pady=(0, 8), **pad)

            cols = 6
            for c_i in range(cols):
                grid_box.grid_columnconfigure(c_i, weight=1)

            for s_idx in range(1, total_scenes + 1):
                img_file = images_dir / f"scene_{s_idx:03d}.png"
                entry = manifest_scenes.get(str(s_idx), {})
                audit = entry.get("audit", "unaudited")
                is_merged = s_idx in merged_map
                is_bad = (s_idx in failing_set or audit not in ("approved", "disabled")) and not is_merged
                border_col = C["warn"] if is_merged else (C["error"] if is_bad else C["ok"])

                tile = ctk.CTkFrame(grid_box, fg_color=C["surface2"], border_color=border_col, border_width=2, corner_radius=8)
                tile.grid(row=(s_idx - 1) // cols, column=(s_idx - 1) % cols, padx=5, pady=5)
                self._scene_cards[s_idx] = tile

                if img_file.exists():
                    with Image.open(img_file) as im:
                        rgb = im.convert("RGB")
                    tw, th = (80, 142) if rgb.height >= rgb.width else (112, 63)
                    ctk_img = ctk.CTkImage(light_image=rgb, dark_image=rgb, size=(tw, th))
                    self._scene_thumb_refs.append(ctk_img)
                    lbl_img = ctk.CTkLabel(tile, image=ctk_img, text="")
                    lbl_img.pack(padx=3, pady=3)
                else:
                    lbl_img = ctk.CTkLabel(tile, text="Sin imagen", width=80, height=110, font=font(10), text_color=C["muted"])
                    lbl_img.pack(padx=3, pady=3)

                badge_bg = C["warn_bg"] if is_merged else (C["error_bg"] if is_bad else C["ok_bg"])
                badge_fg = C["warn"] if is_merged else (C["error"] if is_bad else C["ok"])
                lbl_num = ctk.CTkLabel(tile, text=f"#{s_idx}", font=font(11, True), text_color=badge_fg, fg_color=badge_bg, corner_radius=4, height=20)
                lbl_num.pack(fill="x", padx=3, pady=(0, 3))

                for w in (tile, lbl_img, lbl_num):
                    w.bind("<Button-1>", lambda e, idx=s_idx: self._select_scene(idx))
                    w.configure(cursor="hand2")

            self.inspector_frame = ctk.CTkFrame(self.review_detail, fg_color=C["surface2"], border_color=C["hairline2"], border_width=1, corner_radius=10)
            self.inspector_frame.pack(fill="x", pady=(4, 14), **pad)
            self._render_scene_inspector(job, script_scenes, manifest_scenes, merged_map, failing_set)
        else:
            sheet = Path(report.get("contact_sheet", ""))
            if sheet.exists():
                with Image.open(sheet) as im:
                    im = im.convert("RGB")
                width = 620
                height = int(im.height * width / im.width)
                self._sheet_image = ctk.CTkImage(light_image=im, dark_image=im, size=(width, height))
                sheet_frame = ctk.CTkFrame(self.review_detail, fg_color="#0A0B0E", border_color=C["hairline"], border_width=1, corner_radius=10)
                sheet_frame.pack(anchor="w", pady=(14, 12), **pad)
                ctk.CTkLabel(sheet_frame, image=self._sheet_image, text="").pack(padx=3, pady=3)

    def _select_scene(self, scene_idx: int):
        self.selected_scene_idx = scene_idx
        job = self._selected_job()
        if not job:
            return
        report = job["report"]
        manifest_scenes = _read_json(job["dir"] / "images" / "image_manifest.json").get("scenes", {})
        script_data = _read_json(job["dir"] / "aligned_scenes.json") or _read_json(job["dir"] / "script.json")
        script_scenes = script_data.get("scenes", [])
        merged_map = {int(k): v for k, v in (report.get("merged_scenes") or {}).items()}
        failing_set = set(int(s) for s in (report.get("failing_scenes") or []))
        self._render_scene_inspector(job, script_scenes, manifest_scenes, merged_map, failing_set)

    def _render_scene_inspector(self, job: dict, script_scenes: list, manifest_scenes: dict, merged_map: dict, failing_set: set):
        for child in self.inspector_frame.winfo_children():
            child.destroy()

        s_idx = self.selected_scene_idx or 1
        for idx, card_w in self._scene_cards.items():
            entry_i = manifest_scenes.get(str(idx), {})
            audit_i = entry_i.get("audit", "unaudited")
            is_m = idx in merged_map
            is_b = (idx in failing_set or audit_i not in ("approved", "disabled")) and not is_m
            base_col = C["warn"] if is_m else (C["error"] if is_b else C["ok"])
            card_w.configure(
                border_color=C["accent_text"] if idx == s_idx else base_col,
                border_width=3 if idx == s_idx else 2,
                fg_color=C["accent_bg"] if idx == s_idx else C["surface2"],
            )

        entry = manifest_scenes.get(str(s_idx), {})
        sc = script_scenes[s_idx - 1] if 0 <= (s_idx - 1) < len(script_scenes) else {}
        source = entry.get("source") or "desconocida"
        audit = entry.get("audit") or "unaudited"
        reason = entry.get("reason") or "Sin observaciones."
        narration = sc.get("narration_text") or ""

        top = ctk.CTkFrame(self.inspector_frame, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(12, 4))
        ctk.CTkLabel(top, text=f"INSPECTOR DE ESCENA #{s_idx}", font=font(11, True), text_color=C["accent_text"]).pack(side="left")
        status_txt = "APROBADA" if audit == "approved" else ("UNIDA A ANTERIOR" if s_idx in merged_map else audit.upper())
        status_col = C["ok"] if audit == "approved" else (C["warn"] if s_idx in merged_map else C["error"])
        ctk.CTkLabel(top, text=f"Fuente: {source}  ·  Estado: {status_txt}", font=font(11, True), text_color=status_col).pack(side="right")

        if narration:
            ctk.CTkLabel(self.inspector_frame, text=f"Narración: «{narration}»", font=font(12), text_color=C["ink"],
                         anchor="w", justify="left", wraplength=510).pack(fill="x", padx=16, pady=(2, 2))
        ctk.CTkLabel(self.inspector_frame, text=f"Diagnóstico QA: {reason}", font=font(12),
                     text_color=C["ink_muted"] if audit == "approved" else C["warn"],
                     anchor="w", justify="left", wraplength=510).pack(fill="x", padx=16, pady=(0, 8))

        ctrl_entry = ctk.CTkFrame(self.inspector_frame, fg_color="transparent")
        ctrl_entry.pack(fill="x", padx=16, pady=(0, 8))
        default_q = sc.get("search_keywords") or (sc.get("archive_queries") or [""])[0] or ""
        self.scene_query_entry = ctk.CTkEntry(
            ctrl_entry, height=34, font=font(12), fg_color=C["surface"], border_color=C["hairline2"],
            border_width=1, corner_radius=6, text_color=C["ink"],
            placeholder_text="Consulta en español o inglés (ej: Simón Bolívar retrato, 1823 frigate)...",
            placeholder_text_color=C["submuted"],
        )
        self.scene_query_entry.pack(fill="x", expand=True)
        if default_q:
            self.scene_query_entry.insert(0, default_q)

        ctrl_btns = ctk.CTkFrame(self.inspector_frame, fg_color="transparent")
        ctrl_btns.pack(fill="x", padx=16, pady=(0, 12))
        b1 = button(ctrl_btns, "Foto local…", lambda: self._replace_scene_local(s_idx), "secondary", ICON["folder"], height=34)
        b1.pack(side="left", padx=(0, 8))
        b2 = button(ctrl_btns, "Buscar archivo", lambda: self._search_scene_manual(s_idx, use_ai=False), "secondary", ICON["refresh"], height=34)
        b2.pack(side="left", padx=(0, 8))
        b3 = button(ctrl_btns, "Generar con IA", lambda: self._search_scene_manual(s_idx, use_ai=True), "accent", ICON["create"], height=34)
        b3.pack(side="left")
        if self.runner.busy:
            for btn_w in (b1, b2, b3):
                btn_w.configure(state="disabled")

    def _replace_scene_local(self, scene_idx: int):
        job = self._selected_job()
        if not job or self.runner.busy:
            return
        file_path = filedialog.askopenfilename(
            title=f"Seleccionar imagen para Escena #{scene_idx}",
            filetypes=[("Imágenes", "*.png *.jpg *.jpeg *.webp"), ("Todos", "*.*")],
        )
        if not file_path:
            return
        self._begin_task("replace_scene", ["--replace-scene", str(job["dir"]), str(scene_idx), "--image-file", file_path])
        self.review_msg.configure(text=f"Aplicando imagen local a la escena #{scene_idx}…", text_color=C["accent_text"])

    def _search_scene_manual(self, scene_idx: int, use_ai: bool):
        job = self._selected_job()
        if not job or self.runner.busy:
            return
        query = (self.scene_query_entry.get() or "").strip() if hasattr(self, "scene_query_entry") else ""
        if not query:
            self.review_msg.configure(text="Escribe una consulta o descripción para la escena antes de buscar.", text_color=C["warn"])
            return
        args = ["--search-scene", str(job["dir"]), str(scene_idx), "--query", query]
        if use_ai:
            args.append("--use-ai")
        self._begin_task("search_scene", args)
        action = "Generando imagen con IA" if use_ai else "Buscando en archivos"
        self.review_msg.configure(text=f"{action} para escena #{scene_idx}…", text_color=C["accent_text"])

    def _reassemble_selected(self):
        job = self._selected_job()
        if not job or self.runner.busy:
            return
        choice = self.review_engine_seg.get() if hasattr(self, "review_engine_seg") else "Ruta A · FFmpeg"
        engine_key = RENDER_ENGINES.get(choice, "ffmpeg")
        self._begin_task("reassemble", ["--reassemble-job", str(job["dir"]), "--render-engine", engine_key])
        self.review_msg.configure(text=f"Re-montando video con {choice} (1–2 min)…", text_color=C["accent_text"])

    def _selected_job(self):
        return self.review_jobs.get(self.selected_review) if self.selected_review else None

    def _copy_comment(self, question: str):
        self.clipboard_clear()
        self.clipboard_append(question)
        self.review_msg.configure(text="Pregunta copiada. Pégala como comentario y fíjala en TikTok y YouTube.", text_color=C["ok"])

    def _play_selected(self):
        job = self._selected_job()
        video = Path(job["report"].get("video_path", "")) if job else None
        if video and video.exists():
            os.startfile(video)
        else:
            self.review_msg.configure(text="No se encontró el archivo de video de este trabajo.", text_color=C["error"])

    def _publish_selected(self):
        job = self._selected_job()
        if not job:
            return
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso. Espera a que termine.")
            return
        warning = "" if _gate_passed(job["report"]) else (
            "\n\nATENCIÓN: este video NO superó el control de calidad."
            + ("\nMotivo: " + "; ".join(job["report"].get("reasons") or []) if job["report"].get("reasons") else "")
            + "\nRecomendado: pulsa «No», repara las escenas y vuelve a montar.")
        if not messagebox.askyesno("Confirmar publicación",
                                   f"Se publicará AHORA y de forma pública en YouTube, Instagram y TikTok:\n\n«{job['title']}»{warning}\n\n¿Publicar?",
                                   icon="warning"):
            return
        approved, total = approved_images(job)
        if total and approved / total < MIN_APPROVED_RATIO and not messagebox.askyesno(
                "Pocas imágenes aprobadas",
                f"Solo {approved} de {total} imágenes pasaron la revisión visual. Las demás pueden mostrar cosas que no "
                "corresponden a la historia (objetos modernos, texto inventado…).\n\n"
                "Recomendado: pulsa «No» y usa «Reparar escenas».\n\n¿Publicar de todas formas?",
                icon="warning", default="no"):
            return
        args = ["--publish-job", str(job["dir"])]
        if not _gate_passed(job["report"]):
            args.append("--publish-unreviewed")  # confirmado dos veces en los avisos
        self._begin_task("publish", args)
        self.review_msg.configure(text="Publicando… puede tardar unos minutos (se sube el video y se redactan los textos).",
                                  text_color=C["accent_text"])

    def _repair_selected(self):
        job = self._selected_job()
        if not job:
            return
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso. Espera a que termine.")
            return
        approved, total = approved_images(job)
        if not messagebox.askyesno("Reparar escenas",
                                   f"Se buscarán imágenes nuevas solo para las escenas rechazadas ({total - approved} de {total}) "
                                   "y se volverá a montar el video. Tarda unos 5–15 minutos y no publica nada.\n\n¿Reparar?"):
            return
        choice = self.review_engine_seg.get() if hasattr(self, "review_engine_seg") else "Ruta A · FFmpeg"
        engine_key = RENDER_ENGINES.get(choice, "ffmpeg")
        self._begin_task("repair", ["--repair-job", str(job["dir"]), "--render-engine", engine_key])
        self.review_msg.configure(text=f"Reparando escenas ({choice})… al terminar verás el resultado actualizado.",
                                  text_color=C["accent_text"])

    def _discard_selected(self):
        job = self._selected_job()
        if not job or not messagebox.askyesno("Descartar video", f"¿Descartar «{job['title']}»? No se borra ningún archivo; solo deja de aparecer aquí."):
            return
        report = job["report"]
        report["status"] = "discarded"
        (job["dir"] / "quality_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.selected_review = None
        self._refresh_review()
        self._refresh_badges()

    def _publish_web_story(self):
        job = self._selected_job()
        if not job:
            return
        self._publish_web_story_from_job(job)

    def _publish_web_story_from_job(self, job: dict):
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso. Espera a que termine.")
            return
        if not messagebox.askyesno(
            "Publicar crónica web extendida",
            f"Se redactará una crónica histórica completa (+1.200 a 1.800 palabras) con capítulos, cronología y análisis documental para:\n\n«{job['title']}»\n\ny se sincronizará automáticamente con el Hub Web.\n\n¿Publicar crónica extendida en la web?",
            icon="question"
        ):
            return
        msg = "Redactando crónica histórica extendida (+1.200 palabras) y subiendo a la web…"
        if hasattr(self, "review_msg") and self.review_msg.winfo_exists():
            self.review_msg.configure(text=msg, text_color=C["accent_text"])
        if hasattr(self, "history_msg") and self.history_msg.winfo_exists():
            self.history_msg.configure(text=msg, text_color=C["accent_text"])
        self._begin_task("web_chronicle", ["--expand-job", str(job["dir"]), "--deploy"], script="exportar_historias_web.py")

    # ---------------- Historial ----------------
    def _build_history_page(self):
        page, body = self._page("Historial", "Videos producidos y publicados. Pulsa una plataforma para abrir la publicación.")
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(2, weight=1)
        bar = ctk.CTkFrame(body, fg_color="transparent")
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        button(bar, "Actualizar enlaces", self._refresh_links, "secondary", ICON["refresh"]).pack(side="left")
        button(bar, "Sincronizar archivo web", self._sync_all_web, "secondary", ICON["link"]).pack(side="left", padx=8)
        self.history_msg = ctk.CTkLabel(bar, text="", font=font(13), text_color=C["muted"], anchor="w", justify="left",
                                        wraplength=720)
        self.history_msg.pack(side="left", fill="x", expand=True, padx=14)
        self.history_alert = ctk.CTkFrame(body, fg_color=C["error_bg"], border_color=C["error_border"], border_width=1, corner_radius=10)
        self.history_list = ctk.CTkScrollableFrame(body, fg_color=C["surface"], corner_radius=12, border_width=1,
                                                   border_color=C["hairline"], scrollbar_button_color=C["surface3"],
                                                   scrollbar_button_hover_color=C["hairline2"])
        self.history_list.grid(row=2, column=0, sticky="nsew")
        return page

    def _sync_all_web(self):
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso.")
            return
        if not messagebox.askyesno(
            "Sincronizar Archivo Web",
            "¿Deseas exportar todos los documentales y desplegar la versión actualizada del Hub Web a producción en Vercel?",
            icon="question"
        ):
            return
        self.history_msg.configure(text="Sincronizando archivo web con Vercel…", text_color=C["accent_text"])
        self._begin_task("web_chronicle", ["--deploy"], script="exportar_historias_web.py")

    def _refresh_history(self):
        for child in self.history_list.winfo_children():
            child.destroy()
        jobs = load_jobs()
        if not jobs:
            ctk.CTkLabel(self.history_list, text="Todavía no hay videos. Crea el primero en «Crear video».",
                         font=font(14), text_color=C["muted"]).pack(pady=40)
            return
        # Columnas fijas para que fecha, estado y publicaciones queden alineadas en todas las filas
        cols = ((0, 120, 0), (1, 220, 1), (2, 160, 0), (3, 300, 0), (4, 38, 0), (5, 38, 0))

        def grid_cols(frame):
            for col, minsize, weight in cols:
                frame.grid_columnconfigure(col, minsize=minsize, weight=weight)

        head = ctk.CTkFrame(self.history_list, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=8, height=36)
        head.pack(fill="x", padx=6, pady=(10, 4))
        head.pack_propagate(False)
        grid_cols(head)
        for col, text in ((0, "FECHA"), (1, "VIDEO"), (2, "ESTADO"), (3, "PUBLICACIONES"), (4, ""), (5, "")):
            ctk.CTkLabel(head, text=text, font=font(11, True), text_color=C["muted"], anchor="w").grid(
                row=0, column=col, sticky="w", padx=(14 if col == 0 else 6, 6), pady=8)
        for job in jobs:
            row = ctk.CTkFrame(self.history_list, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=10)
            row.pack(fill="x", padx=6, pady=3)
            grid_cols(row)
            ctk.CTkLabel(row, text=job["created"].replace("T", " ")[:16], font=("Consolas", 12), text_color=C["muted"],
                         anchor="w").grid(row=0, column=0, sticky="w", padx=(14, 6), pady=12)
            ctk.CTkLabel(row, text=job["title"], font=font(13, True), text_color=C["ink"], anchor="w", justify="left",
                         wraplength=232).grid(row=0, column=1, sticky="w", padx=6, pady=8)
            pill(row, job["status"]).grid(row=0, column=2, sticky="w", padx=6)
            chips = ctk.CTkFrame(row, fg_color="transparent")
            chips.grid(row=0, column=3, sticky="w", padx=6)
            for p in PLATFORMS:
                info = job["publication"].get("platforms", {}).get(p, {})
                self._platform_chip(chips, job, p, info).pack(side="left", padx=3)
            button(row, "", lambda j=job: self._open_folder(j), "ghost", ICON["folder"], width=34,
                   height=32, font=(ICONS_FONT, 13)).grid(row=0, column=4, padx=(0, 2))
            button(row, "", lambda j=job: self._publish_web_story_from_job(j), "ghost", ICON["link"], width=34,
                   height=32, font=(ICONS_FONT, 13)).grid(row=0, column=5, padx=(0, 6))

    def _platform_chip(self, parent, job: dict, platform: str, info: dict) -> ctk.CTkButton:
        name = PLATFORM_NAMES[platform]
        status = info.get("status")
        if status == "success":
            text, color, bg, border = icon_text(ICON["link"] if info.get("link") else ICON["check"], name), C["ok"], C["ok_bg"], C["ok_border"]
        elif status:
            text, color, bg, border = icon_text(ICON["warn"], name), C["error"], C["error_bg"], C["error_border"]
        else:
            text, color, bg, border = name, C["submuted"], C["surface3"], C["hairline"]
        return ctk.CTkButton(parent, text=text, width=96, height=30, corner_radius=6, font=font(12, True),
                             fg_color=bg, hover_color=C["surface3"], text_color=color, border_width=1, border_color=border,
                             command=lambda: self._chip_clicked(job, platform, info))

    def _chip_clicked(self, job: dict, platform: str, info: dict):
        if info.get("link"):
            webbrowser.open(info["link"])
        elif info.get("status") == "success":
            self.history_msg.configure(text="Publicado; el enlace aparece al pulsar «Actualizar enlaces» en unos minutos.", text_color=C["muted"])
        elif info.get("status"):
            self._show_history_alert(job, platform, info)
        else:
            self.history_msg.configure(text=f"Este video no se envió a {PLATFORM_NAMES[platform]}.", text_color=C["muted"])

    def _show_history_alert(self, job: dict, platform: str, info: dict):
        for child in self.history_alert.winfo_children():
            child.destroy()
        self.history_alert.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        self.history_alert.configure(fg_color=C["error_bg"], border_width=1, border_color=C["error_border"], corner_radius=10)
        button(self.history_alert, "", self.history_alert.grid_forget, "ghost", ICON["close"], width=36,
               font=(ICONS_FONT, 12)).pack(side="right", padx=(0, 8), pady=10)
        button(self.history_alert, "Reintentar en las 3 plataformas",
               lambda: self._retry_all_platforms(job), "primary", ICON["refresh"]).pack(side="right", padx=6, pady=10)
        button(self.history_alert, f"Reintentar en {PLATFORM_NAMES[platform]}",
               lambda: self._retry_platform(job, platform), "secondary", ICON["refresh"]).pack(side="right", padx=6, pady=10)

        text = ctk.CTkFrame(self.history_alert, fg_color="transparent")
        text.pack(side="left", fill="both", expand=True, padx=16, pady=12)
        ctk.CTkLabel(text, text=icon_text(ICON["warn"], f"No se publicó en {PLATFORM_NAMES[platform]}: {job['title']}"),
                     font=font(13, True), text_color=C["error"], anchor="w", justify="left", wraplength=380).pack(anchor="w")
        ctk.CTkLabel(text, text=friendly_error(info.get("message", "")), font=font(13), text_color=C["ink"], anchor="w",
                     justify="left", wraplength=380).pack(anchor="w", pady=(2, 0))

    def _retry_platform(self, job: dict, platform: str):
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso.")
            return
        if not messagebox.askyesno("Reintentar publicación",
                                   f"Se publicará AHORA en {PLATFORM_NAMES[platform]}:\n\n«{job['title']}»\n\n¿Continuar?", icon="warning"):
            return
        self.history_alert.grid_forget()
        self.history_msg.configure(text=f"Publicando en {PLATFORM_NAMES[platform]}…", text_color=C["accent_text"])
        args = ["--publish-job", str(job["dir"]), "--publish-platforms", platform]
        if not _gate_passed(job["report"]):
            args.append("--publish-unreviewed")
        self._begin_task("publish", args)

    def _retry_all_platforms(self, job: dict):
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso.")
            return
        if not messagebox.askyesno("Reintentar publicación",
                                   f"Se publicará AHORA en YouTube, TikTok e Instagram:\n\n«{job['title']}»\n\n¿Continuar?", icon="warning"):
            return
        self.history_alert.grid_forget()
        self.history_msg.configure(text="Publicando en las 3 plataformas…", text_color=C["accent_text"])
        args = ["--publish-job", str(job["dir"])]
        if not _gate_passed(job["report"]):
            args.append("--publish-unreviewed")
        self._begin_task("publish", args)

    def _open_folder(self, job: dict):
        video = Path(job["report"].get("video_path", ""))
        os.startfile(video.parent if video.exists() else job["dir"])

    def _refresh_links(self):
        self.history_msg.configure(text="Consultando enlaces en Buffer…", text_color=C["accent_text"])

        def work():
            try:
                found = refresh_links(load_jobs())
                msg, color = f"Enlaces actualizados ({found} nuevos).", C["ok"]
            except Exception as e:
                msg, color = f"No se pudieron consultar los enlaces: {e}", C["error"]
            self.after(0, lambda: (self.history_msg.configure(text=msg, text_color=color), self._refresh_history()))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- Estado ----------------
    def _build_status_page(self):
        page, body = self._page("Estado del sistema", "Monitoreo de almacenamiento de trabajo, saldo de IA, credenciales y cola.")
        body.grid_columnconfigure((0, 1), weight=1, uniform="cols")
        body.grid_rowconfigure(2, weight=1)

        disk = card(body)
        disk.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(disk, text="ALMACENAMIENTO DE TRABAJO", font=font(10, True), text_color=C["submuted"], anchor="w").pack(anchor="w", padx=24, pady=(18, 0))
        self.disk_value = ctk.CTkLabel(disk, text="—", font=font(32, True), text_color=C["ink"], anchor="w")
        self.disk_value.pack(anchor="w", padx=24, pady=(2, 0))
        self.disk_bar = ctk.CTkProgressBar(disk, height=6, corner_radius=3, fg_color=C["surface2"], progress_color=C["accent"])
        self.disk_bar.pack(fill="x", padx=24, pady=(10, 8))
        self.disk_note = ctk.CTkLabel(disk, text="", font=font(12), text_color=C["muted"], anchor="w")
        self.disk_note.pack(anchor="w", padx=24, pady=(0, 18))

        pollen = card(body)
        pollen.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        top = ctk.CTkFrame(pollen, fg_color="transparent")
        top.pack(fill="x", padx=24, pady=(18, 0))
        ctk.CTkLabel(top, text="SALDO DE GENERACIÓN IA (POLLEN)", font=font(10, True), text_color=C["submuted"]).pack(side="left")
        button(top, "Consultar", self._refresh_pollen, "secondary", ICON["refresh"], height=28, width=100, font=font(11, True)).pack(side="right")
        self.pollen_value = ctk.CTkLabel(pollen, text="—", font=font(32, True), text_color=C["ink"], anchor="w")
        self.pollen_value.pack(anchor="w", padx=24, pady=(2, 0))
        self.pollen_note = ctk.CTkLabel(pollen, text="Pulsa «Consultar» para verificar el saldo en tiempo real.", font=font(12), text_color=C["muted"], anchor="w")
        self.pollen_note.pack(anchor="w", padx=24, pady=(6, 18))

        self.diag_card = card(body)
        self.diag_card.grid(row=1, column=0, columnspan=2, sticky="ew", pady=16)

        queue_card = card(body)
        queue_card.grid(row=2, column=0, columnspan=2, sticky="nsew")
        qtop = ctk.CTkFrame(queue_card, fg_color="transparent")
        qtop.pack(fill="x", padx=24, pady=(18, 4))
        ctk.CTkLabel(qtop, text="COLA DE PUBLICACIÓN AUTOMÁTICA", font=font(11, True), text_color=C["accent_text"]).pack(side="left")
        self.queue_btn = button(qtop, "Procesar cola ahora", self._process_queue, "primary", ICON["send"], height=36)
        self.queue_btn.pack(side="right")
        ctk.CTkLabel(queue_card, text="Videos en espera de cuota de revisión. Al procesar la cola se evalúan y publican automáticamente los aprobados.",
                     font=font(12), text_color=C["muted"], anchor="w", justify="left", wraplength=900).pack(anchor="w", padx=24)
        self.queue_rows = ctk.CTkFrame(queue_card, fg_color="transparent")
        self.queue_rows.pack(fill="both", expand=True, padx=20, pady=(10, 18))
        return page

    def _refresh_status(self):
        free = free_disk_gb()
        low = free < LOW_DISK_GB
        self.disk_value.configure(text=f"{free:.1f} GB".replace(".", ","), text_color=C["error"] if low else C["ink"])
        used = disk_usage_ratio()
        self.disk_bar.configure(progress_color=C["error"] if low else (C["warn"] if used > 0.9 else C["accent"]))
        self.disk_bar.set(min(1.0, used))
        note = "Poco espacio: libera disco antes de crear más videos." if low else "Suficiente para crear videos."
        self.disk_note.configure(text=f"Disco usado al {used:.0%}".replace("%", " %") + f" · {note}",
                                 text_color=C["error"] if low else C["muted"])

        for child in self.diag_card.winfo_children():
            child.destroy()
        ctk.CTkLabel(self.diag_card, text="COMPROBACIONES DEL SISTEMA Y DEPENDENCIAS", font=font(11, True),
                     text_color=C["accent_text"], anchor="w").pack(anchor="w", padx=24, pady=(18, 10))
        grid = ctk.CTkFrame(self.diag_card, fg_color="transparent")
        grid.pack(fill="x", padx=20, pady=(0, 20))
        grid.grid_columnconfigure((0, 1), weight=1, uniform="d")
        for n, (name, ok, required, hint) in enumerate(run_diagnostics()):
            if ok:
                glyph, color, bg, border = ICON["check"], C["ok"], C["ok_bg"], C["ok_border"]
            elif required:
                glyph, color, bg, border = ICON["close"], C["error"], C["error_bg"], C["error_border"]
            else:
                glyph, color, bg, border = ICON["warn"], C["warn"], C["warn_bg"], C["warn_border"]
            item = ctk.CTkFrame(grid, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=8)
            item.grid(row=n // 2, column=n % 2, sticky="ew", padx=6, pady=4)
            ctk.CTkLabel(item, text=glyph, font=(ICONS_FONT, 11), text_color=color, fg_color=bg, width=28, height=28,
                         corner_radius=14).pack(side="left", padx=(12, 10), pady=10)
            texts = ctk.CTkFrame(item, fg_color="transparent")
            texts.pack(side="left", fill="x", expand=True, pady=6)
            ctk.CTkLabel(texts, text=name, font=font(13), text_color=C["ink"], anchor="w").pack(anchor="w")
            if not ok:
                ctk.CTkLabel(texts, text=hint, font=font(12), text_color=color, anchor="w", justify="left", wraplength=380).pack(anchor="w")

        for child in self.queue_rows.winfo_children():
            child.destroy()
        entries = load_queue()
        if not entries:
            ctk.CTkLabel(self.queue_rows, text=icon_text(ICON["check"], "La cola está vacía."), font=font(13),
                         text_color=C["muted"], anchor="w").pack(anchor="w", padx=6, pady=6)
        for e in entries:
            row = ctk.CTkFrame(self.queue_rows, fg_color=C["surface2"], border_color=C["hairline"], border_width=1, corner_radius=8)
            row.pack(fill="x", pady=3)
            ctk.CTkLabel(row, text=e.get("topic", e["file"].stem), font=font(13, True), text_color=C["ink"], anchor="w").pack(side="left", padx=14, pady=10)
            ctk.CTkLabel(row, text=f"En cola desde {(e.get('queued_at') or '').replace('T', ' ')[:16]} · intentos: {e.get('attempts', 0)}",
                         font=font(12), text_color=C["muted"]).pack(side="right", padx=14)

    def _refresh_pollen(self):
        self.pollen_note.configure(text="Consultando…", text_color=C["accent_text"])

        def work():
            try:
                balance, note = fetch_pollen_balance()
                value = "—" if balance < 0 else f"{balance:.3f} Pollen".replace(".", ",")
                color = C["muted"]
            except Exception as e:
                value, note, color = "—", f"No disponible ({e.__class__.__name__})", C["error"]
            self.after(0, lambda: (self.pollen_value.configure(text=value), self.pollen_note.configure(text=note, text_color=color)))

        threading.Thread(target=work, daemon=True).start()

    def _process_queue(self):
        if not load_queue():
            messagebox.showinfo("Cola vacía", "No hay videos en la cola.")
            return
        if self.runner.busy:
            messagebox.showinfo("Espera un momento", "Ya hay una tarea en curso.")
            return
        if not messagebox.askyesno("Procesar cola", "Los videos de la cola que superen el control de calidad se publicarán AHORA en las 3 cuentas. ¿Continuar?",
                                   icon="warning"):
            return
        self._begin_task("queue", ["--process-queue", "--no-approval"])

    # ---------------- Tareas en segundo plano ----------------
    def _begin_task(self, kind: str, args: list[str], script: str = "main.py"):
        self.current_task = kind
        self.last_error = ""
        self.task_job = Path(args[args.index("--publish-job") + 1]) if "--publish-job" in args else (
            Path(args[args.index("--expand-job") + 1]) if "--expand-job" in args else None
        )
        self.runner.start(args, script=script)
        self.create_btn.configure(state="disabled")
        self.queue_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        labels = {
            "create": "Creando video…",
            "publish": "Publicando en redes…",
            "queue": "Procesando la cola…",
            "repair": "Reparando escenas…",
            "replace_scene": "Reemplazando escena…",
            "search_scene": "Buscando escena…",
            "reassemble": "Re-montando video…",
            "web_chronicle": "Redactando y subiendo crónica web extendida…",
        }
        self.task_label.configure(text=icon_text(ICON["dot"], labels.get(kind, "Trabajando…")), text_color=C["accent_text"])
        self.task_bar.configure(mode="indeterminate")
        self.task_bar.start()

    def _end_task(self, code: int):
        kind, self.current_task = self.current_task, None
        self.create_btn.configure(state="normal")
        self.queue_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self.task_bar.stop()
        self.task_bar.configure(mode="determinate")
        self.task_bar.set(0)
        self.task_label.configure(text=icon_text(ICON["dot"], "Sin tareas en curso"), text_color=C["muted"])
        if kind == "create":
            if code == 0:
                for i in range(len(STEPS)):
                    self._set_step(i, "done")
                self.progress.set(1)
                self.create_status.configure(text="Video listo", text_color=C["ok"])
                self.create_msg.configure(text="El video está listo. Revísalo en «Revisar y publicar».", text_color=C["ok"])
                self.show_page("review")
            else:
                running = [i for i, item in enumerate(self.step_widgets) if item[0].cget("fg_color") == C["accent_bg"]]
                if running:
                    self._set_step(running[0], "error")
                self.create_status.configure(text="Detenido", text_color=C["error"])
                reason = f" Motivo: {self.last_error}" if self.last_error else " Abre el registro técnico para ver el motivo."
                self.create_msg.configure(text="La creación se detuvo." + reason, text_color=C["error"])
        elif kind == "publish":
            ok = code == 0
            publication = _read_json(self.task_job / "publication.json") if self.task_job else {}
            failed = [(PLATFORM_NAMES.get(p, p), i.get("message")) for p, i in publication.get("platforms", {}).items()
                      if i.get("status") != "success"]
            detail = (f"{failed[0][0]}: {friendly_error(failed[0][1])}" if failed
                      else (self.last_error or "Mira el detalle en «Historial»."))
            text = ("Publicado. Los enlaces aparecen en «Historial» en unos minutos." if ok
                    else "No se publicó. " + detail)
            if publication.get("copy_source") == "plantilla":
                text += " Ojo: la IA no respondió y los textos salieron de la plantilla automática."
            self.show_page(self.current_page)
            if self.current_page == "review" and hasattr(self, "review_msg") and self.review_msg.winfo_exists():
                self.review_msg.configure(text=text, text_color=C["ok"] if ok else C["error"])
            if hasattr(self, "history_msg") and self.history_msg.winfo_exists():
                self.history_msg.configure(text=text, text_color=C["ok"] if ok else C["error"])
        elif kind == "repair":
            text = {0: "Reparado: ahora supera el control de calidad. Revísalo y publícalo.",
                    2: "Reparado en parte: sigue sin superar el control. Mira la hoja de contacto antes de decidir."}.get(
                code, f"La reparación se detuvo. {self.last_error or 'Abre el registro técnico en «Crear video» para ver el motivo.'}")
            self.show_page("review")
            if hasattr(self, "review_msg") and self.review_msg.winfo_exists():
                self.review_msg.configure(text=text, text_color=C["ok"] if code == 0 else C["warn"] if code == 2 else C["error"])
        elif kind in ("replace_scene", "search_scene"):
            ok = code == 0
            text = ("Escena actualizada. Pulsa «Re-montar video» para reflejarla en el MP4."
                    if ok else f"No se pudo actualizar la escena. {self.last_error or 'Prueba otra consulta o foto local.'}")
            self.show_page("review")
            if hasattr(self, "review_msg") and self.review_msg.winfo_exists():
                self.review_msg.configure(text=text, text_color=C["ok"] if ok else C["warn"])
        elif kind == "reassemble":
            text = {0: "Video re-montado y aprobado. Listo para publicar.",
                    2: "Video re-montado (aún requiere revisión en alguna escena)."}.get(
                code, f"El re-montaje falló. {self.last_error or 'Revisa el registro técnico.'}")
            self.show_page("review")
            if hasattr(self, "review_msg") and self.review_msg.winfo_exists():
                self.review_msg.configure(text=text, text_color=C["ok"] if code == 0 else C["warn"] if code == 2 else C["error"])
        elif kind == "web_chronicle":
            ok = code == 0
            text = "¡Crónica histórica extendida publicada con éxito en la web!" if ok else "Hubo un error al generar la crónica web extendida."
            self.show_page(self.current_page)
            if self.current_page == "review" and hasattr(self, "review_msg") and self.review_msg.winfo_exists():
                self.review_msg.configure(text=text, text_color=C["ok"] if ok else C["error"])
            if hasattr(self, "history_msg") and self.history_msg.winfo_exists():
                self.history_msg.configure(text=text, text_color=C["ok"] if ok else C["error"])
        elif kind == "queue":
            self.show_page("status")
        self._refresh_badges()

    def _poll_runner(self):
        try:
            while True:
                kind, value = self.runner.lines.get_nowait()
                if kind == "exit":
                    self._end_task(value)
                    continue
                if self.current_task == "create":
                    step = re.search(r"\[PASO (\d)/6\]", value)
                    if step:
                        n = int(step.group(1)) - 1
                        for i in range(n):
                            self._set_step(i, "done")
                        self._set_step(n, "running")
                        self.progress.set(n / len(STEPS))
                        self.create_msg.configure(text=f"Paso {n + 1} de 6: {STEPS[n]}…", text_color=C["muted"])
                if self.current_task in ("create", "repair", "reassemble"):
                    self._log(friendly(value))
                if re.search(r"\| (ERROR|CRITICAL) ", value):  # el último error se muestra si la tarea falla (FR-19.6)
                    self.last_error = friendly(value).split("  ", 1)[-1][:220]
        except queue.Empty:
            pass
        self.after(200, self._poll_runner)

    def cancel_task(self):
        if self.runner.busy and messagebox.askyesno("Cancelar", "¿Detener la tarea en curso?"):
            self.runner.cancel()

    def _on_close(self):
        if self.runner.busy and not messagebox.askyesno("Hay una tarea en curso", "Si cierras la ventana se detendrá la tarea en curso. ¿Cerrar igualmente?"):
            return
        self.runner.cancel()
        self.destroy()


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    local_ffmpeg = ROOT / "tools" / "ffmpeg" / "bin"
    if (local_ffmpeg / "ffmpeg.exe").exists():  # FFmpeg instalado por instalar.bat dentro de la carpeta
        os.environ["PATH"] = f"{local_ffmpeg}{os.pathsep}{os.environ['PATH']}"
    App().mainloop()

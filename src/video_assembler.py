"""
Módulo de Montaje y Composición Audiovisual con FFmpeg (Fase 27).
Aplica:
1. Gradación cromática S-curve y split-tone de 3 looks (painterly_warm, archival_bw, cinematic).
2. Paneo panorámico Full-Bleed desde sidecar *_raw.jpg alternado con láminas editoriales de museo.
3. Transiciones curadas (zoomin, fadeblack, smoothleft/right, hblur, fade) y subdivisión >7.5s.
4. Viñeta cinematográfica + scrim superior/inferior para lectura AAA de subtítulos y tarjetas.
5. Rótulos tipográficos sobre imagen, compartidos con Motion HTML.
6. Subtítulos karaoke cinéticos .ass y diseño sonoro multicapa con ducking.
"""
import math
import re
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageEnhance, ImageOps

from src.audio_processor import _format_timestamp_ass
from src.config import ROOT_DIR, normalize_render_engine, settings
from src.editorial import AI_LABEL, HOOK_DURATION, QUESTION_DURATION, illustrate, mount_print, render_editorial_overlays
from src.image_generator import raw_source_path
from src.logger import logger
from src.media_validation import MASTER_AAC_ARGS, MASTER_VIDEO_ARGS, AudioLevelError, correct_audio, inspect_master
from src.quality_gate import SOURCE_KINDS, load_manifest
from src.scene_motion import Motion, Plate, plan_motion
from src.script_generator import Scene, timeline_nodes_for
from src.storyboard import palette_for

TRANSITION_DURATION = 0.30  # Duración estándar de transición editorial
RENDER_CLIP_PAD = 0.55      # Margen extra por clip para que xfade nunca agote frames

# Apertura (FR-17): la mayoría de espectadores decide en el segundo 2
OPENING_DURATION = 1.2
BREATH = 0.35  # lo que el motor propio deja tras la última palabra, antes de que el video vuelva a empezar (estudio/src/job.rs)
QUICK_CUT = 0.16
SUBSPLIT_THRESHOLD_S = 7.5

# Tres perfiles cromáticos según la época del VisualContract
PAINTERLY_CUTOFF = 1850
ARCHIVAL_ERA_CUTOFF = 1960

_ENCODER_LOCK = threading.Lock()
_DETECTED_ENCODER: Optional[str] = None
_QSV_RUNTIME_DISABLED = False


def choose_look(visual_contract: Optional[object]) -> str:
    """Elige el perfil cromático: painterly_warm (<1850), archival_bw (1850-1959) o cinematic (>=1960)."""
    era = getattr(visual_contract, "era_setting", "") or ""
    years = [int(y) for y in re.findall(r"\b(1[0-9]{3}|20[0-9]{2})s?\b", era)]
    if not years:
        return "cinematic"
    earliest = min(years)
    if earliest < PAINTERLY_CUTOFF:
        return "painterly_warm"
    if earliest < ARCHIVAL_ERA_CUTOFF:
        return "archival_bw"
    return "cinematic"


def _detect_video_encoder() -> str:
    """Detecta una sola vez por sesión si h264_qsv funciona en el equipo; si no, usa libx264."""
    global _DETECTED_ENCODER
    with _ENCODER_LOCK:
        if _QSV_RUNTIME_DISABLED or not getattr(settings, "ENABLE_HARDWARE_ACCEL", True):
            return "libx264"
        if _DETECTED_ENCODER is not None:
            return _DETECTED_ENCODER
        try:
            probe = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=black:s=160x160:d=0.1",
                    "-pix_fmt", "nv12", "-c:v", "h264_qsv", "-f", "null", "-",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
            _DETECTED_ENCODER = "h264_qsv" if probe.returncode == 0 else "libx264"
            if probe.returncode:
                logger.warning("Prueba h264_qsv fallida: {}", probe.stderr.decode(errors="replace")[-350:])
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.warning("No se pudo probar h264_qsv: {}", exc)
            _DETECTED_ENCODER = "libx264"
        logger.info("Codificador de video seleccionado: {}", _DETECTED_ENCODER)
        return _DETECTED_ENCODER


def _disable_qsv_runtime() -> None:
    global _QSV_RUNTIME_DISABLED, _DETECTED_ENCODER
    with _ENCODER_LOCK:
        _QSV_RUNTIME_DISABLED = True
        _DETECTED_ENCODER = "libx264"


def _split_tone_lut(contrast_c: float, shadow_shift: float, hi_shift: float) -> list[int]:
    """Construye una LUT monótona de 256 entradas con curva S cinematográfica y split-tone sombras/luces."""
    c = max(0.0, min(0.11, contrast_c))
    lut: list[int] = []
    for i in range(256):
        x = i / 255.0
        s = x - c * math.sin(2.0 * math.pi * x)
        val = s * 255.0 + shadow_shift * ((1.0 - x) ** 1.6) + hi_shift * (x ** 1.6)
        lut.append(max(0, min(255, int(round(val)))))
    return lut


def _apply_look_pillow(src_path: Path, dst_path: Path, look: Optional[str]) -> Path:
    """
    Aplica gradación cinematográfica por época (S-curve + split-tone + grano estático sutil) en Pillow
    para armonizar fotos modernas diurnas con pinturas e imágenes históricas sin inflar el peso del MP4.
    """
    if not look:
        return src_path
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src_path) as im:
        rgb = im.convert("RGB")
        if look in ("archival_bw", "archival"):
            gray = ImageOps.grayscale(rgb)
            graded = ImageOps.colorize(gray, black=(16, 13, 10), white=(242, 232, 212))
            s_lut = _split_tone_lut(0.065, 0.0, 0.0)
            r, g, b = graded.split()
            graded = Image.merge("RGB", (r.point(s_lut), g.point(s_lut), b.point(s_lut)))
            graded = ImageEnhance.Contrast(graded).enhance(1.06)
        elif look == "painterly_warm":
            graded = ImageEnhance.Color(rgb).enhance(0.78)
            r, g, b = graded.split()
            r = r.point(_split_tone_lut(0.072, 12.0, 8.0))
            g = g.point(_split_tone_lut(0.072, 8.0, 0.0))
            b = b.point(_split_tone_lut(0.072, 4.0, -22.0))
            graded = Image.merge("RGB", (r, g, b))
        else:  # cinematic
            graded = ImageEnhance.Color(rgb).enhance(0.84)
            r, g, b = graded.split()
            r = r.point(_split_tone_lut(0.068, -6.0, 7.0))
            g = g.point(_split_tone_lut(0.068, 1.0, 2.0))
            b = b.point(_split_tone_lut(0.068, 9.0, -6.0))
            graded = Image.merge("RGB", (r, g, b))

        # Grano fílmico estático sutil (no dispara el bitrate entre frames consecutivos)
        try:
            noise_amt = 0.038 if look in ("archival_bw", "archival") else 0.030
            noise_l = Image.effect_noise(graded.size, 6.5).convert("RGB")
            graded = Image.blend(graded, noise_l, noise_amt)
        except Exception:
            pass

        graded.save(dst_path, format="PNG")
    return dst_path


def _ensure_vignette_overlay(temp_dir: Path, width: int, height: int) -> Path:
    """
    Genera la máscara RGBA combinada de viñeta radial, scrim editorial superior/inferior
    para dar contraste a los subtítulos sin tapar el centro.
    """
    vig_path = temp_dir / f"vignette_scrim_v2_{width}x{height}.png"
    if vig_path.exists() and vig_path.stat().st_size > 1000:
        return vig_path

    is_vertical = height > width
    small_w, small_h = (108, 192) if is_vertical else (192, 108)
    mask = Image.new("RGBA", (small_w, small_h), (0, 0, 0, 0))
    px = mask.load()
    cx, cy = (small_w - 1) / 2.0, (small_h - 1) / 2.0
    max_r = (cx ** 2 + cy ** 2) ** 0.5
    bot_start = 0.59 if is_vertical else 0.68

    for y in range(small_h):
        yn = y / max(small_h - 1, 1)
        top_a = int(160 * ((1.0 - yn / 0.25) ** 2.2)) if yn < 0.25 else 0
        bot_a = int(197 * min(1, max(0, (yn - bot_start) / (.15 if is_vertical else .19))))
        for x in range(small_w):
            dist = (((x - cx) ** 2 + (y - cy) ** 2) ** 0.5) / max(max_r, 1.0)
            rad_a = int(82 * (min(1.0, (dist - 0.52) / 0.48) ** 1.7)) if dist > 0.52 else 0
            alpha = min(230, max(rad_a, top_a, bot_a))
            if alpha > 0:
                px[x, y] = (8, 9, 13, alpha)

    full = mask.resize((width, height), Image.Resampling.BICUBIC)
    full.save(vig_path, format="PNG")
    return vig_path


def apply_scene_merges(scenes: List[Scene], image_paths: List[Path], merges: dict[int, int]) -> tuple[List[Scene], List[Path]]:
    """
    Cubre cada escena sin imagen válida con otra aprobada (FR-14.6). Si es la que ya está en pantalla, solo se
    alarga; si no, la escena reutiliza esa imagen. La narración no cambia.
    """
    kept_scenes: List[Scene] = []
    kept_paths: List[Path] = []
    shown = 0
    if len(scenes) != len(image_paths):
        raise ValueError("El número de imágenes no coincide con el de escenas")
    entries = load_manifest(image_paths[0].parent).get("scenes", {}) if image_paths else {}
    for idx, scene in enumerate(scenes, start=1):
        source = merges.get(idx, idx)
        if source == shown:
            prev = kept_scenes[-1]
            kept_scenes[-1] = prev.model_copy(update={
                "duration": (prev.duration or 6.0) + (scene.duration or 6.0),
                "end_time": scene.end_time,
            })
            continue
        if SOURCE_KINDS.get(entries.get(str(source), {}).get("source")) == "ai":
            scene = scene.model_copy(update={"location_date_tag": AI_LABEL})
        kept_scenes.append(scene)
        kept_paths.append(image_paths[source - 1])
        shown = source
    return kept_scenes, kept_paths


def _get_dynamic_ken_burns_filter(
    scene_index: int,
    num_frames: int,
    fps: int,
    resolution: str,
    look: Optional[str] = None,
    punch: bool = False,
    is_card: bool = False,
) -> str:
    """
    Genera la cadena de filtros zoompan con movimiento ease-in-out suave (curva coseno)
    en formato 16:9 o 9:16.
    """
    motion_type = scene_index % 5
    safe_frames = max(num_frames, 1)
    is_vertical = "1080x1920" in resolution or resolution == "1080x1920"
    ease = f"(0.5*(1-cos(PI*on/{safe_frames})))"

    if is_card:
        buf_w, buf_h = (1296, 2304) if is_vertical else (2304, 1296)
        zoom_expr = f"1.00+0.045*{ease}" if scene_index % 2 == 0 else f"1.045-0.045*{ease}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
    elif punch:
        buf_w, buf_h = (1296, 2304) if is_vertical else (2304, 1296)
        zoom_expr = f"1.10+0.12*{ease}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "max(0,min(ih-ih/zoom,ih*0.36-(ih/zoom/2)))"
    elif is_vertical:
        buf_w, buf_h = 1296, 2304
        if motion_type == 0:
            zoom_expr = f"1.0+0.22*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion_type == 1:
            zoom_expr = f"1.22-0.22*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion_type == 2:
            zoom_expr = f"1.14+0.04*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = f"{ease}*(ih-ih/zoom)"
        elif motion_type == 3:
            zoom_expr = f"1.14+0.04*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = f"(1.0-{ease})*(ih-ih/zoom)"
        else:
            zoom_expr = f"1.06+0.16*{ease}"
            x_expr = f"{ease}*(iw/2-(iw/zoom/2))"
            y_expr = f"{ease}*(ih/2-(ih/zoom/2))"
    else:
        buf_w, buf_h = 2304, 1296
        if motion_type == 0:
            zoom_expr = f"1.0+0.24*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion_type == 1:
            zoom_expr = f"1.24-0.24*{ease}"
            x_expr = "iw/2-(iw/zoom/2)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion_type == 2:
            zoom_expr = f"1.16+0.06*{ease}"
            x_expr = f"{ease}*(iw-iw/zoom)"
            y_expr = "ih/2-(ih/zoom/2)"
        elif motion_type == 3:
            zoom_expr = f"1.16+0.06*{ease}"
            x_expr = f"(1.0-{ease})*(iw-iw/zoom)"
            y_expr = "ih/2-(ih/zoom/2)"
        else:
            zoom_expr = f"1.06+0.18*{ease}"
            x_expr = f"{ease}*(iw/2-(iw/zoom/2))"
            y_expr = f"{ease}*(ih/2-(ih/zoom/2))"

    return (
        f"scale={buf_w}:{buf_h}:force_original_aspect_ratio=increase,"
        f"crop={buf_w}:{buf_h},"
        f"zoompan=z='{zoom_expr}':x='{x_expr}':y='{y_expr}':d={num_frames}:s={resolution}:fps={fps},"
        "format=yuv420p"
    )


def _encoder_args(encoder: str, threads: int = 4) -> list[str]:
    """Clips intermedios, casi sin pérdidas: el máster se codifica una sola vez al final."""
    if encoder == "h264_qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-global_quality", "17", "-pix_fmt", "nv12"]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-threads", str(threads), "-pix_fmt", "yuv420p"]


def _run_clip_ffmpeg(cmd_builder, output_clip_path: Path, duration: float) -> Path:
    """Ejecuta el renderizado de un clip con fallback automático de h264_qsv a libx264."""
    encoder = _detect_video_encoder()
    clip_timeout = max(45, int(duration * 12))
    for enc in ([encoder, "libx264"] if encoder == "h264_qsv" else ["libx264"]):
        cmd = cmd_builder(enc)
        try:
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=clip_timeout)
        except subprocess.TimeoutExpired:
            if enc == "h264_qsv":
                logger.warning("h264_qsv excedió {}s en clip {}; desactivando QSV y reintentando con libx264.", clip_timeout, output_clip_path.name)
                _disable_qsv_runtime()
                continue
            raise RuntimeError(f"Timeout renderizando clip de escena: {output_clip_path.name}")
        if result.returncode == 0:
            return output_clip_path
        if enc == "h264_qsv":
            logger.warning("h264_qsv falló en clip {}; cambiando a libx264: {}", output_clip_path.name, result.stderr[-200:])
            _disable_qsv_runtime()
            continue
        logger.error("FFmpeg error al renderizar clip {}:\n{}", output_clip_path.name, result.stderr[-500:])
        raise RuntimeError(f"Error renderizando clip de escena: {output_clip_path.name}")
    return output_clip_path


def _render_directed_clip(plate: Plate, dest: Path, duration: float, fps: int, lead: float):
    """Un reloj continuo por escena; compensar el inicio anticipado del fundido."""
    frames = max(1, round(duration * fps))
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe", "-vcodec", "mjpeg",
           "-framerate", str(fps), "-i", "-", "-vf", "scale=in_range=full:out_range=tv,format=yuv420p",
           *_encoder_args("libx264", threads=2), str(dest)]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors
    ) as proc:
        try:
            for n in range(frames):
                proc.stdin.write(plate.jpeg(n/fps - lead))
            proc.stdin.close()
            proc.wait(timeout=45)
        except BrokenPipeError:
            proc.wait(timeout=10)
        except BaseException:
            proc.kill()
            raise
        if proc.returncode:
            errors.seek(0)
            raise RuntimeError(f"No se pudo animar {dest.name}: {errors.read().decode(errors='replace')[-500:]}")


def render_scene_clip(
    image_path: Path,
    duration: float,
    output_clip_path: Path,
    scene_index: int,
    fps: int = 30,
    resolution: str = "1920x1080",
    threads: int = 2,
    look: Optional[str] = None,
    punch: bool = False,
    is_card: bool = False,
) -> Path:
    """Renderiza un clip individual con Ken Burns ease-in-out usando h264_qsv o libx264."""
    output_clip_path.parent.mkdir(parents=True, exist_ok=True)
    num_frames = max(round(duration * fps), fps)
    filter_graph = _get_dynamic_ken_burns_filter(
        scene_index, num_frames, fps, resolution, look=look, punch=punch, is_card=is_card
    )

    def _build(enc: str) -> list[str]:
        vf = f"{filter_graph},format=nv12" if enc == "h264_qsv" else filter_graph
        return [
            "ffmpeg", "-y", "-i", str(image_path),
            "-vf", vf,
            "-frames:v", str(num_frames),
            *_encoder_args(enc, threads=threads),
            "-r", str(fps),
            str(output_clip_path),
        ]

    return _run_clip_ffmpeg(_build, output_clip_path, duration)


def render_panoramic_clip(
    raw_image_path: Path,
    duration: float,
    output_clip_path: Path,
    scene_index: int,
    fps: int = 30,
    resolution: str = "1080x1920",
    threads: int = 2,
) -> Path:
    """
    Renderiza un paneo horizontal Full-Bleed cinematográfico (sin bandas borrosas)
    a partir de una imagen apaisada *_raw.jpg usando crop dinámico ease-in-out.
    """
    with Image.open(raw_image_path) as im:
        raw_w, raw_h = im.size
    if raw_w <= raw_h:
        return render_scene_clip(raw_image_path, duration, output_clip_path, scene_index, fps, resolution, threads)

    output_clip_path.parent.mkdir(parents=True, exist_ok=True)
    out_w, out_h = (1080, 1920) if "1080x1920" in resolution else (1920, 1080)
    num_frames = max(round(duration * fps), fps)
    safe_frames = max(num_frames - 1, 1)

    pan_h = out_h + 60 + ((out_h + 60) % 2)
    pan_w = int(round(pan_h * (raw_w / max(raw_h, 1))))
    pan_w = max(out_w + 160, pan_w + (pan_w % 2))
    max_travel = max(0, min(pan_w - out_w, max(220, int(duration * 145))))
    x0 = (pan_w - out_w - max_travel) / 2.0
    y_crop = max(0, int((pan_h - out_h) * 0.36))
    ease_n = f"(0.5*(1-cos(PI*n/{safe_frames})))"
    x_expr = (
        f"{x0:.2f}+{max_travel:.2f}*{ease_n}"
        if scene_index % 2 == 0
        else f"{x0 + max_travel:.2f}-{max_travel:.2f}*{ease_n}"
    )

    def _build(enc: str) -> list[str]:
        pix_fmt = "nv12" if enc == "h264_qsv" else "yuv420p"
        vf = (
            f"scale={pan_w}:{pan_h}:flags=lanczos,"
            f"crop=w={out_w}:h={out_h}:x='{x_expr}':y={y_crop},"
            f"setsar=1,format={pix_fmt}"
        )
        return [
            "ffmpeg", "-y", "-loop", "1", "-framerate", str(fps), "-t", f"{duration + 0.5:.3f}",
            "-i", str(raw_image_path),
            "-vf", vf,
            "-frames:v", str(num_frames),
            *_encoder_args(enc, threads=threads),
            "-r", str(fps),
            str(output_clip_path),
        ]

    return _run_clip_ffmpeg(_build, output_clip_path, duration)


def _ass_time(seconds: float) -> str:
    return _format_timestamp_ass(seconds)


def _ass_text(text: str) -> str:
    return " ".join((text or "").replace("{", "(").replace("}", ")").replace("\\", "").split())


def write_overlay_ass(
    path: Path,
    hook_text: Optional[str],
    closing_question: Optional[str],
    total_duration: float,
    is_vertical: bool,
    scene_tags: Optional[List[Tuple[float, float, str]]] = None,
) -> Optional[Path]:
    """
    Crea overlay_texts.ass (compatibilidad heredada) con gancho inicial, etiquetas lugar/año y pregunta final.
    """
    valid_tags = [
        (s, e, _ass_text(lbl))
        for s, e, lbl in (scene_tags or [])
        if lbl and _ass_text(lbl) and s >= HOOK_DURATION + 0.1 and e <= max(total_duration - QUESTION_DURATION - 0.1, HOOK_DURATION + 0.5)
    ][:3]
    if not (hook_text or closing_question or valid_tags):
        return None

    play_x, play_y = (1080, 1920) if is_vertical else (1920, 1080)
    size, margin_v, margin_h = (72, 265, 120) if is_vertical else (60, 85, 180)
    tag_size, tag_margin_v = (38, 175) if is_vertical else (34, 48)
    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {play_x}\nPlayResY: {play_y}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
        "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Hook,Bahnschrift,{size},&H00FFFFFF,&H00FFFFFF,&H33000000,&H33000000,-1,0,0,0,100,100,0,0,3,14,0,8,{margin_h},{margin_h},{margin_v},1\n"
        f"Style: Question,Bahnschrift,{size},&H0066D1FF,&H0066D1FF,&H33000000,&H33000000,-1,0,0,0,100,100,0,0,3,14,0,8,{margin_h},{margin_h},{margin_v},1\n"
        f"Style: LocationTag,Bahnschrift,{tag_size},&H0066D1FF,&H0066D1FF,&H55000000,&H55000000,-1,0,0,0,100,100,1.5,0,3,11,0,8,{margin_h},{margin_h},{tag_margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    if hook_text:
        events.append(f"Dialogue: 0,{_ass_time(0)},{_ass_time(HOOK_DURATION)},Hook,,0,0,0,,{{\\fad(0,200)}}{_ass_text(hook_text)}")
    for t_start, t_end, lbl in valid_tags:
        dur_tag = min(3.4, max(1.8, t_end - t_start))
        events.append(f"Dialogue: 0,{_ass_time(t_start)},{_ass_time(t_start + dur_tag)},LocationTag,,0,0,0,,{{\\fad(200,250)}}{lbl}")
    if closing_question:
        start = max(total_duration - QUESTION_DURATION, HOOK_DURATION + 1.0)
        events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(total_duration + 2)},Question,,0,0,0,,{{\\fad(200,0)}}{_ass_text(closing_question)}")
    path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return path


def _ffmpeg_filter_path(path: Path) -> str:
    """Ruta para filtros de FFmpeg (subtitles/ass): relativa al proyecto si se puede, para evitar escapar 'C:'."""
    try:
        return path.resolve().relative_to(ROOT_DIR).as_posix()
    except ValueError:
        return path.resolve().as_posix().replace(":", r"\:")


def _choose_transition(idx_trans: int, is_quick_open: bool, is_subsplit: bool,
                       has_location_tag: bool, beat: str = "") -> tuple[str, float]:
    """Selecciona transiciones editoriales variadas y ritmo dinámico sin cortes monótonos."""
    if is_quick_open:
        return ("zoomin", QUICK_CUT)
    if is_subsplit:
        return ("fade", 0.18)
    if beat == "twist":
        return ("fade", 0.04)  # Corte de un cuadro a 30 fps.
    if beat == "rehook":
        return ("zoomin", QUICK_CUT)
    if beat == "payoff":
        return ("fade", 0.40)
    if has_location_tag:
        return ("fadeblack", 0.34)
    cycle = [("fade", 0.28), ("smoothleft", 0.32), ("hblur", 0.26), ("fade", 0.28), ("smoothright", 0.32)]
    return cycle[idx_trans % len(cycle)]


def _document_paths(scenes: List[Scene], paths: List[Path]) -> set[str]:
    if not paths:
        return set()
    entries = load_manifest(paths[0].parent).get("scenes", {})
    protected = set()
    for sc, path in zip(scenes, paths):
        entry = entries.get(str(sc.scene_id), {})
        title = (entry.get("credit") or {}).get("title", "")
        hints = f"{title} {sc.search_keywords or ''} {sc.visual_prompt}".replace("_", " ")
        if re.search(r"\b(map|maps|mapas?|carte|atlas|chart|documento?s?|manuscripts?|manuscritos?|"
                     r"newspaper|periódico|portada|viajes|tierra firme|tierrafirme)\b", hints, re.I):
            protected.add(str(path))
    return protected


def _prepare_shot_plan(
    scenes: List[Scene],
    image_paths: List[Path],
    opening_image: Optional[Path],
    quick_open: bool,
    graded_paths: dict[str, Path],
    raw_graded_paths: Optional[dict[str, Path]] = None,
    is_vertical: bool = True,
    card_keys: Optional[set[str]] = None,
    documents: Optional[set[str]] = None,
    plans: Optional[dict[int, Motion]] = None,
) -> tuple[List[tuple[Path, float, int, bool, bool, bool]], List[tuple[str, float]], List[Tuple[float, float, str]]]:
    """
    Construye el plan de planos:
    - Divide la duración según el beat sin superar 7.5s ni acumular redondeos.
    - Alterna paneo panorámico Full-Bleed (*_raw.jpg) con láminas editoriales de museo (cada 3.º plano ancho)
    - Elige transiciones curadas y calcula marcas de lugar/año
    """
    raw_specs: List[tuple[Path, float, int, bool, bool, bool]] = []  # (orig_img, dur, motion_idx, punch, is_subsplit_next, has_tag_entry)
    scene_tags: List[Tuple[float, float, str]] = []
    cursor = 0.0
    motion_seq = 1
    entry_beats: dict[int, str] = {}
    beat_limits = {"twist": 4.0, "rehook": 4.5, "stakes": 5.5, "curiosity": 6.0}

    def _emit_splits(img_src: Path, total_d: float, has_entry_tag: bool, beat: str) -> None:
        nonlocal motion_seq
        limit = beat_limits.get(beat, SUBSPLIT_THRESHOLD_S)
        count = math.ceil(total_d / limit)
        p_dur = total_d / count
        entry_beats[len(raw_specs)] = beat
        for p_i in range(count):
            is_sub_next = p_i < count - 1
            raw_specs.append((img_src, p_dur, motion_seq, False, is_sub_next, has_entry_tag and p_i == 0))
            motion_seq += 1

    for idx, (scene, img) in enumerate(zip(scenes, image_paths), start=1):
        dur = scene.duration or 6.0
        if not math.isfinite(dur) or dur <= 0:
            raise ValueError(f"Duración inválida en escena {idx}")
        beat = (getattr(scene, "narrative_beat", None) or "").strip().lower()
        tag = getattr(scene, "location_date_tag", None)
        has_tag = bool(tag and idx > 1)
        if tag == AI_LABEL:
            scene_tags.append((cursor, cursor + dur, AI_LABEL))
        elif tag:
            scene_tags.append((cursor, cursor + dur, str(tag)))

        if plans and idx - 1 in plans:
            # El índice negativo identifica la escena, incluso si se reutiliza su imagen.
            entry_beats[len(raw_specs)] = beat
            raw_specs.append((img, dur, -idx, False, False, has_tag))
        elif idx == 1 and quick_open and dur > OPENING_DURATION + 1.5:
            open_src = opening_image if opening_image else img
            raw_specs.append((open_src, OPENING_DURATION, 0, True, False, False))
            _emit_splits(img, dur - OPENING_DURATION, False, beat)
            logger.info(
                "Apertura rápida: {:.1f}s con {} y corte a la escena 1.",
                OPENING_DURATION,
                "la imagen de mayor impacto" if opening_image else "un acercamiento a la escena 1",
            )
        else:
            _emit_splits(img, dur, has_tag, beat)
        cursor += dur

    shots: List[tuple[Path, float, int, bool, bool, bool]] = []
    transitions: List[tuple[str, float]] = []
    raw_map = raw_graded_paths or {}
    if documents is None:
        documents = _document_paths(scenes, image_paths)
    cards_set = (card_keys or set()) | documents
    use_pan = is_vertical and getattr(settings, "ENABLE_PANORAMIC_PAN", True)

    for s_idx, (orig_img, base_dur, m_idx, punch, is_sub_next, _has_entry) in enumerate(raw_specs):
        raw_p = raw_map.get(str(orig_img)) if use_pan else None
        if m_idx >= 0 and raw_p is not None and str(orig_img) not in documents and (punch or s_idx % 3 != 0):
            render_img = raw_p
            is_pan = True
            is_card = False
        else:
            render_img = graded_paths.get(str(orig_img), orig_img)
            is_pan = False
            is_card = str(orig_img) in cards_set
        shots.append((render_img, base_dur, m_idx, punch, is_pan, is_card))

        if s_idx < len(raw_specs) - 1:
            next_has_tag = raw_specs[s_idx + 1][5]
            transitions.append(_choose_transition(s_idx, is_quick_open=punch, is_subsplit=is_sub_next,
                                                  has_location_tag=next_has_tag, beat=entry_beats.get(s_idx + 1, "")))

    return shots, transitions, scene_tags


def assemble_video(
    scenes: List[Scene],
    image_paths: List[Path],
    audio_path: Path,
    subtitles_path: Optional[Path] = None,
    output_video_path: Optional[Path] = None,
    burn_subtitles: bool = True,
    aspect_ratio: str = "16:9",
    temp_dir: Optional[Path] = None,
    look: Optional[str] = None,
    hook_text: Optional[str] = None,
    closing_question: Optional[str] = None,
    opening_image: Optional[Path] = None,
    quick_open: bool = True,
    music_mood: Optional[str] = None,
    category_tag: Optional[str] = None,
    cta_keyword: Optional[str] = None,
    render_engine: Optional[str] = None,
    media_report: Optional[dict] = None,
    merges: Optional[dict[int, int]] = None,
) -> Path:
    """
    Monta en privado y sustituye el máster solo después de validar el MP4 final. `merges` son las escenas sin imagen
    válida: la Ruta A repite otra aprobada y la Ruta B las cuenta con texto.
    """
    if not scenes or len(image_paths) < len(scenes):
        raise ValueError("Se requieren escenas y una imagen por escena")
    started = time.perf_counter()
    final_output = output_video_path or settings.FINAL_VIDEO_PATH
    final_output.parent.mkdir(parents=True, exist_ok=True)
    scratch = temp_dir or settings.TEMP_DIR
    scratch.mkdir(parents=True, exist_ok=True)
    expected = math.fsum(float(sc.duration or 6.0) for sc in scenes)
    engine = normalize_render_engine(render_engine or getattr(settings, "RENDER_ENGINE", "ffmpeg"))
    if engine == "estudio":
        expected += BREATH
    extra = {}
    if engine == "motion_html":
        extra["merges"] = merges
    elif merges is not None and engine != "estudio":  # el motor propio decide cómo contar las escenas sin foto
        scenes, image_paths = apply_scene_merges(scenes, image_paths, merges)
    if any(sc.location_date_tag == AI_LABEL for sc in scenes):
        # No adelantar una recreación a un plano de archivo sin su rótulo.
        opening_image = None
    render = _render_ffmpeg
    if engine == "motion_html":
        from src.motion_assembler import assemble_video_motion
        render = assemble_video_motion
    elif engine == "estudio":
        from src.studio_engine import assemble_video_studio
        render = assemble_video_studio

    # Mismo volumen que el destino para Path.replace; los clips pueden ir en otra unidad.
    with tempfile.TemporaryDirectory(dir=final_output.parent, prefix="master_") as staging:
        candidate = Path(staging) / "render.mp4"
        with tempfile.TemporaryDirectory(dir=scratch, prefix="clips_") as work:
            render(
                scenes=scenes, image_paths=image_paths, audio_path=audio_path,
                subtitles_path=subtitles_path, output_video_path=candidate,
                burn_subtitles=burn_subtitles, aspect_ratio=aspect_ratio, temp_dir=Path(work),
                look=look, hook_text=hook_text, closing_question=closing_question,
                opening_image=opening_image, quick_open=quick_open, music_mood=music_mood,
                category_tag=category_tag, cta_keyword=cta_keyword, **extra,
            )
            rendered = time.perf_counter()
            corrected = False
            try:
                metrics = inspect_master(candidate, aspect_ratio, expected)
            except AudioLevelError as err:
                logger.warning("{}; corrigiendo solo la pista de audio.", err)
                pcm = Path(work) / "mixed_audio.wav"
                fixed = Path(staging) / "corrected.mp4"
                correct_audio(candidate, pcm if pcm.exists() else audio_path, fixed, err)
                metrics = inspect_master(fixed, aspect_ratio, expected)
                candidate = fixed
                corrected = True
        metrics.update(render_engine=engine, audio_corrected=corrected,
                       render_s=round(rendered - started, 3),
                       validation_s=round(time.perf_counter() - rendered, 3))
        candidate.replace(final_output)
    if media_report is not None:
        media_report.update(metrics)
    logger.success("Máster validado: {} | {}", final_output, metrics)
    return final_output


def _render_ffmpeg(
    *, scenes, image_paths, audio_path, subtitles_path, output_video_path, burn_subtitles,
    aspect_ratio, temp_dir, look, hook_text, closing_question, opening_image,
    quick_open, music_mood, category_tag, cta_keyword,
) -> Path:
    """Ruta A: genera un candidato en el directorio aislado de assemble_video."""
    final_output = output_video_path
    working_temp_dir = temp_dir

    fps = settings.OUTPUT_FPS
    is_vertical = aspect_ratio == "9:16"
    width, height = (1080, 1920) if is_vertical else (1920, 1080)
    resolution = f"{width}x{height}"
    clip_workers = getattr(settings, "CONCURRENT_CLIP_WORKERS", 2)

    # 1. Pre-aplicar gradación de look en Pillow (1 vez por imagen única y su sidecar *_raw.jpg)
    graded_paths: dict[str, Path] = {}
    raw_graded_paths: dict[str, Path] = {}
    card_keys: set[str] = set()
    unique_imgs = list(dict.fromkeys([*image_paths, *([opening_image] if opening_image else [])]))
    documents = _document_paths(scenes, image_paths)
    plans = plan_motion(scenes, image_paths, subtitles_path)
    documents.update(str(image_paths[i]) for i, p in plans.items() if p.kind in ("route", "underline"))
    use_pan = is_vertical and getattr(settings, "ENABLE_PANORAMIC_PAN", True)
    manifest = load_manifest(image_paths[0].parent)
    palette = palette_for(music_mood, manifest.get("topic") or hook_text or "")
    printed: set[str] = set()
    for idx_u, img_p in enumerate(unique_imgs, start=1):
        raw_p = raw_source_path(img_p)
        kind = SOURCE_KINDS.get(manifest.get("scenes", {}).get(img_p.stem[6:].lstrip("0"), {}).get("source"))
        source = img_p
        if kind == "ai":
            source = working_temp_dir / f"archive_{idx_u:03d}.png"
            with Image.open(img_p) as im:
                illustrate(im.convert("RGB"), palette).save(source)
        elif raw_p.exists() and raw_p.stat().st_size > 10000:
            with Image.open(raw_p) as raw:
                photo = raw.convert("RGB")
            wide = photo.width > photo.height * 1.22
            if wide or photo.height < photo.width * 1.7 or str(img_p) in documents:
                # Componer a partir del original, dejando sitio al título, sin modificar la caché del trabajo.
                shown = [i for i, p in enumerate(image_paths) if p == img_p]
                titled = any(scenes[i].location_date_tag for i in shown)
                top = (520 if hook_text and 0 in shown else 400 if titled else 190) if is_vertical else 60
                source = working_temp_dir / f"archive_{idx_u:03d}.png"
                mount_print(photo, (width, height), palette[idx_u % 2], top, turn=(1.1, -1.3)[idx_u % 2]).save(source)
                printed.add(str(img_p))
        if look:
            g_dest = working_temp_dir / f"graded_{idx_u:03d}.png"
            graded_paths[str(img_p)] = _apply_look_pillow(source, g_dest, look)
        else:
            graded_paths[str(img_p)] = source

        if str(img_p) in printed:
            card_keys.add(str(img_p))
            if use_pan and wide and photo.height >= 640 and str(img_p) not in documents:
                if look:
                    gr_dest = working_temp_dir / f"graded_raw_{idx_u:03d}.png"
                    raw_graded_paths[str(img_p)] = _apply_look_pillow(raw_p, gr_dest, look)
                else:
                    raw_graded_paths[str(img_p)] = raw_p

    shots, transitions, scene_tags = _prepare_shot_plan(
        scenes, image_paths, opening_image, quick_open, graded_paths,
        raw_graded_paths=raw_graded_paths, is_vertical=is_vertical, card_keys=card_keys, documents=documents,
        plans=plans,
    )
    total_scenes = len(shots)
    total_duration = sum(s[1] for s in shots)
    timeline_nodes = timeline_nodes_for(scenes)
    stat_callouts: List[Tuple[float, float, str, Optional[str]]] = []
    _sc_cursor = 0.0
    for sc in scenes:
        sc_dur = float(sc.duration or 6.0)
        sc_start = float(sc.start_time) if sc.start_time is not None else _sc_cursor
        sc_end = float(sc.end_time) if sc.end_time is not None else (sc_start + sc_dur)
        stat_txt = getattr(sc, "stat_callout", None)
        if stat_txt and str(stat_txt).strip():
            stat_callouts.append((sc_start, sc_end, str(stat_txt).strip(), getattr(sc, "narrative_beat", None)))
        _sc_cursor = sc_end

    flat, at = [], 0.0
    for shown, seconds, *_ in shots:
        if str(shown) in {str(graded_paths[p]) for p in printed}:
            flat.append((at, at + seconds))
        at += seconds
    graphic_overlays = render_editorial_overlays(
        working_temp_dir, width, height, total_duration, is_vertical,
        hook_text=hook_text, closing_question=closing_question, scene_tags=scene_tags,
        timeline_nodes=timeline_nodes, stat_callouts=stat_callouts,
        document_opening=str(image_paths[0]) in printed,
        flat=flat,
    )
    logger.info(
        "Iniciando montaje audiovisual editorial de {} planos (Look: {}, Formato: {}, {} @ {}fps)...",
        total_scenes, look or "raw", aspect_ratio, resolution, fps,
    )

    # 2. Mezcla de diseño sonoro multicapa si corresponde
    final_audio_input = audio_path
    if music_mood and getattr(settings, "ENABLE_BACKGROUND_MUSIC", True):
        try:
            from src.sound_design import mix_narration_with_sound_design
            mixed_dest = working_temp_dir / "mixed_audio.wav"
            quick_at = OPENING_DURATION if (quick_open and shots and shots[0][3]) else None
            chapter_ts = [ov["start"] for ov in graphic_overlays if "timeline" in ov["path"].name][:2]
            trans_ts: list[float] = []
            cur_t = 0.0
            for i_sh in range(len(shots) - 1):
                cur_t += shots[i_sh][1]
                t_kind, _ = transitions[i_sh]
                if not shots[i_sh][3] and t_kind in ("smoothleft", "smoothright", "hblur"):
                    trans_ts.append(round(cur_t, 3))
            close_at = max(3.1, total_duration - QUESTION_DURATION) if closing_question else None
            callout_ts = [ov["start"] for ov in graphic_overlays if "callout" in ov["path"].name][:3]
            final_audio_input = mix_narration_with_sound_design(
                audio_path, mixed_dest, mood=music_mood, quick_open_at=quick_at,
                chapter_times=chapter_ts, transition_times=trans_ts, closing_at=close_at,
                callout_times=callout_ts,
            )
        except Exception as e:
            logger.warning("Omitiendo mezcla musical ({}); usando voz original.", e)
        if final_audio_input == audio_path:
            (working_temp_dir / "mixed_audio.wav").unlink(missing_ok=True)

    # 3. Renderizado de clips individuales (panorámicos Full-Bleed o Ken Burns estándar)
    clip_render_tasks = []
    for idx, (img_path, base_duration, motion_idx, punch, is_pan, is_card) in enumerate(shots, start=1):
        render_duration = base_duration + RENDER_CLIP_PAD
        clip_path = working_temp_dir / f"clip_{idx:03d}.mp4"
        clip_render_tasks.append((idx, motion_idx, punch, is_pan, is_card, img_path, base_duration, render_duration, clip_path))

    encoder = _detect_video_encoder()
    effective_workers = 1 if encoder == "h264_qsv" else clip_workers
    logger.info("Renderizando clips dinámicos con {} worker(s) (encoder: {})...", effective_workers, encoder)
    clip_paths_dict = {}

    def _render_worker(task):
        idx, motion_idx, punch, is_pan, is_card, img_path, base_dur, r_dur, clip_path = task
        kind_lbl = "panorámico" if is_pan else ("lámina" if is_card else ("de apertura" if punch else f"Escena #{motion_idx:02d}"))
        logger.info(
            "[{}/{}] Renderizando clip {} (Duración base: {:.2f}s, Render: {:.2f}s)...",
            idx, total_scenes, kind_lbl, base_dur, r_dur,
        )
        if motion_idx < 0:
            scene_idx = -motion_idx - 1
            plan = plans[scene_idx]
            raw = raw_source_path(image_paths[scene_idx])
            if raw.is_file() and raw.stat().st_size > 10000:
                img_path = _apply_look_pillow(raw, working_temp_dir / f"source_{idx}.png", look)
            lead = transitions[idx-2][1] / 2 if idx > 1 else 0
            _render_directed_clip(Plate(img_path, plan, (width, height)), clip_path, r_dur, fps, lead)
        elif is_pan:
            render_panoramic_clip(img_path, r_dur, clip_path, motion_idx, fps, resolution, threads=2)
        else:
            render_scene_clip(img_path, r_dur, clip_path, motion_idx, fps, resolution, threads=2, look=look, punch=punch, is_card=is_card)
        return idx, clip_path

    with ThreadPoolExecutor(max_workers=effective_workers) as executor:
        futures = [executor.submit(_render_worker, task) for task in clip_render_tasks]
        for future in as_completed(futures):
            idx_done, path_done = future.result()
            clip_paths_dict[idx_done] = path_done

    clip_paths = [clip_paths_dict[i] for i in range(1, total_scenes + 1)]

    # 4. Scrim/Viñeta, subtítulos karaoke y tarjetas gráficas editoriales
    vignette_path = _ensure_vignette_overlay(working_temp_dir, width, height) if look else None
    ass_karaoke_path = (
        subtitles_path.with_suffix(".ass")
        if (burn_subtitles and subtitles_path and getattr(settings, "ENABLE_KARAOKE_SUBTITLES", True) and subtitles_path.with_suffix(".ass").exists())
        else None
    )

    # 5. Grafo FFmpeg final
    cmd = ["ffmpeg", "-y"]
    for clip in clip_paths:
        cmd.extend(["-i", str(clip)])

    audio_input_idx = len(clip_paths)
    cmd.extend(["-i", str(final_audio_input)])

    next_input_idx = audio_input_idx + 1
    vig_input_idx = None
    if vignette_path and vignette_path.exists():
        vig_input_idx = next_input_idx
        cmd.extend(["-i", str(vignette_path)])
        next_input_idx += 1

    overlay_inputs: list[tuple[int, dict]] = []
    for ov in graphic_overlays:
        ov_idx = next_input_idx
        # Decodificar la tarjeta solo durante su intervalo, no desde el primer cuadro.
        loop_dur = max(1.0, ov["end"] - ov["start"] + 0.5)
        cmd.extend(["-loop", "1", "-framerate", str(fps), "-t", f"{loop_dur:.2f}", "-i", str(ov["path"])])
        overlay_inputs.append((ov_idx, ov))
        next_input_idx += 1

    filter_complex_steps = []
    last_v = "0:v"
    cumulative_offset = 0.0

    if total_scenes > 1:
        for i in range(1, total_scenes):
            cumulative_offset += shots[i - 1][1]
            trans_kind, trans_dur = transitions[i - 1]
            offset = max(0.1, round(cumulative_offset - trans_dur * 0.5, 3))
            out_v = f"v{i}"
            filter_complex_steps.append(
                f"[{last_v}][{i}:v]xfade=transition={trans_kind}:duration={trans_dur:.2f}:offset={offset:.3f}[{out_v}]"
            )
            last_v = out_v

    if vig_input_idx is not None:
        filter_complex_steps.append(f"[{last_v}][{vig_input_idx}:v]overlay=0:0:eof_action=repeat[vvig]")
        last_v = "vvig"

    if burn_subtitles and subtitles_path and (ass_karaoke_path or subtitles_path.exists()):
        if ass_karaoke_path:
            filter_complex_steps.append(f"[{last_v}]ass='{_ffmpeg_filter_path(ass_karaoke_path)}'[vsub]")
        else:
            rel_srt = _ffmpeg_filter_path(subtitles_path)
            sub_play_res_x, sub_play_res_y = (1080, 1920) if is_vertical else (1920, 1080)
            sub_margin_v = 415 if is_vertical else 85
            sub_font_size = 70 if is_vertical else 56
            sub_filter = (
                f"subtitles='{rel_srt}':force_style="
                f"'PlayResX={sub_play_res_x},PlayResY={sub_play_res_y},"
                f"FontName=Bahnschrift,FontSize={sub_font_size},Bold=1,PrimaryColour=&H00EEF6FA,"
                f"OutlineColour=&H000A0E12,BackColour=&H88000000,BorderStyle=1,"
                f"Outline=3.6,Shadow=3.2,Alignment=2,MarginV={sub_margin_v}'"
            )
            filter_complex_steps.append(f"[{last_v}]{sub_filter}[vsub]")
        last_v = "vsub"

    for k_ov, (ov_idx, ov) in enumerate(overlay_inputs):
        ov_chain = [f"[{ov_idx}:v]format=rgba", f"setpts=PTS+{ov['start']:.3f}/TB"]
        if ov["fade_in"] > 0:
            ov_chain.append(f"fade=t=in:st={ov['start']:.3f}:d={ov['fade_in']:.3f}:alpha=1")
        if ov["fade_out"] > 0:
            fo_st = max(ov["start"] + ov["fade_in"], ov["end"] - ov["fade_out"])
            ov_chain.append(f"fade=t=out:st={fo_st:.3f}:d={ov['fade_out']:.3f}:alpha=1")
        ov_lbl = f"ov{k_ov}"
        out_lbl = f"vov{k_ov}"
        filter_complex_steps.append(f"{','.join(ov_chain)}[{ov_lbl}]")
        filter_complex_steps.append(
            f"[{last_v}][{ov_lbl}]overlay=x={ov['x']}:y={ov['y']}:enable='between(t,{ov['start']:.3f},{ov['end']:.3f})':eof_action=pass[{out_lbl}]"
        )
        last_v = out_lbl

    filter_complex_steps.append(f"[{last_v}]tpad=stop_mode=clone:stop_duration=2,format=yuv420p[vfinal]")
    cmd.extend(["-filter_complex", "; ".join(filter_complex_steps)])
    cmd.extend(["-map", "[vfinal]", "-map", f"{audio_input_idx}:a"])
    cmd.extend([
        *MASTER_VIDEO_ARGS,
        "-r", str(fps),
        "-movflags", "+faststart",
        *MASTER_AAC_ARGS,
        "-shortest",
        str(final_output),
    ])

    final_timeout = max(240, int(total_duration * 6))
    logger.info("Ejecutando ensamble final con FFmpeg...")
    try:
        result = subprocess.run(cmd, cwd=str(ROOT_DIR), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=final_timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Timeout durante el ensamble final del video con FFmpeg.")
    if result.returncode:
        logger.error("FFmpeg error al ensamblar video final:\n{}", result.stderr[-800:])
        raise RuntimeError("Fallo durante el ensamble final del video con FFmpeg.")

    return final_output


def _remove_render_temps(temp_dir: Path) -> None:
    """Limpieza explícita de temporales heredados (--clean), sin recorrer trabajos."""
    freed = 0
    items = [
        *temp_dir.glob("clip_*.mp4"),
        *temp_dir.glob("graded_*.png"),
        *temp_dir.glob("vignette_*.png"),
        *temp_dir.glob("overlay_*.png"),
        temp_dir / "overlay_texts.ass",
        temp_dir / "mixed_audio.m4a",
        temp_dir / "mixed_audio.wav",
    ]
    for item in items:
        try:
            if item.exists():
                freed += item.stat().st_size
                item.unlink()
        except OSError as e:
            logger.warning("No se pudo borrar el temporal {}: {}", item.name, e)
    logger.info("Temporales de montaje borrados ({:.0f} MB liberados).", freed / 1024 ** 2)

"""
Ruta B: composición tipográfica y de archivo en src/templates/motion_documentary.html.
Edge dibuja cada fotograma y lo codifica con el chip de video; FFmpeg produce el máster con el audio.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlsplit

from PIL import Image, ImageOps, ImageStat

from src.audio_processor import _clean_word
from src.config import settings
from src.editorial import illustrate
from src.logger import logger
from src.media_validation import MASTER_AAC_ARGS, MASTER_VIDEO_ARGS
from src.pictures import cut_figure, find_faces, original
from src.quality_gate import SOURCE_KINDS, load_manifest
from src.scene_motion import _detail_anchor, plan_motion
from src.script_generator import Scene
from src.storyboard import Plate, palette_for, storyboard
from src.wiki_media import _TOPIC_PREFIX

TEMPLATE_PATH = Path(__file__).resolve().parent / "templates" / "motion_documentary.html"
_ORIGIN = "https://cronica.local"  # WebCodecs exige un origen seguro; Playwright lo atiende sin salir a la red
_EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def find_edge_executable() -> Optional[str]:
    """Localiza Microsoft Edge en rutas estándar de Windows, o None para usar Chromium de Playwright."""
    for candidate in _EDGE_CANDIDATES:
        if candidate.exists():
            return str(candidate)
    return None


def is_motion_html_available() -> tuple[bool, str]:
    """Verifica si el entorno dispone de Playwright y navegador para ejecutar Ruta B."""
    if not TEMPLATE_PATH.is_file():
        return False, f"Falta la plantilla {TEMPLATE_PATH.name}."
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "Falta el paquete playwright en Python."
    edge = find_edge_executable()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=edge, timeout=10000)
            try:
                browser.new_page().evaluate("1 + 1")
            finally:
                browser.close()
    except Exception as exc:
        return False, f"No se pudo abrir Edge/Chromium con Playwright: {str(exc).splitlines()[0]}"
    return True, "Playwright + Edge" if edge else "Playwright + Chromium"


def _probe_audio_duration(audio_path: Path) -> Optional[float]:
    """Obtiene la duración exacta de un archivo de audio con ffprobe."""
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        val = float((res.stdout or "").strip())
        return val if val > 0.1 else None
    except Exception:
        return None


def _parse_srt_timestamp(raw: str) -> float:
    m = re.match(r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})", raw.strip())
    if not m:
        return 0.0
    h, m_, s, ms = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return h * 3600.0 + m_ * 60.0 + s + ms / 1000.0


def _parse_srt_to_blocks(srt_path: Path, scenes: List[Scene]) -> list[dict]:
    """Convierte un .srt estándar en bloques por palabra compatibles con motion_documentary.html."""
    raw = srt_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw:
        return []

    scene_spans: list[tuple[float, float, str]] = []
    cur = 0.0
    for sc in scenes:
        st = float(sc.start_time) if sc.start_time is not None else cur
        dur = float(sc.duration or 6.0)
        en = float(sc.end_time) if sc.end_time is not None else (st + dur)
        hl = _clean_word(getattr(sc, "highlight_word", None) or "")
        scene_spans.append((st, en, hl))
        cur = en

    blocks: list[dict] = []
    for chunk in re.split(r"\r?\n\s*\r?\n", raw):
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_idx = 1 if "-->" in lines[1] else (0 if "-->" in lines[0] else -1)
        if ts_idx < 0:
            continue
        parts = lines[ts_idx].split("-->")
        if len(parts) != 2:
            continue
        b_start = _parse_srt_timestamp(parts[0])
        b_end = _parse_srt_timestamp(parts[1])
        if b_end <= b_start:
            continue
        text = " ".join(lines[ts_idx + 1 :]).strip()
        tokens = [t for t in text.split() if t]
        if not tokens:
            continue

        step = (b_end - b_start) / len(tokens)
        words = [
            {
                "text": tok,
                "start": round(b_start + i * step, 3),
                "end": round(b_start + (i + 1) * step, 3),
            }
            for i, tok in enumerate(tokens)
        ]

        mid = (b_start + b_end) * 0.5
        highlight_norm = ""
        for st, en, hl in scene_spans:
            if hl and st <= mid <= en:
                highlight_norm = hl
                break

        blocks.append({
            "start": round(b_start, 3),
            "end": round(b_end, 3),
            "words": words,
            "text": text,
            "highlight_norm": highlight_norm,
        })
    return blocks


def _load_subtitle_blocks(
    subtitles_path: Optional[Path],
    scenes: List[Scene],
    burn_subtitles: bool,
) -> list[dict]:
    """Carga bloques karaoke desde .blocks.json o cae limpiamente a parseo de .srt."""
    if not burn_subtitles or not subtitles_path:
        return []
    blocks_json = subtitles_path.with_suffix(".blocks.json")
    if blocks_json.exists():
        try:
            loaded = json.loads(blocks_json.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                return loaded
        except Exception as exc:
            logger.warning("No se pudo leer {}; se reconstruye desde SRT ({}).", blocks_json.name, exc)
    if subtitles_path.exists():
        return _parse_srt_to_blocks(subtitles_path, scenes)
    return []


def _prepare_plates(image_paths: List[Path], missing: set[int], temp_dir: Path, palette, look: Optional[str]) -> list[Optional[Plate]]:
    """Lee cada foto una vez: original completo, rostros, figura recortada y tono. Sin foto válida, None."""
    from src.video_assembler import _apply_look_pillow

    entries = load_manifest(image_paths[0].parent).get("scenes", {})
    sources = {i: original(p) for i, p in enumerate(image_paths, 1) if i not in missing}
    faces = find_faces(list(dict.fromkeys(sources.values())))
    plates: list[Optional[Plate]] = []
    for i in range(1, len(image_paths) + 1):
        if i not in sources:
            plates.append(None)
            continue
        entry = entries.get(str(i), {})
        kind = SOURCE_KINDS.get(entry.get("source") or "", "stock")
        with Image.open(sources[i]) as im:
            photo = im.convert("RGB")
        photo.thumbnail((1800, 2400), Image.Resampling.LANCZOS)
        plate = Plate(kind, photo.size, faces.get(sources[i], []), credit=entry.get("credit") or {}, focus=_detail_anchor(photo),
                      luma=ImageStat.Stat(ImageOps.grayscale(photo)).mean[0] / 255)
        if kind == "ai":
            photo = illustrate(photo, palette)
        elif kind == "stock" and look:
            graded = temp_dir / f"graded_{i:03d}.png"
            _apply_look_pillow(sources[i], graded, look)
            with Image.open(graded) as im:
                photo = im.convert("RGB").resize(photo.size, Image.Resampling.LANCZOS)
            graded.unlink()
        else:
            # Recuperar el contraste de los escaneos lavados sin tocar su color.
            photo = Image.blend(photo, ImageOps.autocontrast(photo, cutoff=(.4, .4)), .6)
        cut = cut_figure(photo, plate.faces) if kind == "archive" else None
        if cut:
            figure, (x0, y0, x1, y1) = cut
            name = f"figure_{i:03d}.png"
            figure.save(temp_dir / name, compress_level=1)
            fx, fy, fw, fh = plate.faces[0]
            shape = figure.getchannel("A").point(lambda v: 255 * (v > 127))
            solid = ImageStat.Stat(shape).mean[0] / 255
            base = ImageStat.Stat(shape.crop((0, round(figure.height * .95), figure.width, round(figure.height * .97)))).mean[0] / 255
            plate.figure = {"src": f"/plate/{name}", "w": figure.width, "h": figure.height,
                            "face": [((fx + fw / 2) * photo.width - x0) / figure.width, ((fy + fh / 2) * photo.height - y0) / figure.height,
                                     fw * photo.width / figure.width],
                            # Medallones y retratos ovalados: se enseñan enteros, no como busto.
                            "whole": solid > .72 and base < .7 and .75 < figure.width / figure.height < 1.35}
        name = f"plate_{i:03d}.jpg"
        photo.save(temp_dir / name, format="JPEG", quality=93)
        plate.src = f"/plate/{name}"
        plates.append(plate)
    return plates


def _master_command(source: list[str], fps: int, audio_path: Path, output_video_path: Path) -> list[str]:
    return ["ffmpeg", "-y", "-loglevel", "error", *source, "-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0",
            "-r", str(fps), *MASTER_VIDEO_ARGS, "-movflags", "+faststart", *MASTER_AAC_ARGS, "-shortest", str(output_video_path)]


def _film(page, cdp, mode: str, fps: int, total_frames: int, audio_path: Path, output_video_path: Path, sink: dict) -> None:
    """Rueda la película completa. 'captura' es el camino lento, para navegadores sin codificador H.264."""
    stream = mode != "captura"
    source = (["-f", "h264", "-framerate", str(fps), "-i", "-"] if stream else
              ["-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", str(fps), "-i", "-"])
    command = _master_command(source, fps, audio_path, output_video_path)
    # Edge entrega BT.709 limitado sin etiquetar; las capturas JPEG usan rango completo.
    command[command.index("-r"):command.index("-r")] = ["-vf", (
        "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709" if stream else
        "scale=in_range=full:out_range=tv:out_color_matrix=bt709") + ",format=yuv420p"]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=errors
    ) as proc:
        try:
            if stream:
                sink["write"] = proc.stdin.write
                page.evaluate("options => encode(options)", {"frames": total_frames, "fps": fps, "bitrate": 16_000_000, "hardware": mode})
            else:
                for n in range(total_frames):
                    page.evaluate("t => renderAt(t)", n / fps)
                    shot = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 92})
                    proc.stdin.write(base64.b64decode(shot["data"]))
                    if n % (fps * 5) == fps * 5 - 1:
                        logger.info("[Ruta B] {}/{} fotogramas...", n + 1, total_frames)
            proc.stdin.close()
            proc.wait(timeout=max(180, total_frames // 5))
        except BaseException:
            proc.kill()
            raise
        finally:
            sink["write"] = None
        if proc.returncode:
            errors.seek(0)
            raise RuntimeError(f"FFmpeg terminó con código {proc.returncode}: {errors.read().decode(errors='replace')[-600:]}")


def _render_motion(score: dict, plates_dir: Path, audio_path: Path, output_video_path: Path, fps: int) -> str:
    """Abre la composición en Edge y la rueda; si el chip de video falla, codifica por software o por capturas."""
    from playwright.sync_api import sync_playwright

    total_frames = max(1, round(score["duration"] * fps))
    sink: dict[str, Any] = {"write": None}

    def serve(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/plate/"):
            route.fulfill(path=plates_dir / Path(path).name)
        else:
            route.fulfill(path=TEMPLATE_PATH, content_type="text/html; charset=utf-8")

    def receive(data: str, done: int):
        sink["write"](base64.b64decode(data))
        if done % (fps * 20) == 0:
            logger.info("[Ruta B] {}/{} fotogramas ({:.0f} %)...", done, total_frames, 100 * done / total_frames)

    failure: Optional[Exception] = None
    for mode in ("prefer-hardware", "prefer-software", "captura"):
        problems: list[str] = []
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, executable_path=find_edge_executable())
            try:
                context = browser.new_context(viewport={"width": score["width"], "height": score["height"]}, device_scale_factor=1)
                page = context.new_page()
                page.on("pageerror", lambda err: problems.append(str(err)))
                page.on("console", lambda msg: problems.append(msg.text) if msg.type == "error" else None)
                page.expose_function("receive", receive)
                page.route(f"{_ORIGIN}/**", serve)
                page.goto(f"{_ORIGIN}/", wait_until="load")
                page.evaluate("score => load(score)", score)
                _film(page, context.new_cdp_session(page), mode, fps, total_frames, audio_path, output_video_path, sink)
                if problems:
                    raise RuntimeError(f"la composición dio errores: {problems[:3]}")
                return mode
            except Exception as exc:
                failure = exc
                logger.warning("Ruta B con {} falló ({}).", mode, str(exc).splitlines()[0][:300])
            finally:
                browser.close()
        if problems:
            break  # Un fallo de la composición se repetiría con cualquier codificador.
    raise RuntimeError(f"No se pudo renderizar la Ruta B: {failure}") from failure


def assemble_video_motion(
    scenes: List[Scene],
    image_paths: List[Path],
    audio_path: Path,
    subtitles_path: Optional[Path] = None,
    output_video_path: Optional[Path] = None,
    burn_subtitles: bool = True,
    aspect_ratio: str = "9:16",
    temp_dir: Optional[Path] = None,
    look: Optional[str] = None,
    hook_text: Optional[str] = None,
    closing_question: Optional[str] = None,
    opening_image: Optional[Path] = None,
    quick_open: bool = True,
    music_mood: Optional[str] = None,
    category_tag: Optional[str] = None,
    cta_keyword: Optional[str] = None,
    merges: Optional[dict[int, int]] = None,
) -> Path:
    """Monta el video completo de la Ruta B. Las escenas de `merges` no tienen foto válida y se cuentan con texto."""
    _ = (opening_image, quick_open, category_tag, cta_keyword)
    if len(image_paths) < len(scenes):
        raise ValueError(f"Se requieren {len(scenes)} imágenes pero solo hay {len(image_paths)}")
    available, detail = is_motion_html_available()
    if not available:
        raise RuntimeError(detail)

    final_output = output_video_path or settings.FINAL_VIDEO_PATH
    final_output.parent.mkdir(parents=True, exist_ok=True)
    working_temp_dir = temp_dir or settings.TEMP_DIR
    working_temp_dir.mkdir(parents=True, exist_ok=True)

    fps = settings.OUTPUT_FPS
    width, height = (1080, 1920) if aspect_ratio == "9:16" else (1920, 1080)
    image_paths = image_paths[: len(scenes)]
    planned = sum(float(sc.duration or 6.0) for sc in scenes)
    duration = _probe_audio_duration(audio_path) or planned

    manifest = load_manifest(image_paths[0].parent)
    topic = manifest.get("topic") or hook_text or ""
    palette = palette_for(music_mood, topic)
    plates = _prepare_plates(image_paths, set(merges or ()), working_temp_dir, palette, look)
    star = next((p.credit["article_title"] for p in plates if p and str(p.credit.get("code") or "").startswith("A")
                 and p.credit.get("article_title")), _TOPIC_PREFIX.sub("", topic).strip())
    # Las marcas de la voz mueven los títulos aunque el usuario no quiera subtítulos.
    blocks = _load_subtitle_blocks(subtitles_path, scenes, True)
    score = storyboard(scenes, plates, blocks, width=width, height=height, duration=duration, palette=palette, protagonist=star,
                       hook=hook_text, closing=closing_question, plans=plan_motion(scenes, image_paths, subtitles_path))
    if not burn_subtitles:
        score["captions"] = []
    shots = score["shots"]
    logger.info("Ruta B: {} escenas ({}), {} a {} fps, {:.1f}s.", len(shots),
                ", ".join(f"{sum(s['kind'] == k for s in shots)} {k}" for k in ("figure", "print", "full", "words")),
                f"{width}x{height}", fps, duration)

    mixed_audio = audio_path
    mixed_dest = working_temp_dir / "mixed_audio.wav"
    if music_mood and getattr(settings, "ENABLE_BACKGROUND_MUSIC", True):
        try:
            from src.sound_design import mix_narration_with_sound_design

            mixed_audio = mix_narration_with_sound_design(
                audio_path,
                mixed_dest,
                mood=music_mood,
                quick_open_at=None,
                chapter_times=[s["start"] for s in shots[1:] if s.get("year")],
                transition_times=[s["start"] - s["lead"] for s in shots[1:] if s["enter"] in ("slide", "rise")],
                closing_at=shots[-1]["start"] if closing_question else None,
                callout_times=[s["start"] + m["at"] for s in shots for m in s.get("marks", [])],
            )
        except Exception as exc:
            logger.warning("Omitiendo mezcla musical en Ruta B ({}); usando voz original.", exc)
        if mixed_audio == audio_path:
            mixed_dest.unlink(missing_ok=True)

    t0 = time.perf_counter()
    mode = _render_motion(score, working_temp_dir, mixed_audio, final_output, fps)
    logger.info("Candidato Ruta B producido en {:.1f}s con {}: {} ({:.1f} MB)", time.perf_counter() - t0, mode, final_output,
                final_output.stat().st_size / (1024 * 1024))
    return final_output

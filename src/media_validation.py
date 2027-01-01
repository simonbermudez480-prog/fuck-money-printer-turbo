"""Control local del MP4 decodificado, antes de sustituir el máster."""

import json
import math
import re
import subprocess
from fractions import Fraction
from pathlib import Path

from src.config import settings

# La sustitución perceptual de ruido (PNS) del AAC nativo introdujo picos
# de varios dB en mezclas de voz y música que cumplían el límite en PCM.
MASTER_AAC_ARGS = ("-c:a", "aac", "-aac_pns", "0", "-ar", "48000", "-b:a", "128k")
# El máster guarda la calidad; la copia ligera para Buffer se hace al publicar.
MASTER_VIDEO_ARGS = ("-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-maxrate", "12M", "-bufsize", "24M",
                     "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
                     "-color_trc", "bt709")


class AudioLevelError(RuntimeError):
    """Solo los fallos de nivel admiten una segunda codificación desde la fuente."""

    def __init__(self, lufs: float, peak: float):
        self.lufs = lufs
        self.peak = peak
        super().__init__(f"Audio fuera de objetivo: {lufs} LUFS, {peak} dBTP")


def _run(args: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Error ejecutando {args[0]}: {exc}") from exc
    if result.returncode:
        raise RuntimeError(f"Falló {args[0]}: {result.stderr[-600:]}")
    return result


def inspect_master(path: Path, aspect_ratio: str, expected_duration: float) -> dict:
    """Devuelve métricas JSON de un MP4 válido. Nunca modifica el archivo inspeccionado."""
    sizes = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
    if aspect_ratio not in sizes or not math.isfinite(expected_duration) or expected_duration <= 0:
        raise RuntimeError("Formato o duración esperada no válidos")
    probe = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)], 20)
    try:
        info = json.loads(probe.stdout)
        streams = info["streams"]
        video, = [s for s in streams if s["codec_type"] == "video"]
        audio, = [s for s in streams if s["codec_type"] == "audio"]
        fps = float(Fraction(video["avg_frame_rate"]))
        video_s, audio_s = float(video["duration"]), float(audio["duration"])
        duration = float(info["format"]["duration"])
        if ("mp4" not in info["format"]["format_name"].split(",")
                or video["codec_name"] != "h264" or video["pix_fmt"] != "yuv420p"
                or (video["width"], video["height"]) != sizes[aspect_ratio]
                or abs(fps - settings.OUTPUT_FPS) > 0.05
                or audio["codec_name"] != "aac" or int(audio["sample_rate"]) != 48000
                or audio["channels"] not in (1, 2)):
            raise RuntimeError(f"Formato inválido: se requiere MP4 H.264 {aspect_ratio} "
                               f"a {settings.OUTPUT_FPS} fps y AAC 48 kHz")
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise RuntimeError("Máster sin pistas de video/audio válidas") from exc
    if (not all(math.isfinite(s) and s > 0 and abs(s - expected_duration) <= 0.25
                for s in (duration, video_s, audio_s)) or abs(video_s - audio_s) > 0.10):
        raise RuntimeError(f"Duración inválida: video {video_s}s, audio {audio_s}s, "
                           f"esperada {expected_duration}s")

    # Decodificar ambas pistas hasta EOF; -xerror también rechaza paquetes dañados.
    # Umbral de congelación bajo para no confundir un paneo lento con un plano fijo.
    freeze_s = min(3.0, duration * 0.8)
    analysis = _run([
        "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-xerror", "-i", str(path),
        "-map", "0:v:0", "-map", "0:a:0",
        "-vf", f"blackdetect=d=0.5:pix_th=0.05,freezedetect=n=-60dB:d={freeze_s:.3f}",
        "-af", "silencedetect=n=-55dB:d=3,ebur128=peak=true:framelog=verbose",
        "-f", "null", "-",
    ], max(60, duration * 2)).stderr
    for marker, problem in (("black_start:", "negro"), ("freeze_start:", "congelado"),
                            ("silence_start:", "silencio prolongado")):
        if marker in analysis:
            raise RuntimeError(f"Máster inválido: {problem} en {analysis.split(marker)[1].split()[0]}s")
    level = re.search(r"\bI:\s+([-\d.]+) LUFS", analysis)
    true_peak = re.search(r"Peak:\s+([-\d.]+) dBFS", analysis)
    if not level or not true_peak or float(level[1]) <= -55:
        raise RuntimeError("Audio en silencio o medición EBU R128 no disponible")
    lufs, peak = float(level[1]), float(true_peak[1])
    if peak > -1 or abs(lufs + 14) > 1:
        raise AudioLevelError(lufs, peak)
    return {
        "duration_s": duration, "video_duration_s": video_s, "audio_duration_s": audio_s,
        "width": video["width"], "height": video["height"], "fps": fps,
        "video_codec": video["codec_name"], "audio_codec": audio["codec_name"],
        "sample_rate": int(audio["sample_rate"]), "channels": audio["channels"],
        "integrated_lufs": lufs, "true_peak_dbtp": peak,
        "black_detected": False, "freeze_detected": False, "silence_detected": False,
    }


def correct_audio(video: Path, source: Path, output: Path, levels: AudioLevelError) -> None:
    """Copia el video y recodifica una vez desde el PCM o la narración, no desde el AAC."""
    gain = -14 - levels.lufs
    # Compensar el sobrepico de AAC con margen adicional si no basta una ganancia lineal.
    if levels.peak + gain <= -1.5:
        audio_filter = f"volume={gain:.2f}dB"
    else:
        audio_filter = "loudnorm=I=-14:LRA=7:TP=-3.5"
    _run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-i", str(source),
          "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-af", audio_filter,
          *MASTER_AAC_ARGS, "-movflags", "+faststart",
          str(output)], 180)

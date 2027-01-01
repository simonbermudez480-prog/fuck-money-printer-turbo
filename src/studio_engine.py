"""
Motor propio (estudio/, en Rust): cámara 3D sobre las fotos, mapas de satélite, rótulos, música y efectos.
Aquí solo se localiza el programa y se le pide el montaje; la dirección y el dibujo están en estudio/.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from src.config import ROOT_DIR
from src.logger import logger

_STEPS = {"espera": "Esperando a que termine otro montaje", "camara3d": "Midiendo la profundidad de las fotos", "mapas": "Preparando mapas", "sonido": "Componiendo música y efectos", "montaje": "Montando"}
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def executable() -> Optional[Path]:
    """El programa compilado, junto a main.py o donde indique ESTUDIO_EXE."""
    for path in (os.getenv("ESTUDIO_EXE"), ROOT_DIR / "Videos Educativos.exe"):
        if path and Path(path).is_file():
            return Path(path)
    return None


def is_studio_available() -> tuple[bool, str]:
    return (True, "Motor de vídeo listo") if executable() else (False, "Falta «Videos Educativos.exe». Ejecuta estudio/compilar.ps1.")


def assemble_video_studio(*, audio_path: Path, output_video_path: Path, burn_subtitles: bool = True, temp_dir: Optional[Path] = None, **_unused) -> Path:
    """Monta el trabajo al que pertenece la locución. El motor lee de su carpeta el guion, las fotos y los subtítulos."""
    program = executable()
    if not program:
        raise RuntimeError(is_studio_available()[1])
    job_dir = audio_path.parent.parent
    command = [str(program), "render", "--job", str(job_dir), "--out", str(output_video_path)]
    if not burn_subtitles:
        command.append("--sin-subtitulos")
    done = {}
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                          errors="replace", creationflags=_NO_WINDOW) as process:
        for line in process.stdout:
            try:
                step = json.loads(line)
            except ValueError:
                continue
            name, count, total = step.get("paso"), step.get("hecho", 0), max(1, step.get("total", 1))
            quarter = 4 * count // total
            if name in _STEPS and done.get(name) != quarter:
                done[name] = quarter
                logger.info("[Estudio] {} ({:.0f} %)...", _STEPS[name], 100 * count / total)
            elif name == "listo":
                logger.info("[Estudio] {} planos, {:.1f} s de vídeo en {:.1f} s.", step["planos"], step["duracion"], step["segundos"])
        problem = process.stderr.read().strip()
    if process.returncode or not output_video_path.is_file():
        raise RuntimeError(f"El motor de vídeo no terminó: {problem[-600:] or process.returncode}")
    if problem:
        logger.warning("[Estudio] {}", problem[-400:])
    # Si el nivel de audio necesita corrección, se parte de la mezcla y no solo de la voz.
    mix = next(iter((job_dir / "estudio").glob("mezcla_*.wav")), None)
    if mix and temp_dir:
        target = Path(temp_dir) / "mixed_audio.wav"
        try:
            os.link(mix, target)
        except OSError:
            shutil.copy2(mix, target)
    return output_video_path

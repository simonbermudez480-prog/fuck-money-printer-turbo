"""Vincula el MP4 aprobado a los recursos del trabajo, no a la caché global."""
import hashlib
import json
from pathlib import Path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def input_version(job: Path) -> str:
    files = [job / "script.json", job / "aligned_scenes.json", job / "audio" / "narration.mp3"]
    files.extend(sorted((job / "images").glob("scene_*")))
    files.append(job / "images" / "image_manifest.json")
    files.extend(sorted((job / "subtitles").glob("subtitles.*")))
    files.append(job / "estudio" / "ajustes.json")  # titular, música y escenas sin foto elegidos en la aplicación
    entries = [(p.relative_to(job).as_posix(), digest(p)) for p in files if p.is_file()]
    return hashlib.sha256(json.dumps(entries).encode()).hexdigest()


def stamp_master(report: dict, job: Path, video: Path, *, expected_inputs: str | None = None) -> None:
    current = input_version(job)
    if expected_inputs is not None and current != expected_inputs:
        raise RuntimeError("Los recursos cambiaron durante el montaje. Vuelve a montar antes de publicar.")
    report.update(master_sha256=digest(video), input_version=current, pending_render=False)


def is_current(report: dict, job: Path, video: Path) -> bool:
    if report.get("pending_render") or report.get("status") == "discarded" or not video.is_file():
        return False
    return bool(report.get("master_sha256") and video.stat().st_size
                and report["master_sha256"] == digest(video) and report.get("input_version") == input_version(job))

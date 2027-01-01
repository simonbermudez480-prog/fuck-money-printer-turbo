"""
Otro comienzo para un video ya hecho. Se publica como Reel de prueba junto al original, Instagram los enseña a quien no sigue la
cuenta y se ve cuál retiene más. Cambian la primera frase y el titular; el resto del video es el mismo.
"""
import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from src.results import save
from src.script_generator import ScriptOutput, _ask
from src.topic_ideas import _read
from src.wiki_media import _tokenize, fold_text


STARTS = "estudio/comienzos.json"  # otras maneras de empezar un video que se escribió sin ellas


class Opening(BaseModel):
    line: str = Field(description="Primera frase del video, de 6 a 14 palabras, que se entienda sin contexto")
    hook: str = Field(description="Titular en pantalla de esa versión, de 3 a 6 palabras, en caja de oración")


class Openings(BaseModel):
    openings: List[Opening] = Field(description="Dos comienzos, distintos del actual y entre sí")


def _others(found: List[Opening], script: ScriptOutput) -> List[Opening]:
    """Sin la que ya se usa, sin repetir y cada una con su titular."""
    seen, kept = {fold_text(script.scenes[0].narration_text)}, []
    for o in found:
        line, hook = " ".join(o.line.split()), o.hook.strip(" .«»\"")
        if line and hook and fold_text(line) not in seen:
            seen.add(fold_text(line))
            kept.append(Opening(line=line, hook=hook))
    return kept[:2]


def starts(job_dir: Path, script: ScriptOutput) -> List[Opening]:
    """
    Las otras maneras de empezar que ya están escritas: las que se pidieron después o las del guionista. De estas, solo las que el
    video cuenta: al corregir el guion se pudo quitar aquello de lo que hablaban.
    """
    saved = json.loads((job_dir / STARTS).read_text(encoding="utf-8")) if (job_dir / STARTS).is_file() else []
    return _others([Opening(**o) for o in saved] or [Opening(line=line, hook=hook) for line, hook in zip(script.openings, script.hooks) if _closest(line, script)], script)


def propose(job_dir: Path, script: ScriptOutput, hook: str) -> List[Opening]:
    """Dos arranques distintos con lo que ya cuenta el guion: no hay datos nuevos que comprobar, solo otras puertas de entrada."""
    first = script.scenes[0].narration_text
    told = "\n".join(f"{s.scene_id}. {s.narration_text}" for s in script.scenes[1:])
    others = "\n".join(f"- {line}" for line in script.openings if line.strip() and line.strip() != first)
    found = _others(_ask("otro comienzo", f"""Eres guionista de documentales cortos. Este video empieza así:
«{first}» · titular «{hook}»

Sigue así:
{told}

Escribe OTROS DOS comienzos para comparar cuál retiene más. Cada uno tiene que entrar por un hecho distinto y de otra manera: si el actual cuenta un logro, prueba con el precio que pagó y con lo que pasó al final; si es una escena, prueba con una cifra y con una contradicción.
1. Usa solo hechos que estén en el guion de arriba, sin exagerarlos ni añadir nada. Una persona se puede nombrar o no, pero no digas algo falso para intrigar.
2. La frase tiene que encajar con la escena 2, que va justo después: no repitas lo que ella dice.
3. Nada de nacimientos, «¿Sabías que…?», «Esta es la historia de…» ni preguntas. No empieces por un suicidio ni describas cómo fue.
4. El titular promete lo mismo que la frase, sin copiarla y sin parecerse al actual.
{'Ideas que se descartaron al escribirlo, por si alguna sirve:' if others else ''}
{others}""", Openings).openings, script)
    if not found:
        raise RuntimeError("Los comienzos propuestos repetían el actual. Vuelve a intentarlo.")
    keep(job_dir, found)
    return found


def keep(job_dir: Path, openings: List[Opening]) -> None:
    (job_dir / STARTS).parent.mkdir(exist_ok=True)
    save(job_dir / STARTS, [o.model_dump() for o in openings])


def copy_job(job_dir: Path, output_dir: Path) -> Path:
    """Copia el trabajo a una carpeta nueva, sin su publicación ni sus restos de montaje. Sus archivos y su fecha son propios."""
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    base = re.sub(r"_?\d{8}_\d{6}$", "", job_dir.name)
    target = job_dir.with_name(f"{base}_{stamp}")
    shutil.copytree(job_dir, target, ignore=shutil.ignore_patterns("temp", "mezcla_*", "publication.json", "revision_final.json", "*.tmp"))
    report = json.loads((target / "quality_report.json").read_text(encoding="utf-8"))
    for stale in ("master_sha256", "input_version", "reassembled_at", "repaired_at"):
        report.pop(stale, None)
    report.update(video_path=str(output_dir / f"{target.name}.mp4"), contact_sheet=str(output_dir / "review" / f"{target.name}.png"), pending_render=True, status="needs_review",
                  created_at=datetime.now().isoformat(timespec="seconds"))
    save(target / "quality_report.json", report)
    request = _read(target / "request.json")
    request.pop("plan", None)
    save(target / "request.json", {**request, "topic": request.get("topic") or report.get("topic"), "variant_of": job_dir.name})
    return target


def set_look(job_dir: Path, **changes) -> None:
    """Cambia ajustes del video como si los hubiera elegido el usuario en la aplicación (Edits, en estudio/src/job.rs)."""
    path = job_dir / "estudio/ajustes.json"
    path.parent.mkdir(exist_ok=True)
    save(path, {"mood": None, "silent": False, "hidden": [], "without": [], **_read(path), **changes})


def _closest(line: str, script: ScriptOutput) -> int:
    """La escena, sin contar la primera, que más palabras comparte con una frase; 0 si ninguna habla de lo mismo."""
    said = _tokenize(line)
    shared = {n: len(said & _tokenize(s.narration_text)) for n, s in enumerate(script.scenes, 1) if n > 1}
    best = max(shared, key=shared.get, default=0)
    return best if shared.get(best) else 0


def photo_for(job_dir: Path, script: ScriptOutput, line: str) -> Optional[str]:
    """
    La foto con la que abrir si el video empieza con esa frase: la de la escena que más se le parece o, si no hay, la más llamativa
    de las que propone el motor. Nunca la que ya abre. La aplicación hace lo mismo al enseñarlas (estudio/src/library.rs, closest).
    """
    others = (_read(job_dir / "estudio/partitura.json").get("heroes") or [])[1:]
    best = str(_closest(line, script))
    return next((photo for photo in others if photo.rstrip("abcv") == best), next(iter(others), None))

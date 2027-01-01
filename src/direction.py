"""
Dirección (FR-79, FR-81): con qué tono se dice cada escena y qué se oiría de fondo. Se elige de dos listas cortas: así el narrador es
siempre la misma persona y todo lo que suena es una grabación de verdad.
"""
import json
import re
from itertools import groupby
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from pydantic import BaseModel, Field

from src.config import ROOT_DIR
from src.logger import logger
from src.topic_ideas import _read
from src.wiki_media import fold_text

FOLDER = ROOT_DIR / "assets/sonidos"
CATALOG = FOLDER / "catalogo.json"  # lo leen también el motor y la aplicación
SOUNDS: dict[str, dict] = json.loads(CATALOG.read_text(encoding="utf-8")) if CATALOG.is_file() else {}

# (cuándo se usa, cómo se le pide a la voz). Google aconseja pocas palabras: con indicaciones largas la voz deja de parecer la misma.
# Nada de susurros: en un móvil, en la calle, no se entienden.
TONES = {
    "grave": ("muerte, pérdida o injusticia", "solemn, heavy, low voice"),
    "tension": ("peligro, espera, algo está a punto de pasar", "tense, urgent, clearly voiced"),
    "intimo": ("una confidencia, lo que casi nadie supo", "soft, warm, confiding, clearly voiced"),
    "asombro": ("un hecho difícil de creer", "amazed, bright, voice rising"),
    "energia": ("acción, viaje, invento, triunfo", "excited, adventurous, fast"),
    "ironia": ("una contradicción o una ironía del destino", "wry, amused, teasing"),
    "emocion": ("homenaje, despedida, gratitud", "deeply moved, tender"),
    "intriga": ("una pregunta, un misterio", "mysterious, curious"),
}


class Cue(BaseModel):
    scene: int = Field(description="Número de escena")
    tone: Optional[str] = Field(default=None, description="Una de las claves de TONOS, o null")
    sound: Optional[str] = Field(default=None, description="Una de las claves de SONIDOS, o null")


class Cues(BaseModel):
    cues: List[Cue] = Field(description="Una por escena, en orden")


def _years(scenes: Sequence) -> List[int]:
    """En qué año ocurre cada escena: el que dice o el último que se dijo; antes del primero, ese. Si no hay ninguno, no se descarta nada."""
    said = [re.findall(r"\b(?:1\d{3}|20\d{2})\b", f"{s.narration_text} {s.location_date_tag or ''}") for s in scenes]
    last, found = next((int(years[0]) for years in said if years), 9999), []
    for years in said:
        last = int(years[-1]) if years else last
        found.append(last)
    return found


def _known(value: Optional[str], options: dict) -> Optional[str]:
    key = fold_text(value or "").strip()
    return key if key in options else None


def direct(script, ask: Callable) -> bool:
    """Anota en cada escena su tono y su sonido. Si ningún modelo responde, el video se cuenta como siempre."""
    lines = "\n".join(f"{n}. {s.narration_text}" for n, s in enumerate(script.scenes, 1))
    tones = "\n".join(f"- {key}: {when}" for key, (when, _) in TONES.items())
    sounds = "\n".join(f"- {key}: {sound['about']}" for key, sound in SOUNDS.items())
    try:
        found = ask("tono y sonidos", f"""Diriges un documental corto. La voz es siempre la del mismo narrador, cercano y sereno. Decide cómo dice cada escena y qué se oiría de fondo.

TONOS
{tones}
La mayoría de las escenas van sin tono (null): se cuentan con naturalidad. Pon uno donde cambia la emoción, entre un tercio y la mitad de las escenas. Dos escenas seguidas con la misma emoción llevan el mismo. La pregunta final, 'intriga'. Nunca 'energia', 'asombro', 'ironia' ni 'intimo' junto a una muerte, una desgracia, un abuso o una boda con una menor: ahí, 'grave' o null.

SONIDOS
{sounds}
Solo si la escena ocurre en un sitio y un momento en los que ese sonido, y no otro parecido, se oiría de verdad: en una emisora de radio no suena una máquina de escribir. Null en las cifras, los cargos, las obras, las opiniones y las metáforas, y siempre que dudes: como mucho, en la mitad de las escenas. Junto a una muerte o una desgracia, solo lo que se oiría allí: campanas, lluvia, una multitud o aquello que la causa. Varias escenas seguidas en el mismo sitio llevan el mismo. No uses el mismo sonido en dos momentos alejados del video.

TEMA: {script.topic}
{lines}""", Cues, quick=True).cues
    except ConnectionError:
        raise
    except Exception as exc:
        logger.warning("Sin tonos ni sonidos ({}): se cuenta como siempre.", str(exc)[:120])
        return False
    years, before, heard = _years(script.scenes), None, set()
    chosen = {cue.scene: cue for cue in found}
    for n, (scene, year) in enumerate(zip(script.scenes, years), 1):
        cue = chosen.get(n) or Cue(scene=n)
        scene.tone, sound = _known(cue.tone, TONES), _known(cue.sound, SOUNDS)
        about = SOUNDS.get(sound or "", {})
        # Cada sonido, en un solo tramo del video, nunca antes de que existiera y ninguno alegre en una escena grave.
        fits = sound and about.get("since", 0) <= year and (sound == before or sound not in heard) and not (about.get("cheerful") and scene.tone == "grave")
        scene.sound = sound if fits else None
        before = scene.sound
        heard.add(before)
    logger.info("Tono en {} escena(s) y sonido de fondo en {}.", sum(bool(s.tone) for s in script.scenes), sum(bool(s.sound) for s in script.scenes))
    return True


def credits(job_dir: Path, scenes: Sequence) -> str:
    """Autores de los sonidos que se oyen en el video, cuando ellos o su licencia piden que se los nombre."""
    look = _read(job_dir / "estudio/ajustes.json")
    chosen = look.get("sounds") or {}
    heard = [] if look.get("quiet") else [SOUNDS.get(chosen.get(str(n), s.sound) or "") for n, s in enumerate(scenes, 1)]
    names = dict.fromkeys(f"{s['author']} ({s['license']})" if s["license"].startswith("CC BY") else s["author"] for s in heard if s and s.get("credit"))
    return f"Sonidos: {', '.join(names)}." if names else ""


def turns(scenes: Sequence) -> Optional[List[tuple[str, str]]]:
    """El texto en tramos con su indicación para la voz, o None si nada lleva tono. Lo que comparte emoción se dice de un tirón."""
    if not any(s.tone in TONES for s in scenes):
        return None
    return [(" ".join(s.narration_text for s in part), TONES[tone][1] if tone else "")
            for tone, part in groupby(scenes, key=lambda s: s.tone if s.tone in TONES else None)]

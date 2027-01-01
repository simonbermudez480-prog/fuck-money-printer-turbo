"""
Faltas de ortografía en lo que se lee en pantalla. «Direccion» y «politicos» llegaron a un video publicado: el guion venía sin
tildes y nadie lo miraba.
"""
import re
from typing import Callable, Iterable, List

from pydantic import BaseModel, Field

from src.wiki_media import fold_text

_PROMPT = """Eres corrector de textos en español. Estos son los textos que se leen y se oyen en un video. Señala solo las palabras mal escritas: tildes que faltan o sobran, letras cambiadas, dos palabras pegadas.
Ten en cuenta el sentido de la frase: «paso» y «pasó», «esta» y «está» son correctas según el caso. Las mayúsculas también llevan tilde. No toques los nombres propios, las palabras de otros idiomas, los números, la puntuación ni el estilo. Si no hay faltas, devuelve la lista vacía.

TEXTOS
"""


class Typo(BaseModel):
    written: str = Field(description="La palabra tal como está escrita")
    right: str = Field(description="La misma palabra, bien escrita")


class Typos(BaseModel):
    typos: List[Typo]


def on_screen(script) -> list[str]:
    """Todo lo que el video enseña o dice."""
    tags = [t for s in script.scenes for t in (s.location_date_tag, s.stat_callout)]
    return [t for t in dict.fromkeys([*(s.narration_text for s in script.scenes), *tags, script.hook_text, script.closing_question, script.metadata.title]) if t]


def typos(texts: Iterable[str], ask: Callable) -> dict[str, str]:
    """Palabras mal escritas y su corrección. Solo cuentan las que de verdad aparecen en los textos."""
    lines = [t for t in texts if t and t.strip()]
    if not lines:
        return {}
    found = ask("ortografía", _PROMPT + "\n".join(f"- {line}" for line in lines), Typos, quick=True, optional=True).typos
    words = set(re.findall(r"\w+", " ".join(lines)))
    return {t.written: t.right for t in found if t.written in words and t.right != t.written and re.fullmatch(r"\w+(?: \w+)?", t.right)}


def only_accents(found: dict[str, str]) -> dict[str, str]:
    """Las que se pueden corregir sin preguntar: cambia una tilde, no la palabra."""
    return {wrong: right for wrong, right in found.items() if fold_text(wrong) == fold_text(right)}


def fix(text: str | None, found: dict[str, str]) -> str | None:
    return re.sub(r"\w+", lambda m: found.get(m[0], m[0]), text) if text else text


def fix_script(script, found: dict[str, str]) -> None:
    for scene in script.scenes:
        for name in ("narration_text", "location_date_tag", "stat_callout", "highlight_word"):
            setattr(scene, name, fix(getattr(scene, name), found))
    for name in ("hook_text", "closing_question", "narration_full"):
        setattr(script, name, fix(getattr(script, name), found))
    script.metadata.title = fix(script.metadata.title, found)
    script.openings = [fix(line, found) for line in script.openings or []]
    for remark in script.remarks:
        remark.line = fix(remark.line, found)

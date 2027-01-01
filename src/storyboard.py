"""
Dirección de la Ruta B: qué se ve en cada escena, sobre qué fondo, con qué título y cómo entra.
Funciones puras sobre el guion, la ficha de cada foto y las marcas de la voz. El dibujo está en motion_documentary.html.
"""
import re
import unicodedata
import zlib
from dataclasses import dataclass, field
from typing import Optional

from src.audio_processor import _clean_display_chunk, curly
from src.editorial import LOOSE_WORDS, SMALL_WORDS, _clean, place_and_date

# Tinta oscura, campo de color, papel y tinta media de las ilustraciones. Un juego por video.
PALETTES = {
    "petroleo": ("#10282d", "#a4262c", "#e5e7e2", "#5f8a8c"),
    "botella": ("#15281f", "#bd8b2b", "#e7e7df", "#73876f"),
    "prusia": ("#11233d", "#b3322c", "#e4e7e8", "#6484a8"),
    "tabaco": ("#2a211b", "#2c6a58", "#e8e6df", "#94806a"),
    "vino": ("#36121c", "#c0953b", "#e8e5e1", "#9a736b"),
}
_BY_MOOD = {
    "epic_history": ("botella", "prusia"),
    "mystery_intrigue": ("petroleo", "vino"),
    "tragic_drama": ("vino", "tabaco"),
    "science_wonder": ("prusia", "petroleo"),
}
ACCENT = "#f3ce89"
_DEATH = re.compile(r"\b(muri|fallec|muert|asesin|fusil)", re.I)
_PAPER_ITEM = re.compile(r"\b(portada|cover|documento?s?|manuscri|newspaper|periódico|decreto|afiche|cartel|poster|"
                         r"folleto|carta|letter|page|página|gaceta|mapa?s?|carte|atlas|firma|signature|autograph|partitura|score)", re.I)


@dataclass
class Plate:
    """Lo que se sabe de la foto de una escena."""
    kind: str                                   # archive, stock, ai
    size: tuple[int, int]
    faces: list = field(default_factory=list)   # [x, y, ancho, alto] en fracciones
    figure: Optional[dict] = None               # recorte de tijera: src, w, h, face, whole
    credit: dict = field(default_factory=dict)
    luma: float = .5
    focus: tuple[float, float] = (.5, .45)
    src: str = ""


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", (text or "").casefold()).encode("ascii", "ignore").decode()


def palette_for(mood: Optional[str], topic: str) -> tuple[str, str, str, str]:
    names = _BY_MOOD.get((mood or "").strip().lower(), _BY_MOOD["epic_history"])
    return PALETTES[names[zlib.crc32(_fold(topic).encode()) % len(names)]]


def identity(plate: Plate, subject: Optional[str]) -> tuple[str, str]:
    """Nombre y oficio de un retrato. Solo si la propia ficha del archivo nombra a esa persona."""
    label = plate.credit.get("label") or ""
    name = plate.credit.get("article_title") or subject or ""
    evidence = _fold(" ".join(str(plate.credit.get(k) or "") for k in ("title", "description", "label")))
    if not name or len(plate.faces) != 1 or "(" in name or _fold(name).split()[-1] not in evidence:
        return "", ""
    role = re.match(rf"{re.escape(name)}, ([^,\[;(.]{{4,44}})", label)
    return name, role.group(1).strip().capitalize() if role else ""


def spoken_words(scenes, blocks: list[dict]) -> list[list[dict]]:
    """Palabras de cada escena con su instante. Se marcan los años y la palabra clave, sin sus artículos."""
    flat = [word for block in blocks for word in block["words"]]
    counts = [len(scene.narration_text.split()) for scene in scenes]
    grouped, cursor = [], 0
    for scene, count in zip(scenes, counts):
        if sum(counts) == len(flat):
            words = flat[cursor:cursor + count]
            cursor += count
        else:  # Subtítulos editados a mano: repartir por tiempo.
            words = [w for w in flat if (scene.start_time or 0) - .05 <= w["start"] < (scene.end_time or 0) - .05]
        keys = {_fold(w).strip("'\"“”«».,;:¿?¡!") for w in (scene.highlight_word or "").split()} - SMALL_WORDS - {""}
        for word in words:
            token = _fold(word.get("text", "")).strip("'\"“”«».,;:¿?¡!()")
            word["key"] = token in keys or bool(re.fullmatch(r"1[0-9]{3}|20[0-9]{2}", token))
        grouped.append(words)
    return grouped


def pages_of(words: list[dict]) -> list[dict]:
    """Pantallas de 3 a 8 palabras cortadas donde la frase respira: punto, coma o antes de un conector."""
    pages, start = [], 0

    def rank(end: int) -> tuple:
        text = words[end - 1]["text"].rstrip("'\"")
        last, following = _fold(text), _fold(words[end]["text"]) if end < len(words) else ""
        pause = 4 if text[-1:] in ".;:?!" else 3 if text[-1:] == "," else 0 if last in LOOSE_WORDS else 2 if following in LOOSE_WORDS else 1
        return pause, end

    while start < len(words):
        ends = [e for e in range(start + 3, min(start + 8, len(words)) + 1) if len(words) - e not in (1, 2)]
        end = max(ends, key=rank, default=len(words))
        pages.append({"words": [{"text": curly(w["text"]), **{k: w[k] for k in ("start", "end", "key")}} for w in words[start:end]]})
        start = end
    return pages


def second_beat(words: list[dict], start: float, end: float) -> float:
    """En escenas de más de 4,6 s, el instante de la frase más cercano a la mitad: ahí cambia el encuadre."""
    if end - start < 4.6:
        return 0
    middle = start + (end - start) * .46
    openings = [w["start"] for before, w in zip(words, words[1:])
                if before["text"].rstrip("'\"")[-1:] in ".,;:?!" or w["start"] - before["end"] > .25]
    near = min(openings or [middle], key=lambda t: abs(t - middle))
    return round((near if abs(near - middle) < (end - start) * .2 else middle) - start - .06, 3)


def _ground(kind: str, luma: float, palette, last: Optional[str], used: dict) -> str:
    dark, tinted, sheet, _ = palette
    options = (dark, tinted) if kind != "print" else (sheet, dark, tinted) if luma < .72 else (dark, tinted)
    options = [c for c in options if c != last] or list(options)
    choice = min(options, key=lambda c: used.get(c, 0))
    used[choice] = used.get(choice, 0) + 1
    return choice


def _entrance(i: int, scene, before: str) -> dict:
    if i == 0:
        return {"enter": "none", "lead": 0, "span": 0}
    if _DEATH.search(scene.narration_text):
        return {"enter": "fade", "lead": .3, "span": .75}
    if scene.narrative_beat == "twist" and before != "full":
        return {"enter": "cut", "lead": 0, "span": 0}
    return {"enter": "rise" if i % 3 == 2 else "slide", "lead": .18, "span": .62}


def _covers_face(plate: Plate, width: int, height: int) -> bool:
    """En una imagen a sangre, ¿caería el título de arriba sobre una cara?"""
    k = max(width / plate.size[0], height / plate.size[1])
    drop = (plate.size[1] * k - height) / 2
    return any(y * plate.size[1] * k - drop < height * .3 and (y + h) * plate.size[1] * k - drop > height * .08
               for _, y, _, h in plate.faces)


def _asks(closing: str, narration: str) -> bool:
    ask, said = _fold(closing), _fold(narration)
    return bool(ask) and len(set(ask.split()) & set(said.split())) >= .7 * len(set(ask.split()))


def storyboard(scenes, plates: list[Optional[Plate]], blocks: list[dict], *, width: int, height: int, duration: float,
               palette: tuple[str, str, str, str], protagonist: str = "", hook: Optional[str] = None,
               closing: Optional[str] = None, plans: Optional[dict] = None) -> dict:
    """
    Partitura completa. Una escena sin foto válida (plate None) se cuenta con su propia narración en pantalla:
    ni repite otra imagen ni inventa una.
    """
    dark, tinted, *_ = palette
    hook, closing, plans = _clean(hook), _clean(closing), plans or {}
    shots, used, known, last_ground, last_tag, cursor = [], {}, set(), None, None, 0.0
    # Recortes de la protagonista: acompañan al texto solo cuando la frase no presenta a otra persona.
    stars = [p.figure for p in plates if p and p.figure and protagonist and _fold(identity(p, protagonist)[0]) == _fold(protagonist)]
    seen = {star["src"]: 0 for star in stars}
    for i, (scene, plate, words) in enumerate(zip(scenes, plates, spoken_words(scenes, blocks))):
        start = float(scene.start_time) if scene.start_time is not None else cursor
        end = float(scene.end_time) if scene.end_time is not None else start + float(scene.duration or 6)
        cursor = end
        final = i == len(scenes) - 1
        question = final and closing and _asks(closing, scene.narration_text)
        place, date = place_and_date(scene.location_date_tag, scene.narration_text)
        shot = {"start": round(start, 3) if i else 0.0, "end": round(duration if final else end, 3),
                "accent": ACCENT, "beat": second_beat(words, start, end), "snap": i % 2 == 0, "turn": round((-1) ** i * (.016 + .003 * (i % 3)), 4), "titles": []}
        titles = shot["titles"]
        if not plate and not i and stars:
            plate = next(p for p in plates if p and p.figure is stars[0])  # Sin foto de apertura, abre la protagonista.
        if (not plate or question) and words:
            kind = "words"
            shot["pages"] = pages_of(words)
            if stars and (question or not scene.subject_name or _fold(scene.subject_name) == _fold(protagonist)):
                shot["figure"] = min(stars, key=lambda star: seen[star["src"]])
                seen[shot["figure"]["src"]] += 1
        elif plate and plate.figure and plate.kind == "archive":
            kind = "figure"
            shot["figure"] = plate.figure
            if plate.figure["src"] in seen:
                seen[plate.figure["src"]] += 1
        elif plate and plate.kind == "archive":
            # Tras dos copias seguidas, una foto con resolución de sobra ocupa la pantalla entera.
            paper = _PAPER_ITEM.search(str(plate.credit.get("title") or ""))
            bleeds = not paper and i not in plans and plate.size[1] >= 1000 and plate.size[0] >= 700
            streak = [s["kind"] for s in shots[-2:]] == ["print", "print"]
            kind = "full" if bleeds and (streak or plate.size[1] / plate.size[0] > 1.6) else "print"
        else:
            kind = "full"
        shot["kind"] = kind
        shot.update(_entrance(i, scene, shots[-1]["kind"] if shots else ""))
        if kind in ("print", "full") and plate:
            face = max(plate.faces, key=lambda f: f[2] * f[3], default=None)
            shot.update(photo={"src": plate.src, "w": plate.size[0], "h": plate.size[1]}, ai=plate.kind == "ai", zoom=.2,
                        focus=[round(face[0] + face[2] / 2, 3), round(face[1] + face[3] / 2, 3)] if face and len(plate.faces) == 1
                        else [round(v, 3) for v in plate.focus])
        if kind != "full":
            shot["ground"] = last_ground = _ground(kind, plate.luma if plate else 0, palette, last_ground, used)
            shot["tint"] = tinted if shot["ground"] == dark else dark
        if kind == "print":
            title = str(plate.credit.get("title") or "")
            shot["sheet"] = bool(_PAPER_ITEM.search(title)) and not plate.faces
            plan = plans.get(i)
            if plan and plan.kind == "underline":
                (x0, y0), (x1, y1) = plan.points
                shot["marks"] = [{"box": [x0, y0, x1, y1], "at": round(plan.reveal, 3)}]
            elif plan and plan.kind == "route":
                shot["route"] = {"points": [list(p) for p in plan.points], "at": round(plan.reveal, 3)}

        name, role = identity(plate, scene.subject_name or protagonist) if kind in ("figure", "print") else ("", "")
        named = _fold(name) in known
        if i == 0 and hook:
            shot["hook"] = True
            titles.append({"text": hook})
            if name:
                known.add(_fold(name))
                at = _spoken_at(words, name, start, 3.0)
                titles.append({"text": name, "at": at})
                if at > 4.6:
                    titles[0]["until"] = 3.0
        else:
            if name and not named:
                known.add(_fold(name))
                titles.append({"text": name, "note": role})
                shot["year"] = date if date.isdigit() and kind == "figure" else ""
            elif place or date:
                tag = ", ".join(v for v in (place, date) if v)
                if kind == "figure" and date.isdigit():
                    shot["year"] = date
                    tag = place
                if tag and tag != last_tag:
                    titles.append({"text": tag})
                last_tag = tag or last_tag
        if final and closing and not question and end - start > 5:
            titles.append({"text": closing, "at": round(shot["end"] - start - 3.4, 2)})
        if kind == "full" and titles and plate:
            shot["low"] = _covers_face(plate, width, height)
        if scene.stat_callout and _clean(scene.stat_callout) and not titles and kind != "words":
            titles.append({"text": _clean(scene.stat_callout)})
        shots.append(shot)
    captions = [{"start": b["start"], "end": b["end"], "words": [
        {"text": text, "start": w["start"], "end": w["end"], "key": w.get("key", False)}
        for w, text in zip(b["words"], _clean_display_chunk(b["words"])) if text]} for b in blocks]
    return {"width": width, "height": height, "duration": round(duration, 3), "shots": shots, "captions": captions}


def _spoken_at(words: list[dict], name: str, start: float, earliest: float) -> float:
    """Instante en que la voz termina de llegar al nombre, para que aparezca al pronunciarse."""
    first, last = _fold(name).split()[0], _fold(name).split()[-1]
    folded = [_fold(w["text"]).strip("'\"“”«».,;:") for w in words]
    for n, token in enumerate(folded):
        if token == first and last in folded[n:n + len(name.split()) + 1] and words[n]["start"] - start >= earliest:
            return round(words[n]["start"] - start, 2)
    return earliest

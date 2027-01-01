"""
Revisión del borrador antes de grabarlo (FR-41). No juzga el estilo: señala lo que se puede comprobar para que el
modelo corrija su propio texto en lugar de escribir otro desde cero.
"""
import difflib
import re

from src.research import Dossier
from src.wiki_media import _tokenize, fold_text

_NUMBERS = {
    **{w: n for n, w in enumerate("uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince "
                                  "dieciseis diecisiete dieciocho diecinueve veinte veintiuno veintidos veintitres "
                                  "veinticuatro veinticinco veintiseis veintisiete veintiocho veintinueve".split(), 1)},
    **{w: n * 10 for n, w in enumerate("treinta cuarenta cincuenta sesenta setenta ochenta noventa".split(), 3)},
    **{w: n * 100 for n, w in enumerate("cien doscientos trescientos cuatrocientos quinientos seiscientos setecientos "
                                        "ochocientos novecientos".split(), 1)},
}
_HUNDREDS = "|".join(w for w, n in _NUMBERS.items() if n >= 100)
_YEAR = re.compile(rf"\bmil (?:{_HUNDREDS})(?: \w+(?: y \w+)?)?|\bdos mil \w+(?: y \w+)?", re.I)


def years_to_digits(text: str) -> str:
    """
    «mil novecientos veicuatro» -> «1924». Con cifras la voz lo lee igual, el subtítulo se entiende de un vistazo,
    las fechas se pueden comprobar y una errata no llega a la locución.
    """
    def replace(match: re.Match) -> str:
        words = match[0].split()
        total = 2000 if fold_text(words[0]) == "dos" else 1000
        used = 2 if total == 2000 else 1
        for i, word in enumerate(words[used:], used):
            if word.lower() == "y":
                continue
            plain = fold_text(word)
            close = [plain] if plain in _NUMBERS else (
                difflib.get_close_matches(plain, _NUMBERS, n=1, cutoff=0.8) if used > (2 if total == 2000 else 1) else [])
            if not close:
                break
            total += _NUMBERS[close[0]]
            used = i + 1
        if used == (2 if total >= 2000 else 1):
            return match[0]
        return " ".join([str(total), *words[used:]])

    return _YEAR.sub(replace, text)


def is_quoted(quote: str, text: str) -> bool:
    """¿La cita existe en la referencia? Basta un tramo literal: a veces une dos frases o recorta un paréntesis."""
    words = re.findall(r"\w+", fold_text(quote))
    source = " ".join(re.findall(r"\w+", fold_text(text)))
    return len(words) >= 3 and any(" ".join(words[i:i + 5]) in source for i in range(max(1, len(words) - 4)))


def _names(text: str) -> list[str]:
    """Nombres propios de dos o más palabras, sin contar la mayúscula que abre la frase."""
    word = r"[A-ZÁÉÍÓÚÑÜ][\wáéíóúñü]+"
    found = re.findall(rf"{word}(?:\s+(?:(?:de|del|la|las|los|y)\s+)*{word})+", text)
    return [name for name in found if len(_tokenize(name)) >= 2]


def _is_vague(text: str) -> bool:
    """Sin cifras ni nombres propios, la frase serviría para cualquier otro personaje."""
    return not re.search(r"\d|(?<=[\wáéíóúñü,;:] )[«\"]?[A-ZÁÉÍÓÚÑÜ]", text)


def _list(numbers) -> str:
    return ", ".join(map(str, numbers))


# Un acertijo no puede enseñar casi nada hasta el final, y una pregunta de «mito o verdad» se lee en grande.
_REAL_PHOTOS = {"quien": 0.25, "mito": 0.4}


def minimum_catalog(catalog: list[dict], scenes: int, format: str = "historia") -> int:
    """Escenas que deben llevar material real, si hay suficiente: seis de cada diez en una historia o un ranking."""
    return min(len(catalog), round(scenes * _REAL_PHOTOS.get(format, 0.6))) if len(catalog) >= 4 else 0


_FLAT_OPENING = re.compile(r"^(?:en|el|desde|durante|hacia|tras)\s+(?:\w+\s+(?:de\s+)?){0,2}(?:\d{4}|\d{1,2} de)\b|\bnaci[óo]\b|^(?:hoy|esta es|la historia)\b", re.I)
_CONNECTOR = re.compile(r"^(?:pero|por eso|sin embargo|entonces|aunque|así que)\b", re.I)
_PUFF = re.compile(r"\b(?:brillante|genial|singular|descomunal|impecables?|extraordinari[oa]s?|excepcional(?:es)?|indiscutible|prestigios[oa]s?|"
                   r"ilustres?|magistral|asombros[oa]s?|increíbles?|legendari[oa]s?|sin precedentes|revolucion[óo]|trascendi[óo]|dejó huella|"
                   r"marcó un antes|su legado|emblemátic[oa]s?|icónic[oa]s?|máximo reconocimiento|mente maestra|con maestría)\b", re.I)
_LIST_LINK = re.compile(r"^(?:además|también|asimismo|posteriormente|luego|más tarde|igualmente)\b", re.I)


def _wording_problems(scenes) -> list[str]:
    problems = []
    puffed = [(i, found[0]) for i, s in enumerate(scenes, 1) if (found := _PUFF.search(s.narration_text))]
    if puffed:
        problems.append("Elogios vacíos: " + ", ".join(f"escena {i} («{word}»)" for i, word in puffed)
                        + ". Quítalos y cuenta el hecho que lo demuestra.")
    long = [i for i, s in enumerate(scenes, 1) if len(s.narration_text.split()) > 26]
    if long:
        problems.append(f"Escenas {_list(long)}: demasiado largas para decirlas de un tirón. Pártelas o recórtalas.")
    return problems


def _pace_problems(script, dossier: Dossier) -> list[str]:
    """Lo que hace que alguien se vaya de una historia: apertura plana, ficha biográfica y hechos que solo se suman."""
    scenes, problems = script.scenes, []
    first = scenes[0].narration_text
    if len(first.split()) > 15 or _FLAT_OPENING.search(first):
        problems.append("Escena 1: no engancha. Ábrela con el hecho más fuerte de toda la historia en 6 a 12 palabras, sin fecha, "
                        "lugar ni nacimiento al principio.")
    name = re.sub(r"\s*\(.*\)$", "", dossier.title)
    if len(name.split()) > 1:
        repeated = [i for i, s in enumerate(scenes, 1) if fold_text(name) in fold_text(s.narration_text)]
        if len(repeated) > 3:
            problems.append(f"Escenas {_list(repeated)}: repiten «{name}». Déjalo en una de las dos primeras y usa después el apellido, "
                            "un pronombre o nada.")
    dated = [i for i, s in enumerate(scenes, 1) if re.match(r"(?:en|desde|para|hacia)\s+(?:\w+\s+de\s+)?\d{4}", s.narration_text, re.I)]
    if len(dated) > max(2, len(scenes) // 5):
        problems.append(f"Escenas {_list(dated)}: empiezan por la fecha y suenan a cronología. Empieza por quién hace qué.")
    tics = [i for i, s in enumerate(scenes, 1) if _CONNECTOR.match(s.narration_text)]
    if len(tics) > 3:
        problems.append(f"Escenas {_list(tics)}: demasiadas empiezan por «Pero», «Por eso» o similar y suena a muletilla. Déjalo en dos o tres; "
                        "en las demás, que el propio hecho contradiga o explique al anterior.")
    linked = [i for i, s in enumerate(scenes, 1) if _LIST_LINK.match(s.narration_text)]
    if linked:
        problems.append(f"Escenas {_list(linked)}: se suman a la anterior en lugar de responderle. Enlázalas con un «pero» o un «por eso», o quítalas.")
    return problems + _wording_problems(scenes)


_DAY = re.compile(r"\b(\d{1,2} de (?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre))\b(?! de \d{4})", re.I)


def _undated(scenes, text: str) -> list[str]:
    """Un día sin su año se entiende como del último año que se dijo. Si la referencia lo sitúa en otro, hay que decirlo."""
    problems, last = [], None
    for i, scene in enumerate(scenes, 1):
        years = re.findall(r"\b(?:1\d{3}|20\d{2})\b", scene.narration_text)
        for day in _DAY.findall(scene.narration_text):
            real = sorted(set(re.findall(rf"\b{day} de (\d{{4}})", text, re.I)))
            if real and not {*years, last} & set(real):
                problems.append(f"Escena {i}: «{day}» va sin año y lo último que se dijo es {last or 'nada'}. Di el año: {' o '.join(real)}.")
        last = years[-1] if years else last
    return problems


def script_problems(script, target_words: int, dossier: Dossier, least: int | None = None) -> list[str]:
    """Observaciones comprobables sobre el borrador, redactadas como instrucciones de corrección. `least`: palabras que bastan, si se le quitó relleno."""
    scenes, story = script.scenes, dossier.format == "historia"
    asks = {i for i, s in enumerate(scenes, 1) if (s.part or "").startswith("pregunta")}  # una pregunta puede llevar un dato falso: no lo afirma
    problems = []
    count = len(script.narration_full.split())
    if abs(count - target_words) * 10 > target_words and not (least and least <= count < target_words):
        gap = target_words - count
        problems.append(f"Extensión: {count} palabras de {target_words}. " + (
            f"Faltan {gap}: amplía las escenas más breves o añade escenas con otros hechos de la referencia." if gap > 0
            else f"Sobran {-gap}: quita los datos menos importantes."))

    if len(scenes) >= 6:
        problems += _pace_problems(script, dossier) if story else _wording_problems(scenes)

    seen: list[tuple[int, set]] = []
    for i, scene in enumerate(scenes, 1):
        if i in asks:
            continue
        words = _tokenize(scene.narration_text)
        twin = next((j for j, other in seen if len(words) >= 4 and len(words & other) >= 0.8 * min(len(words), len(other))
                     and len(other) >= 4), None)
        if twin:
            problems.append(f"Escena {i}: repite lo que ya cuenta la {twin}. Cuenta otro hecho.")
        seen.append((i, words))

    if not dossier.text:
        return problems

    folded = fold_text(dossier.text)
    for i, scene in enumerate(scenes, 1):
        if i in asks:
            continue
        for year in dict.fromkeys(re.findall(r"\b(?:1\d{3}|20\d{2})\b", scene.narration_text)):
            if year not in folded:
                problems.append(f"Escena {i}: el año {year} no aparece en la referencia. Corrígelo u omítelo.")
        for name in dict.fromkeys(_names(scene.narration_text)):
            if not any(token in folded for token in _tokenize(name.split()[-1]) or _tokenize(name)):
                problems.append(f"Escena {i}: «{name}» no aparece en la referencia. Corrígelo u omítelo.")

    problems += _undated(scenes, dossier.text)
    vague = [i for i, scene in enumerate(scenes, 1)
             if not scene.archive_file and not scene.narration_text.rstrip().endswith("?") and _is_vague(scene.narration_text)]
    if story and len(vague) > max(1, len(scenes) * 0.15):
        problems.append(f"Escenas {_list(vague)}: frases que servirían para cualquier otro personaje. Sustitúyelas por hechos "
                        "de la referencia con un nombre, un lugar, una obra o una fecha.")

    by_file = {entry["title"]: entry for entry in dossier.catalog}
    by_file.update({entry["code"]: entry for entry in dossier.catalog})
    for i, scene in enumerate(scenes, 1):
        entry = by_file.get(scene.archive_file or "")
        if entry and entry["code"].startswith("B"):
            subject = re.sub(r"\s*\(.*\)$", "", entry["article_title"])
            if not _tokenize(subject.split()[-1]) & _tokenize(scene.narration_text):
                problems.append(f"Escena {i}: la imagen {entry['code']} muestra {subject}, pero la frase no lo nombra. "
                                "Nómbralo o cambia el código.")
    used, needed = sum(bool(s.archive_file) for s in scenes), minimum_catalog(dossier.catalog, len(scenes), dossier.format)
    if used < needed:
        problems.append(f"Solo {used} escenas usan el material de archivo; deben ser al menos {needed}. Cuenta hechos que se "
                        "puedan enseñar con él.")
    return problems

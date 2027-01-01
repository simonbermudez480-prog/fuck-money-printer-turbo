"""Ideas de temas: parecidas a lo que mejor ha funcionado, sin repetir y con artículo y fotos comprobados."""
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

from src.config import CACHE_DIR, settings, thinking_for
from src.formats import FORMATS
from src.logger import logger
from src.research import Dossier, _article, _find_article, _own_files
from src.results import save
from src.script_generator import _cascade
from src.wiki_media import _TOPIC_PREFIX, fold_text, topic_matches

FILE = CACHE_DIR / "ideas.json"
ASKED, OFFERED = 14, 5
MIN_TEXT, MIN_PHOTOS = 4000, 3  # lo justo para un minuto con datos contrastados e imágenes reales
LONG = 2.6  # minutos: el video más visto del canal, sobre un inventor de pueblo, dura 2:38. Es una pista, no una prueba
# De la gente de un pueblo hay menos escrito y menos fotos libres. Con un artículo largo se cuenta igual: el de Zambrano salió casi sin ellas.
PEOPLE_TEXT, PEOPLE_TEXT_ALONE = 3000, 4500
STATES = ("Amazonas", "Anzoátegui", "Apure", "Aragua", "Barinas", "Bolívar", "Carabobo", "Cojedes", "Delta Amacuro", "Distrito Capital", "Falcón", "Guárico", "La Guaira", "Lara",
          "Mérida", "Miranda", "Monagas", "Nueva Esparta", "Portuguesa", "Sucre", "Táchira", "Trujillo", "Yaracuy", "Zulia")


class Idea(BaseModel):
    article: str = Field(description="Título exacto de su artículo en la Wikipedia en español")
    reason: str = Field(description="En qué se parece a uno de los cinco primeros videos de la lista, en 6 a 14 palabras")


class Ideas(BaseModel):
    ideas: List[Idea]


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def history(jobs_dir: Path) -> list[dict]:
    """Los videos del canal con sus resultados, del más visto al menos; los que aún no tienen cifras, al final."""
    rows = []
    for folder in jobs_dir.iterdir():
        script, report = _read(folder / "script.json"), _read(folder / "quality_report.json")
        topic = report.get("topic") or script.get("topic") or _read(folder / "request.json").get("topic")
        if not topic:
            continue
        figures = {name: info.get("metrics") or {} for name, info in _read(folder / "publication.json").get("platforms", {}).items()}
        seconds = (report.get("media_report") or {}).get("duration_s") or 0
        seen = [m["seconds"] for m in (figures.get("instagram"), figures.get("tiktok")) if m and m.get("seconds")]
        rows.append({"topic": topic, "article": script.get("reference_title") or "", "views": sum(m.get("views", 0) for m in figures.values()),
                     "shares": sum(m.get("shares", 0) for m in figures.values()), "duration": round(seconds),
                     "watched": round(100 * seen[0] / seconds) if seen and seconds else None,
                     "format": script.get("format") or _read(folder / "request.json").get("format") or "historia", "when": folder.name[-15:]})
    return sorted(rows, key=lambda r: -r["views"])


def _name(text: str) -> str:
    return " ".join(re.findall(r"\w+", fold_text(re.sub(r"\(.*?\)", "", _TOPIC_PREFIX.sub("", text)))))


def _told(title: str, done: list[dict]) -> bool:
    return any(_name(title) == _name(r["article"] or r["topic"]) or topic_matches(title, r["topic"]) for r in done)


def _material(title: str, letters: int = MIN_TEXT, least: int = MIN_PHOTOS) -> Optional[dict]:
    """Lo que hay para contar ese tema; None si no da para un video."""
    page = _article("es", title)
    text = page.get("extract", "").replace("​", "")
    photos = len(_own_files("es", page)) if len(text) >= letters else 0
    if photos < least:
        logger.info("Idea descartada: {} ({} letras, {} fotos).", title, len(text), photos)
        return None
    first = re.split(r"(?<=[a-záéíóúñ»)]{2}\.)\s", re.sub(r"\s*\([^()]*\)", "", text.strip().split("\n")[0]), maxsplit=1)[0]
    # «Rafael Rangel fue un científico venezolano…» → «Científico venezolano…»: el nombre ya encabeza la idea.
    first = re.sub(r"^.{2,90}?\b(?:fue|es|era|fueron|son)\s+(?:un[ao]?s?\s+|el\s+|l[ao]s?\s+)?", "", first, count=1)
    first = first[:1].upper() + first[1:]
    return {"article": page["title"], "about": first if len(first) <= 180 else first[:177].rsplit(" ", 1)[0] + "…", "photos": photos, "letters": len(text),
            "person": FORMATS["quien"].person(Dossier(title, text=text))}


def _ask(done: list[dict], avoid: list[str]) -> Ideas:
    from google import genai
    from google.genai import types

    table = "\n".join(f"- {r['topic']}: {r['views']} vistas, {r['watched'] or '¿?'} % visto, {r['shares']} compartidos, dura {r['duration']} s"
                      for r in done if r["views"]) or "(todavía no hay videos con resultados)"
    others = "; ".join(dict.fromkeys([r["topic"] for r in done if not r["views"]] + avoid)) or "ninguno"
    prompt = f"""Este canal publica documentales de uno a tres minutos en Instagram, TikTok y YouTube. Sus videos, del más visto al menos visto:
{table}

Propón {ASKED} temas nuevos para el mismo público, del más al menos prometedor. Dale a cada video el peso de sus vistas: si uno tiene muchas más que el resto, la mitad de las ideas se parecen a ese. Fíjate en qué comparten los más vistos y compartidos (el tipo de persona, de dónde sale, qué logró contra pronóstico) y busca historias con eso mismo: una persona, un invento o un suceso concretos, con un giro difícil de creer. Mezcla al menos tres tipos de tema, y no más de dos militares o políticos.
Cada tema necesita un artículo largo y con fotografías en la Wikipedia en español; escribe su título exacto. No propongas nada de la lista ni ya propuesto: {others}.
En 'reason' di en qué se parece a uno de los cinco primeros de la lista, sin prometer resultados ni usar adjetivos: «Un mecánico sin estudios que inventaba, como Luis Zambrano». No afirmes datos de los que no estés seguro."""

    def ask(model: str) -> Ideas:
        client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options={"timeout": settings.gemini_timeout_ms(model)})
        response = client.models.generate_content(model=model, contents=[prompt], config=types.GenerateContentConfig(
            temperature=0.9, response_mime_type="application/json", response_schema=Ideas, thinking_config=thinking_for(model)))
        return Ideas.model_validate_json(response.text or "")

    return _cascade(ask, "ideas de temas")


def add_idea(topic: str, reason: str) -> dict:
    """Guarda un tema pedido por el usuario o por su público, el primero de la lista."""
    material = _material(topic) or next((m for lang, page, _ in [_find_article(topic)] if lang == "es" and (m := _material(page.get("title", "")))), None)
    if not material:
        raise RuntimeError(f"«{topic}» no tiene un artículo con texto y fotos suficientes para un video.")
    saved = _read(FILE)
    idea = {**material, "topic": material["article"], "reason": reason[:200], "asked": True}
    ideas = [i for i in saved.get("ideas", []) if i["article"] != idea["article"]]
    save(FILE, {"at": saved.get("at") or datetime.now().isoformat(timespec="seconds"), "ideas": [idea, *ideas], "seen": [*saved.get("seen", []), idea["article"]][-120:]})
    logger.success("Idea guardada: {}", idea["article"])
    return idea


def _ask_people(state: str, done: list[dict], avoid: list[str]) -> Ideas:
    others = "; ".join(dict.fromkeys([r["topic"] for r in done] + avoid)) or "ninguno"
    from src.script_generator import _ask as ask_model

    return ask_model("personajes de un estado", f"""El video más visto de este canal, con mucha diferencia, trata de Luis Zambrano, un inventor sin estudios de un pueblo de Mérida (Venezuela). Muchos de los que comentaron lo habían conocido: «Yo lo conocí», «Era tío de mi amiga», «Nos enseñó su taller».

Propón {ASKED} personas con esa misma cercanía del estado {state}, de Venezuela: nacieron o trabajaron allí, ya fallecieron, vivieron buena parte del siglo XX y quien hoy tiene más de 40 años pudo tratarlas o verlas por la calle. Inventores, artesanos, médicos de pueblo, maestros, músicos y cantantes populares, curanderos, deportistas, fotógrafos, pintores, cronistas, cocineras, pioneros de un oficio.
1. Primero, las más queridas en su tierra y las que lograron algo contra pronóstico. Nada de presidentes, ministros ni militares de carrera.
2. Cada una necesita su artículo en la Wikipedia en español: escribe su título exacto.
3. En 'reason' di qué hizo, en 6 a 14 palabras, con sus tildes y sin adjetivos. No afirmes datos de los que no estés seguro.
4. No propongas a nadie de esta lista: {others}.""", Ideas)


def suggest_people(jobs_dir: Path, state: str) -> list[dict]:
    """Gente del siglo XX que en su tierra aún se recuerda. Se cuentan en videos más largos."""
    if state not in STATES:
        raise ValueError("Elige uno de los estados de Venezuela.")
    done, saved = history(jobs_dir), _read(FILE)
    seen = saved.get("seen", [])
    fresh = [i for i in _ask_people(state, done, seen).ideas if not _told(i.article, done) and _name(i.article) not in map(_name, seen)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        material = list(pool.map(lambda idea: _material(idea.article, PEOPLE_TEXT, 0), fresh))
    found = {m["article"]: {**m, "topic": m["article"], "reason": idea.reason, "state": state, "minutes": LONG} for idea, m in zip(fresh, material)
             if m and m["person"] and (m["photos"] or m["letters"] >= PEOPLE_TEXT_ALONE) and not _told(m["article"], done)}
    chosen = list(found.values())[:OFFERED]
    if not chosen:
        raise RuntimeError(f"En {state} no han salido personas con artículo suficiente. Prueba con otro estado o vuelve a intentarlo.")
    others = [i for i in saved.get("ideas", []) if i["article"] not in found]
    FILE.parent.mkdir(parents=True, exist_ok=True)
    save(FILE, {"at": datetime.now().isoformat(timespec="seconds"), "ideas": [*chosen, *others][:20], "seen": [*seen, *(i["article"] for i in chosen)][-200:]})
    logger.success("Personajes de {}: {}", state, "; ".join(i["article"] for i in chosen))
    return chosen


def suggest(jobs_dir: Path) -> list[dict]:
    """Busca temas nuevos, comprueba que haya material y los guarda para la aplicación."""
    done, saved = history(jobs_dir), _read(FILE)
    seen = saved.get("seen", [])
    fresh = [i for i in _ask(done, seen).ideas if not _told(i.article, done) and _name(i.article) not in map(_name, seen)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        material = list(pool.map(lambda idea: _material(idea.article), fresh))
    found = {m["article"]: {**m, "topic": m["article"], "reason": idea.reason} for idea, m in zip(fresh, material) if m and not _told(m["article"], done)}
    chosen = list(found.values())[:OFFERED]
    if not chosen:
        raise RuntimeError("Esta vez no han salido ideas nuevas con material suficiente. Vuelve a intentarlo.")
    FILE.parent.mkdir(parents=True, exist_ok=True)
    # Las que pidió el público y las de cada estado se conservan: las eligió el usuario.
    kept = [i for i in saved.get("ideas", []) if i.get("state") or i.get("asked")]
    save(FILE, {"at": datetime.now().isoformat(timespec="seconds"), "ideas": [*chosen, *kept][:20], "seen": [*seen, *(i["article"] for i in chosen)][-200:]})
    logger.success("Ideas nuevas: {}", "; ".join(i["article"] for i in chosen))
    return chosen

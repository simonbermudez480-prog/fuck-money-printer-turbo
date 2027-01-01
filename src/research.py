"""
Investigación previa al guion (FR-41): el artículo completo del tema y las fotografías libres que se pueden mostrar.
No usa el buscador de texto de Commons, que se satura con frecuencia; parte de artículos, enlaces y categorías.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import requests

from src.logger import logger
from src.wiki_media import (
    _TOPIC_PREFIX, WIKI_HEADERS, _is_candidate_filename, _query_imageinfo_batch, _strip_html, _wiki_article_file_titles,
    fold_text, topic_matches, usable_images,
)

MAX_TEXT = 14000
MAX_OWN, MAX_LINKED = 18, 40
# Con varios artículos, de cada uno hace falta menos: lo justo para dos escenas.
MIN_PLACE_TEXT, MAX_PLACE_TEXT, MAX_PLACE_PHOTOS = 700, 3500, 8
MAX_CATEGORY_LOOKUPS = 6
_APPENDICES = re.compile(
    r"\n==\s*(?:Véase también|Notas(?: y referencias)?|Referencias(?: y notas)?|Bibliografía|Enlaces externos|Fuentes|"
    r"See also|Notes|References|Bibliography|Further reading|External links|Sources)\s*==.*", re.S | re.I)
_NOT_A_SCENE = re.compile(
    r"col+agu?e?|montage|montaje|mosaic|logo|screenshot|armadura|barcode|flag|bandera|escudo|coat[ _]of|locator|"
    r"signature|firma|pdf|key_signature", re.I)


@dataclass
class Dossier:
    """Referencia de un tema. `topic` conserva la petición, corregida solo si tenía una errata."""
    topic: str
    title: str = ""
    lang: str = ""
    text: str = ""
    catalog: list[dict] = field(default_factory=list)
    outline: str = ""  # ángulo y escaleta que el guion debe seguir
    format: str = "historia"  # tipo de video (src/formats.py)
    plan: object = None  # escaleta con sus datos, en los tipos que la necesitan
    sources: list[str] = field(default_factory=list)  # artículos, si son varios


_HTTP = requests.Session()  # una investigación son unas veinte consultas: reutilizar la conexión ahorra la mitad del tiempo


def _api(site: str, **params) -> dict | list:
    """Consulta a MediaWiki. Sin red o saturado devuelve {}: la investigación mejora el guion, no lo condiciona."""
    host = f"{site}.wikipedia.org" if len(site) == 2 else f"{site}.org"
    try:
        response = _HTTP.get(f"https://{host}/w/api.php", params={"action": "query", "format": "json", **params},
                                headers=WIKI_HEADERS, timeout=12)
        response.raise_for_status()
        return response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.debug("Consulta a {} sin respuesta: {}", site, exc)
        return {}


def _pages(data: dict | list) -> list[dict]:
    return list(data.get("query", {}).get("pages", {}).values()) if isinstance(data, dict) else []


def _distance(a: str, b: str) -> int:
    """Letras que hay que cambiar para pasar de una palabra a la otra."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (x != y))
    return row[-1]


def _same_name(asked: str, title: str) -> bool:
    """Erratas mínimas del mismo nombre. «Pérez» y «Hernández», o «Peres» y «Paredes», son personas distintas."""
    a, b = re.findall(r"\w+", fold_text(asked)), re.findall(r"\w+", fold_text(title))
    return len(a) == len(b) >= 2 and sum(map(_distance, a, b)) <= 2


def _article(lang: str, title: str) -> dict:
    """Artículo exacto, siguiendo redirecciones; vacío si no existe o es una página de desambiguación."""
    for page in _pages(_api(lang, titles=title, redirects=1, prop="extracts|pageprops|langlinks", explaintext=1,
                            exsectionformat="wiki", ppprop="disambiguation|wikibase_item", lllang="en" if lang == "es" else "es")):
        if page.get("extract") and "disambiguation" not in page.get("pageprops", {}):
            return page
    return {}


def _find_article(subject: str) -> tuple[str, dict, bool]:
    """(idioma, artículo, errata corregida) por título, sugerencias y, en último lugar, texto completo."""
    for lang in ("es", "en"):
        page = _article(lang, subject)
        if page and topic_matches(subject, page["title"]):
            return lang, page, False
    typo = None
    for lang in ("es", "en"):
        suggested = _api(lang, action="opensearch", search=subject, limit=5, profile="fuzzy", redirects="resolve")
        titles = suggested[1] if isinstance(suggested, list) and len(suggested) > 1 else []
        found = _api(lang, list="search", srsearch=subject, srlimit=3)
        titles = [*titles, *(hit["title"] for hit in (found.get("query", {}).get("search", []) if isinstance(found, dict) else []))]
        matching = list(dict.fromkeys(t for t in titles if topic_matches(subject, t)))[:5]
        if len(matching) > 1:
            # «Batalla de Carabobo» son dos artículos: el que la gente busca es la de 1821.
            visits = {p["title"]: sum(v or 0 for v in (p.get("pageviews") or {}).values())
                      for p in _pages(_api(lang, titles="|".join(matching), prop="pageviews", pvipdays=30))}
            matching.sort(key=lambda t: -visits.get(t, 0))
        for title in matching:
            if (page := _article(lang, title)) and topic_matches(subject, page["extract"]):
                return lang, page, False
        typo = typo or next(((lang, t) for t in titles if _same_name(subject, t)), None)
    if typo and (page := _article(*typo)):
        return typo[0], page, True
    return "", {}, False


def names_for(subject: str) -> list[str]:
    """«El Vasa, el barco que se hundió al salir del puerto» se busca como «El Vasa» y «Vasa» antes que con el subtítulo entero."""
    head = re.split(r"\s*[,:;]\s+|\s[–—-]\s", subject, maxsplit=1)[0].strip()
    return list(dict.fromkeys(filter(None, (head, re.sub(r"^(?:el|la|los|las)\s+", "", head, flags=re.I), subject))))


def _body(extract: str) -> str:
    """Cuerpo del artículo, sin apéndices ni marcas, hasta el último párrafo que cabe."""
    text = _APPENDICES.sub("", "\n" + extract)
    text = re.sub(r"\[(?:cita requerida|citation needed|\d+)\]|[\u200b\ufeff]", "", text, flags=re.I)
    text = re.sub(r"^=+\s*(.*?)\s*=+$", r"[\1]", text, flags=re.M)
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT].rsplit("\n", 1)[0]


def _first_mention(title: str, text: str) -> int:
    """
    Posición en el relato, o -1. Los enlaces de plantillas no aparecen en el texto; los conceptos de una sola
    palabra («asma», «cónsul») van en minúscula y su foto genérica no ilustra nada concreto.
    """
    name = re.sub(r"\s*\(.*\)$", "", title)
    if len(name.split()) == 1:
        match = re.search(rf"(?<=[a-záéíóúñü,;(«\"] ){re.escape(name)}\b|(?<=[(«\"]){re.escape(name)}\b", text)
        return match.start() if match else -1
    return fold_text(text).find(fold_text(name))


def _own_files(lang: str, page: dict) -> list[str]:
    """Fotografías del propio artículo, en los dos idiomas, y de su categoría de Commons."""
    other = next((link.get("*", "") for link in page.get("langlinks", [])), "")
    files = [name for name, _ in _wiki_article_file_titles(lang, page["title"])]
    if other:
        files += [name for name, _ in _wiki_article_file_titles("en" if lang == "es" else "es", other)]
    for category in dict.fromkeys(filter(None, [page["title"], other])):
        members = _api("commons.wikimedia", list="categorymembers", cmtitle=f"Category:{category}", cmtype="file", cmlimit=60)
        files += [m["title"] for m in (members.get("query", {}).get("categorymembers", []) if isinstance(members, dict) else [])]
    unique = {}
    for name in files:
        plain = re.sub(r"^(?:File|Archivo|Image):", "", name).replace("_", " ")
        if _is_candidate_filename(name) and not _NOT_A_SCENE.search(plain):
            unique.setdefault(plain.casefold(), f"File:{plain}")
    return list(unique.values())


def _file_key(name: str) -> str:
    return re.sub(r"^\w+:", "", name).replace("_", " ").casefold()


def _describe(lang: str, files: list[str], width: int) -> dict[str, dict]:
    """Metadatos de los archivos con licencia y resolución utilizables, por nombre."""
    usable = {}
    for i in range(0, len(files), 20):
        for meta in _query_imageinfo_batch(lang, tuple(files[i:i + 20]), width):
            usable[_file_key(meta["title"])] = meta
    return usable


def _lead_images(lang: str, pages: list[dict], width: int) -> dict[str, dict]:
    """Imagen principal utilizable de cada artículo, por título."""
    images = {p["title"]: f"File:{p['pageimage']}".replace("_", " ") for p in pages
              if _is_candidate_filename(p.get("pageimage", "")) and not _NOT_A_SCENE.search(p["pageimage"])}
    usable = _describe(lang, list(dict.fromkeys(images.values())), width)
    return {title: usable[_file_key(name)] for title, name in images.items() if _file_key(name) in usable}


def _category_photo(name: str, width: int) -> dict:
    """Foto de la categoría de Commons cuyo nombre identifica a la persona, el lugar o la obra."""
    pages = _pages(_api("commons.wikimedia", generator="categorymembers", gcmtitle=f"Category:{name}", gcmtype="file",
                        gcmlimit=50, prop="imageinfo", iiprop="url|mime|size|extmetadata", iiurlwidth=width,
                        iiextmetadatafilter="LicenseShortName|Artist|LicenseUrl|AttributionRequired|ImageDescription|DateTimeOriginal"))
    named = [p for p in pages if fold_text(name) in fold_text(p.get("title", "")).replace("_", " ")
             and _is_candidate_filename(p["title"]) and not _NOT_A_SCENE.search(p["title"])]
    return next(iter(usable_images(named)), {})


_JOB = re.compile(r"\b(?:fue|es|era)\s+una?\s+(.{4,90}?)(?=[.,;:(\[]|\s+(?:que|cuy[oa]s?|consider\w+|miembro|conocid[oa]|natural\w+|nacional\w+|nacid[oa])\b)")
_LIFE = re.compile(r"\([^)]*(?:\d{1,2} de [a-z]+ de \d{4}|\d{4}[^)]*\d{4})")  # nació y murió: es una persona, no un edificio


def _known_for(lang: str, people: dict[str, str]) -> dict[str, str]:
    """
    Por qué se conoce a cada persona, cuando su descripción corta no aparece en la presentación de su artículo:
    la de Charles Richet, fisiólogo y premio Nobel, es «escritor francés».
    """
    if lang != "es":
        return {}
    names, better = [name for name, about in people.items() if about], {}
    for i in range(0, len(names), 20):
        for page in _pages(_api(lang, titles="|".join(names[i:i + 20]), prop="extracts", exintro=1, explaintext=1, exlimit=20)):
            intro = " ".join(page.get("extract", "").replace("\u200b", "").split())[:700]
            words = re.findall(r"[a-z]{5,}", fold_text(people.get(page["title"], "")))
            job = _JOB.search(intro)
            # La última palabra es la nacionalidad: coincide aunque el oficio esté mal.
            if words and job and _LIFE.search(intro) and not any(w in fold_text(intro) for w in words[:-1] or words):
                better[page["title"]] = job[1].strip()
    return better


def _linked_images(lang: str, title: str, text: str, width: int) -> list[tuple[dict, str, str]]:
    """(imagen, artículo, descripción) de las personas, lugares y obras que el relato nombra, por orden de aparición."""
    pages, cont = [], {}
    for _ in range(6):
        data = _api(lang, generator="links", titles=title, redirects=1, gplnamespace=0, gpllimit=50,
                    prop="pageimages|description", piprop="name", pilicense="free", pilimit=50, **cont)
        pages += [p for p in _pages(data) if _first_mention(p["title"], text) >= 0]
        cont = data.get("continue") if isinstance(data, dict) else None
        if not cont:
            break
    images = _lead_images(lang, pages, width)
    missing = [p["title"] for p in pages if p["title"] not in images]
    if lang == "es" and missing:
        # El artículo en inglés suele tener otra foto, o la misma con más resolución.
        translated = {p["langlinks"][0]["*"]: p["title"] for p in _pages(_api(
            lang, titles="|".join(missing[:50]), prop="langlinks", lllang="en", lllimit=50)) if p.get("langlinks")}
        if translated:
            english = _pages(_api("en", titles="|".join(translated), prop="pageimages", piprop="name", pilicense="free",
                                  pilimit=50))
            images.update({translated[t]: meta for t, meta in _lead_images("en", english, width).items() if t in translated})
    folded = fold_text(text)
    missing = sorted((t for t in missing if t not in images and len(t.split()) > 1), key=lambda t: -folded.count(fold_text(t)))
    for name in missing[:MAX_CATEGORY_LOOKUPS]:
        if photo := _category_photo(name, width):
            images[name] = photo
    about = {p["title"]: p.get("description", "") for p in pages if p["title"] in images}
    about.update(_known_for(lang, about))
    found = [(images[name], name, what) for name, what in about.items()]
    return sorted(found, key=lambda entry: _first_mention(entry[1], text))


def _entry(code: str, meta: dict, article: str, about: str, lang: str) -> dict:
    """Ficha de una imagen del catálogo, con el rótulo que lee el guionista."""
    name = re.sub(r"^\w+:|\.\w+$", "", meta["title"]).replace("_", " ").strip()
    detail = _strip_html(meta.get("description", ""))[:140]
    label = f"{article}, {about}".rstrip(", ") + f" [{name[:80]}]" if code[0] == "B" else f"{name}. {detail}".rstrip(". ")
    year = re.search(r"\b(?:1[4-9]\d\d|20\d\d)\b", meta.get("date", ""))
    return {**meta, "code": code, "label": label, "year": year[0] if year else "", "article_title": article, "article_lang": lang}


def gather(titles: list[str], width: int = 2400) -> list[Dossier]:
    """Varios artículos, cada uno con su texto y sus fotos. Deja fuera los que no existen o no dan para contarlos y enseñarlos."""
    def read(title: str) -> Dossier | None:
        page = _article("es", title)
        text = _body(page["extract"]) if page else ""
        if len(text) < MIN_PLACE_TEXT:
            return None
        files = _own_files("es", page)[:MAX_PLACE_PHOTOS * 2]
        usable = _describe("es", files, width)
        photos = [usable[_file_key(name)] for name in files if _file_key(name) in usable][:MAX_PLACE_PHOTOS]
        if not photos:
            return None
        short = text if len(text) <= MAX_PLACE_TEXT else text[:MAX_PLACE_TEXT].rsplit(".", 1)[0] + "."
        return Dossier(page["title"], page["title"], "es", short, [_entry(f"A{n}", meta, page["title"], "", "es") for n, meta in enumerate(photos, 1)])

    with ThreadPoolExecutor(max_workers=4) as pool:
        found = [d for d in pool.map(read, titles) if d]
    unique = list({d.title: d for d in found}.values())
    logger.info("Artículos con material: {} de {} ({}).", len(unique), len(titles), "; ".join(d.title for d in unique))
    return unique


def combine(topic: str, found: list[Dossier], format: str) -> Dossier:
    """Una sola referencia con un artículo por puesto, del último al primero. Cada foto recuerda de qué puesto es."""
    catalog, total = [], len(found)
    for i, d in enumerate(found):
        for entry in d.catalog:
            catalog.append({**entry, "code": f"A{len(catalog) + 1}", "item": total - i, "label": f"[{d.title}] {entry['label']}"})
    text = "\n\n".join(f"=== PUESTO {total - i}: {d.title} ===\n{d.text}" for i, d in enumerate(found))
    return Dossier(topic, topic, "es", text, catalog, format=format, sources=[d.title for d in found])


def research_topic(topic: str, width: int = 2400) -> Dossier:
    """Busca el artículo del tema, corrige una errata evidente y reúne el catálogo de imágenes disponibles."""
    subject = _TOPIC_PREFIX.sub("", topic.strip())
    for name in names_for(subject):
        lang, page, corrected = _find_article(name)
        if page:
            break
    else:
        return Dossier(topic)
    title = page["title"]
    if corrected:
        fixed = topic.replace(name, title, 1)
        logger.warning("Tema interpretado como «{}» (se pidió «{}»).", fixed, topic)
        topic = fixed
    text = _body(page["extract"])

    files = _own_files(lang, page)
    usable = _describe(lang, files, width)
    own = [(usable[_file_key(name)], title, "") for name in files if _file_key(name) in usable]
    seen = {_file_key(meta["title"]) for meta, _, _ in own}
    linked = []
    for entry in _linked_images(lang, title, text, width):
        if (key := _file_key(entry[0]["title"])) not in seen:
            seen.add(key)
            linked.append(entry)
    catalog = []
    for prefix, entries in (("A", own[:MAX_OWN]), ("B", linked[:MAX_LINKED])):
        catalog += [_entry(f"{prefix}{n}", meta, article, about, lang) for n, (meta, article, about) in enumerate(entries, 1)]
    logger.info("Referencia «{}» ({}): {} caracteres, {} imágenes propias y {} de personas, lugares u obras enlazados.",
                title, lang, len(text), sum(e["code"][0] == "A" for e in catalog), sum(e["code"][0] == "B" for e in catalog))
    return Dossier(topic, title, lang, text, catalog)

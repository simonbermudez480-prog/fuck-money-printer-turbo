"""
Extractor de contexto factual e imágenes reales curadas desde Wikipedia (ES y EN)
y Wikimedia Commons, con filtrado estricto de licencias libres y resolución mínima.
"""
import re
import unicodedata
from functools import lru_cache
from typing import Dict, List, Optional

import requests

WIKI_HEADERS = {
    "User-Agent": (
        "VideosEducativosBot/2.0 "
        "(https://github.com/simonbermudez480-prog/fuck-money-printer-turbo; educational documentary)"
    )
}

_BLOCKED_LICENSE = re.compile(
    r"\b(NC|ND)\b|non-?commercial|no derivatives|non-?free|fair\s*use|all\s*rights\s*reserved|copyrighted",
    re.IGNORECASE,
)
_BAD_TITLE_RE = re.compile(
    r"(?:^|[:/_\s-])("
    r"icon|logo|commons-logo|wiki|ambox|stub|symbol|pictogram|edit-clear|"
    r"question_book|nuvola|crystal_clear|padlock|disambig|increase|decrease|steady|"
    r"replace_this_image|folder_hexagonal|gnome-|gtk-|kde-|emblem-"
    r")",
    re.IGNORECASE,
)
# Gráficos científicos: el revisor los aprobaba por «relacionados», pero en un video vertical ni se leen ni enseñan nada.
_GRAPHIC_RE = re.compile(r"\bclim(?:atolog\w*)?\b|\bhistogram|\bscatter ?plot|\bdiagram|\bheat ?map|\bball.and.stick|\bmol[eé]cul|\b3d\b|\bflow ?chart|\binfogra", re.I)
_ALLOWED_EXT_RE = re.compile(r"\.(jpe?g|png)$", re.IGNORECASE)
_STOPWORDS = {
    "los", "las", "una", "uno", "unos", "unas", "para", "por", "con", "sin",
    "sobre", "entre", "hacia", "desde", "como", "pero", "que", "del", "sus",
    "este", "esta", "estos", "estas", "fue", "eran", "son", "ser", "esta",
    "the", "and", "for", "with", "from", "that", "this", "into", "over",
    "portrait", "photo", "image", "file", "painting", "historical", "century",
}


def _strip_html(value: str) -> str:
    value = re.sub(r'<span style="display: ?none;?">.*?</span>', "", value or "")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", value)).strip()


def fold_text(text: str) -> str:
    """Minúsculas sin tildes, para comparar textos escritos de distinta forma."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _tokenize(text: str) -> set[str]:
    return {
        tok for tok in re.findall(r"[a-z0-9]{3,}", fold_text(text))
        if tok not in _STOPWORDS
    }


@lru_cache(maxsize=128)
def _wiki_search_titles(lang: str, query: str, limit: int = 2) -> tuple[str, ...]:
    if not query or not query.strip():
        return ()
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "list": "search",
        "srsearch": query.strip(),
        "srlimit": limit,
        "format": "json",
    }
    try:
        resp = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=8)
        if resp.status_code != 200:
            return ()
        hits = resp.json().get("query", {}).get("search", [])
        return tuple(h["title"] for h in hits if h.get("title"))
    except Exception:
        return ()


@lru_cache(maxsize=64)
def _wiki_extract(lang: str, title: str, max_chars: int = 1200) -> str:
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "titles": title,
        "prop": "extracts",
        "exintro": "1",
        "explaintext": "1",
        "redirects": "1",
        "format": "json",
    }
    try:
        resp = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=8)
        if resp.status_code != 200:
            return ""
        pages = resp.json().get("query", {}).get("pages", {}).values()
        for page in pages:
            text = (page.get("extract") or "").strip()
            if text:
                if len(text) <= max_chars:
                    return text
                clipped = text[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:")
                return clipped + "..."
    except Exception:
        pass
    return ""


_TOPIC_PREFIX = re.compile(
    r"^(?:(?:la |el )?(?:historia|vida|biografía|misterio) de(?:l)?\s+)?"
    r"(?:(?:doctor|doctora|dr\.?|dra\.?|general|presidente)\s+)?", re.I,
)
_EVENT_WORDS = {
    "guerra", "batalla", "revolucion", "caida", "explosion", "desastre", "accidente",
    "independencia", "golpe", "crisis", "hundimiento", "invasion", "historia", "vida", "origen",
}


def gives_away(secret: str, text: str, loose: bool = False) -> bool:
    """
    ¿El texto dice ese nombre? Un nombre de pila suelto («San Luis») no delata a nadie: cuenta el resto.
    'loose' lo busca también dentro de otras palabras, como en «LuisZambrano1950.jpg».
    """
    words = [w for w in re.findall(r"\w+", secret or "") if _tokenize(w)]
    telling, said, plain = words[1:] or words, _tokenize(text), fold_text(text)
    return any(_tokenize(w) <= said or loose and len(w) >= 5 and fold_text(w) in plain for w in telling)


def topic_matches(topic: str, text: str) -> bool:
    """En biografías cotejar el apellido; en sucesos no exigir la misma redacción."""
    subject = _TOPIC_PREFIX.sub("", (topic or "").strip())
    head = re.split(r"[:(,]| [–—-] |\s+en\s+", subject, maxsplit=1, flags=re.I)[0].strip()
    words = [w for w in re.findall(r"[^\W\d_]+", head) if _tokenize(w)]
    head_tokens = {t for t in _tokenize(head) if not t.isdigit()}
    if (2 <= len(words) <= 5 and not head_tokens & _EVENT_WORDS
            and (len(words) == 2 or all(w[0].isupper() for w in words)
                 or (len(words) == 3 and head.islower()))):
        # No basta «José Gregorio» si el tema era «José Gregorio Hernández».
        return (_tokenize(words[0]) | _tokenize(words[-1])) <= _tokenize(text)

    tokens = {t for t in _tokenize(subject) if not t.isdigit()}
    if not tokens:
        return bool(_tokenize(subject) & _tokenize(text))
    # Un título editorial largo puede identificar el suceso solo entre paréntesis.
    anchors = (head_tokens if len(head.split()) <= 6 else tokens) - _EVENT_WORDS
    anchors = anchors or (tokens - _EVENT_WORDS) or tokens
    matched = _tokenize(text) & anchors
    return len(matched) >= min(2, len(anchors))


def fetch_wikipedia_context(topic: str, max_chars: int = 1200) -> str:
    """
    Obtiene un resumen introductorio factual de Wikipedia (ES primero, fallback EN)
    para anclar fechas, nombres propios y lugares reales del guion.
    """
    cleaned = _TOPIC_PREFIX.sub("", (topic or "").strip())
    for q in dict.fromkeys(filter(None, [cleaned, topic])):
        for lang in ("es", "en"):
            for title in _wiki_search_titles(lang, q, limit=3):
                if not topic_matches(cleaned, title):
                    continue
                extract = _wiki_extract(lang, title, max_chars=max_chars)
                if len(extract) > 80 and topic_matches(cleaned, extract):
                    return f"[{lang.upper()} Wikipedia — {title}]: {extract}"
    return ""


@lru_cache(maxsize=128)
def _wiki_article_file_titles(lang: str, article_title: str) -> tuple[tuple[str, bool], ...]:
    """Retorna tuplas (File:..., is_pageimage) de un artículo de Wikipedia."""
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "titles": article_title,
        "prop": "images|pageimages",
        "imlimit": 30,
        "piprop": "name",
        "redirects": "1",
        "format": "json",
    }
    try:
        resp = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=10)
        if resp.status_code != 200:
            return ()
        pages = resp.json().get("query", {}).get("pages", {}).values()
    except Exception:
        return ()

    collected: List[tuple[str, bool]] = []
    seen: set[str] = set()
    for page in pages:
        main_img = page.get("pageimage")
        if main_img:
            norm = f"File:{main_img}" if not str(main_img).startswith("File:") else str(main_img)
            if _is_candidate_filename(norm) and norm not in seen:
                seen.add(norm)
                collected.append((norm, True))
        for im in page.get("images", []):
            title = im.get("title") or ""
            if _is_candidate_filename(title) and title not in seen:
                seen.add(title)
                collected.append((title, False))
    return tuple(collected)


def _is_candidate_filename(title: str) -> bool:
    if not title or not _ALLOWED_EXT_RE.search(title):
        return False
    if _BAD_TITLE_RE.search(title):
        return False
    return True


@lru_cache(maxsize=256)
def _query_imageinfo_batch(lang: str, titles_key: tuple[str, ...], target_width: int) -> tuple[dict, ...]:
    """Consulta metadatos, resolución y licencias en lotes de hasta 20 títulos."""
    if not titles_key:
        return ()
    url = f"https://{lang}.wikipedia.org/w/api.php"
    params = {
        "action": "query",
        "titles": "|".join(titles_key),
        "prop": "imageinfo",
        "iiprop": "url|mime|size|extmetadata",
        "iiurlwidth": target_width,
        "iiextmetadatafilter": "LicenseShortName|Artist|LicenseUrl|AttributionRequired|ImageDescription|DateTimeOriginal",
        "format": "json",
    }
    try:
        resp = requests.get(url, params=params, headers=WIKI_HEADERS, timeout=12)
        if resp.status_code != 200:
            return ()
        pages = resp.json().get("query", {}).get("pages", {}).values()
    except Exception:
        return ()
    return usable_images(pages)


def usable_images(pages) -> tuple[dict, ...]:
    """Páginas de archivo de la API -> metadatos, descartando licencias, formatos y resoluciones no utilizables."""
    results: List[dict] = []
    for page in pages:
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        mime = info.get("mime", "")
        width = int(info.get("width") or 0)
        height = int(info.get("height") or 0)
        img_url = info.get("thumburl") or info.get("url")
        if not img_url or mime not in ("image/jpeg", "image/png"):
            continue
        if width < 450 or height < 350:
            continue
        md = info.get("extmetadata", {})
        license_name = _strip_html(md.get("LicenseShortName", {}).get("value", ""))
        if not license_name or _BLOCKED_LICENSE.search(license_name):
            continue
        desc = _strip_html(md.get("ImageDescription", {}).get("value", ""))[:250]
        if _GRAPHIC_RE.search(f"{page.get('title', '')} {desc}"):
            continue
        results.append({
            "url": img_url,
            "title": page.get("title", ""),
            "page_url": info.get("descriptionurl", ""),
            "author": _strip_html(md.get("Artist", {}).get("value", "")) or "Autor desconocido",
            "license": license_name,
            "license_url": md.get("LicenseUrl", {}).get("value", ""),
            "attribution_required": md.get("AttributionRequired", {}).get("value", "true") != "false",
            "width": width,
            "height": height,
            "description": desc,
            "date": _strip_html(md.get("DateTimeOriginal", {}).get("value", ""))[:40],
        })
    return tuple(results)


def fetch_wikipedia_article_images(search_terms: list[str], target_width: int = 1080) -> list[dict]:
    """
    Extrae imágenes curadas y con licencia libre desde los artículos de Wikipedia (ES y EN)
    correspondientes a los términos proporcionados.
    """
    clean_terms = [t.strip() for t in (search_terms or []) if t and t.strip()][:4]
    if not clean_terms:
        return []

    pool: List[dict] = []
    seen_urls: set[str] = set()
    seen_filenames: set[str] = set()

    for lang in ("es", "en"):
        article_titles: List[str] = []
        for term in clean_terms:
            for t in _wiki_search_titles(lang, term, limit=2):
                if t not in article_titles:
                    article_titles.append(t)

        pageimage_titles: set[str] = set()
        file_titles: List[str] = []
        for art in article_titles[:5]:
            for ftitle, is_pi in _wiki_article_file_titles(lang, art):
                if is_pi:
                    pageimage_titles.add(ftitle)
                if ftitle not in file_titles:
                    file_titles.append(ftitle)

        for i in range(0, min(len(file_titles), 40), 20):
            batch = tuple(file_titles[i : i + 20])
            for item in _query_imageinfo_batch(lang, batch, target_width):
                url = item["url"]
                canon = re.sub(r"^(?:File|Archivo):", "", item.get("title", ""), flags=re.IGNORECASE).strip().lower()
                if url in seen_urls or (canon and canon in seen_filenames):
                    continue
                seen_urls.add(url)
                if canon:
                    seen_filenames.add(canon)
                enriched = dict(item)
                enriched["is_pageimage"] = item["title"] in pageimage_titles
                pool.append(enriched)

    return pool


_VISUAL_FILLER = {
    "archivo", "retrato", "historia", "history", "historico", "historica", "antiguo", "vintage",
    "old", "lighting", "light", "dark", "dramatic", "close", "macro", "detail", "jpg", "jpeg", "png",
}


def scene_article_leads(queries: list[str], target_width: int) -> list[dict]:
    """Solo la imagen principal de artículos exactos; no atribuir el tema a toda la galería."""
    terms = {}
    for query in queries:
        title = re.sub(r"\s+(?:research|vintage|history)$", "", query.strip(), flags=re.I)
        if title and not re.search(r"[:|#\[\]{}]", title):
            terms.setdefault(title.casefold(), (title[:1].upper() + title[1:], query))
    leads = {}
    titles = [t for t, _ in terms.values()]
    for lang in ("es", "en"):
        for i in range(0, len(titles), 40):
            params = dict(action="query", prop="pageimages", piprop="name", pilicense="free",
                          titles="|".join(titles[i:i + 40]), format="json", pilimit=40, redirects=1)
            try:
                response = requests.get(f"https://{lang}.wikipedia.org/w/api.php", params=params,
                                        headers=WIKI_HEADERS, timeout=10)
                response.raise_for_status()
                data = response.json().get("query", {})
            except (requests.RequestException, ValueError):
                continue
            files = {}
            for page in data.get("pages", {}).values():
                title = page.get("title", "")
                original = next((r["from"] for r in data.get("redirects", []) if r["to"] == title), title)
                filename = (page.get("pageimage") or "").replace("_", " ")
                if (original.casefold() in terms and _search_words(original) == _search_words(title)
                        and _is_candidate_filename(filename)):
                    files[filename] = (title, terms[original.casefold()][1])
            if not files:
                continue
            for item in _query_imageinfo_batch(lang, tuple(f"File:{name}" for name in files), target_width):
                name = item["title"].split(":", 1)[-1].replace("_", " ")
                if name in files:
                    article, query = files[name]
                    leads[query, name] = dict(item, article_query=query, article_title=article, article_lang=lang)
    return list(leads.values())


_WEAK_MATCH = {"university", "universidad", "institute", "instituto", "national", "nacional",
               "museum", "museo", "ministerio", "government", "sample", "laboratory", "center", "centro"}
_JURISDICTIONS = {"argentina", "bolivia", "brasil", "chile", "colombia", "cuba", "ecuador", "espana",
                  "guatemala", "honduras", "mexico", "nicaragua", "panama", "paraguay", "peru", "uruguay", "venezuela"}


def _search_words(text: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return [w for w in re.findall(r"[a-z0-9]{3,}", plain) if w not in _STOPWORDS and w not in _VISUAL_FILLER]


def subject_conflict(title: str, description: str, narration: str, queries: list[str], keywords: str) -> str:
    """Una palabra compartida no demuestra que sea el mismo objeto o institución."""
    wanted = _tokenize(" ".join([narration, *queries, keywords]))
    knots = {"knot", "knots", "nudo", "nudos", "lanyard", "rope", "cuerda", "cordon"}
    if (wanted & {"bisturi", "cuchilla", "scalpel", "blade", "knife", "diamante", "diamond"}
            and not wanted & knots and _tokenize(f"{title} {description}") & {"knot", "knots", "nudo", "nudos", "lanyard"}):
        return "El archivo identifica un nudo o cordón, no una cuchilla"

    if _tokenize(title) & {"ministerio", "ministry"}:
        countries = wanted & _JURISDICTIONS
        if countries and countries.isdisjoint(_tokenize(f"{title} {description}")):
            return "La ficha del ministerio no acredita el país de la escena"

    university = r"\b(?:university of|universidad de)\s+(?:(?:the|la|los|las)\s+)?([^\W\d_]{3,})"
    expected = re.findall(university, narration, re.I)
    actual = re.search(university, title.replace("_", " "), re.I)
    if actual and expected and _tokenize(actual[1]).isdisjoint(_tokenize(" ".join(expected))):
        return "El nombre de la universidad no coincide con la narración"
    return ""


def _pairs(words: list[str]) -> set[tuple[str, str]]:
    return set(zip(words, words[1:]))


_VENUES = {"teatro", "theatre", "theater", "teather", "auditorio", "auditorium"}
_SIGNATURES = {"signature", "firma", "autograph", "autografo"}
_TRIBUTES = {"bust", "busto", "estatua", "statue", "monumento", "monument", "memorial", "plaque", "placa"}
_LEGACY = {"legado", "homenaje", "conmemoracion", "legacy", "tribute"}
_CHILDHOOD = {"infancia", "ninez", "nacimiento", "childhood", "birth"}


def biography_category(subject: str, narration: str, queries: list[str], titles: list[str]) -> str:
    """No ampliar el tema a todas las escenas: solo retratos o un legado con nombre explícito."""
    if subject:
        return subject.strip()
    if _tokenize(narration) & _LEGACY:
        for title in titles:
            words = _search_words(title)
            if len(words) >= 2 and any(set(words) <= _tokenize(q) for q in queries):
                return title.strip()
    return ""


def documentary_evidence(title: str, caption: str, narration: str, queries: list[str], subject: str) -> str:
    """Devuelve la consulta respaldada por la ficha, nunca por la estética del prompt."""
    name = _search_words(title)
    description = _search_words(caption)
    person = _search_words(subject)
    spoken = set(_search_words(narration))
    buildings = {"escuela", "school", "educativa", "colegio", "airport", "aeropuerto"}
    requested = spoken | _tokenize(" ".join(queries))
    # La sala o el espectáculo pueden llevar el nombre de la persona sin mostrarla.
    if set(name) & _VENUES and not requested & _VENUES:
        return ""
    if person and set(name) & _SIGNATURES and not spoken & _SIGNATURES:
        return ""
    if set(name) & buildings and not requested & buildings:
        return ""
    if set(name) & {"building", "edificio"} and not requested & {
            "building", "edificio", "campus", "universidad", "university", "instituto", "institute"}:
        return ""
    if person:
        # Una escuela bautizada en honor del protagonista no es un retrato.
        if set(name) & buildings:
            return ""
        if any(person[-1] in field and len(set(person) & set(field)) >= min(2, len(person))
               for field in (name, description)):
            if person[-1] not in name and re.search(
                    r"\b(successor of|predecessor of|named after|sucesor de|en honor a)\b", caption, re.I):
                return ""
            return subject

    programs = {"apollo", "gemini", "artemis", "mercury", "soyuz", "sputnik"}
    mission = programs & _tokenize(" ".join(queries))
    if mission and "nasa" in _tokenize(" ".join(queries)) and not mission.intersection(name + description):
        return ""
    for query in queries:
        year = re.search(r"\b(?:1\d{3}|20\d{2})\b", query)
        terms = [t for t in _search_words(query) if not t.isdigit() and not re.fullmatch(r"\d{4}s", t)
                 and t not in {"winter", "summer", "interior", "exterior"}]
        if not terms or (set(terms) <= _JURISDICTIONS and not spoken.intersection(terms)):
            continue
        # Sin retrato: lugar narrado, vista fechada o lámina técnica identificada.
        if person and not (set(terms) - set(person) - _WEAK_MATCH) & spoken:
            dated_view = (year and year[0] in name and len(terms) == 1 and terms[0] in name
                          and not set(name) & {"boletin", "newspaper", "bulletin", "revista", "journal"})
            plate = set(description + name) & {"diagram", "diagrama", "schematic", "esquema", "map", "mapa"}
            if not (dated_view or plate):
                continue
        for field in (name, description):
            hits = set(terms).intersection(field)
            if not hits - _WEAK_MATCH:
                continue
            if len(terms) == 1 and year and year[0] not in field and any(
                    re.fullmatch(r"(?:1\d{3}|20\d{2})", word) for word in field):
                continue
            if person and len(terms) > 1 and tuple(terms[:2]) not in _pairs(field):
                continue
            # El instrumento aislado no acredita una escena de laboratorio.
            if (query != queries[0] and len(hits) < 3 and set(terms) & {"lab", "laboratory", "laboratorio"}
                    and not hits & {"lab", "laboratory", "laboratorio"}):
                continue
            # El pie puede mencionar el instrumento utilizado sin que este sea el sujeto.
            if field is description:
                if not set(terms).issubset(field) and len(hits) < 3:
                    continue
                if len(terms) > 1 and not _pairs(terms) & _pairs(field):
                    continue
            if (len(hits) >= 2 and len(hits) * 2 >= len(terms)
                    or len(terms) == 1 and terms[0] in hits):
                return query
    return ""


def rank_wiki_images_for_scene(
    pool: list[dict],
    scene_narration: str,
    archive_queries: Optional[list[str]],
    keywords: str,
    scene_id: int,
) -> list[dict]:
    """
    Ordena el pool de imágenes de Wikipedia según su afinidad léxica con la escena,
    usando rotación por scene_id como desempate para evitar colisiones entre escenas.
    """
    if not pool:
        return []

    queries = archive_queries or []
    phrases = [_search_words(q) for q in [*queries, keywords, scene_narration]]
    standalone = {words[0] for words in phrases[:-1] if len(words) == 1}
    pairs = set().union(*(_pairs(words) for words in phrases))
    targets = set().union(*phrases)
    search = set().union(*phrases[:-1])
    childhood = bool(search & _CHILDHOOD)
    legacy = bool(_tokenize(scene_narration) & _LEGACY)
    n = len(pool)

    scored = []
    for idx, item in enumerate(pool):
        title, description = item.get("title") or "", item.get("description") or ""
        if subject_conflict(title, description, scene_narration, queries, keywords or ""):
            continue
        name, caption = _search_words(title), _search_words(description)
        hits = targets.intersection(name)
        extra = targets.intersection(caption) - hits
        # No formar expresiones ficticias uniendo consultas o concatenando título y pie.
        title_pairs = pairs & _pairs(name)
        caption_pairs = pairs & _pairs(caption)
        anchors = {w for w in hits | extra if not w.isdigit() and w not in _WEAK_MATCH}
        if not anchors or (not hits and not caption_pairs and not standalone & extra and len(extra) < 2):
            continue
        primary = phrases[0] if queries else []
        # El nombre de la misión y el tipo de muestra importan más que el orden en inglés.
        sample = ("samples" in primary and primary[0] in name and bool({"sample", "samples"} & set(name)))
        # Solo bonificar la etapa si la ficha también identifica al sujeto consultado.
        stage = bool(title_pairs or caption_pairs) and (
            (childhood and bool(set(name) & {"child", "childhood", "nina", "nino", "infancia"}))
            or (legacy and bool(set(name) & _TRIBUTES)))
        score = (stage, sample, bool(title_pairs), len(title_pairs), bool(caption_pairs),
                 len(hits & search), len(hits), len(extra & search),
                 bool(scene_id == 1 and item.get("is_pageimage")))
        rotation_rank = -((idx - (scene_id - 1)) % n)
        scored.append((score, rotation_rank, item))

    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [item for _, _, item in scored]

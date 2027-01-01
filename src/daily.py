"""
Los videos del día: qué temas y de qué tipo, y a qué hora sale cada uno. Las horas salen de los resultados del canal y cambian con
ellos. Aquí no se publica nada: cada video espera el visto bueno del usuario.
"""
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from math import log2
from pathlib import Path
from statistics import median
from typing import List, NamedTuple, Optional

from pydantic import BaseModel, Field

from src.config import CACHE_DIR
from src.formats import FORMATS
from src.logger import logger
from src.results import DELIVERED, save
from src.script_generator import _ask
from src.topic_ideas import FILE as IDEAS, _material, _name, _read, _told, history

FILE = CACHE_DIR / "plan_del_dia.json"
PROPOSALS = 6  # por tipo; varias se caen por no tener fotos o por estar ya contadas
MAKING = timedelta(minutes=15)  # lo que tarda un video en crearse, con margen
MARGIN = timedelta(minutes=20)  # para verlo y para enviarlo
APART = timedelta(hours=2)
SETTLED = timedelta(hours=48)  # antes de dos días las vistas aún están subiendo
DOUBT = 5  # videos que hacen falta para que pese más lo ocurrido que el punto de partida


class Slot(NamedTuple):
    name: str
    start: int
    end: int
    hour: int
    minute: int
    start_score: float  # punto de partida: de noche hay más gente, según los estudios de Buffer con millones de publicaciones


SLOTS = (Slot("Mañana", 8, 11, 9, 0, -0.05), Slot("Mediodía", 11, 14, 12, 30, 0.05), Slot("Tarde", 14, 17, 15, 30, -0.10),
         Slot("Tarde-noche", 17, 20, 18, 30, 0.30), Slot("Noche", 20, 23, 21, 0, 0.25))


def _local(text: str) -> datetime:
    moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment


def _sent(publication: dict) -> dict[str, tuple[datetime, dict]]:
    """Redes a las que salió, o saldrá, un video y cuándo."""
    found = {}
    for net, info in publication.get("platforms", {}).items():
        when = info.get("sent_at") or info.get("due_at") or publication.get("published_at")
        if info.get("status") in DELIVERED and when:
            found[net] = (_local(when), info)
    return found


def _publications(jobs_dir: Path) -> list[dict[str, tuple[datetime, dict]]]:
    return [sent for file in jobs_dir.glob("*/publication.json") if (sent := _sent(_read(file)))]


def performance(jobs_dir: Path, now: datetime) -> list[dict]:
    """Cada franja del día con sus videos y cuánto se vieron frente a lo normal en cada red. Un solo éxito enorme no la decide: cuenta como el doble de lo normal."""
    seen = [(n, net, when, info["metrics"]["views"]) for n, sent in enumerate(_publications(jobs_dir)) for net, (when, info) in sent.items()
            if (info.get("metrics") or {}).get("views") and when < now - SETTLED and not info.get("trial")]  # a un Reel de prueba no lo ven los seguidores
    normal = {net: median(v for _, m, _, v in seen if m == net) for net in {m for _, m, _, _ in seen}}
    table = []
    for slot in SLOTS:
        videos: dict[int, list[float]] = {}
        for n, net, when, views in seen:
            if slot.start <= when.hour < slot.end:
                videos.setdefault(n, []).append(log2(views / normal[net]))
        marks = [sum(v) / len(v) for v in videos.values()]
        score = (DOUBT * slot.start_score + sum(max(-1.0, min(1.0, m)) for m in marks)) / (DOUBT + len(marks))
        table.append({"name": slot.name, "from": slot.start, "to": slot.end, "hour": f"{slot.hour:02d}:{slot.minute:02d}", "videos": len(marks),
                      "ratio": round(2 ** median(marks), 2) if marks else None, "score": round(score, 3)})
    return table


def _preference(table: list[dict]) -> list[int]:
    """Las dos mejores franjas y después las menos probadas: así se sabe si alguna de ellas es mejor."""
    order = sorted(range(len(table)), key=lambda n: -table[n]["score"])
    return order[:2] + sorted(order[2:], key=lambda n: (table[n]["videos"], -table[n]["score"]))


def busy(jobs_dir: Path, items: list[dict]) -> list[datetime]:
    """Horas ya ocupadas: lo publicado o programado y lo que tiene hora en el plan."""
    taken = [when for sent in _publications(jobs_dir) for when, _ in sent.values()] + [_local(i["at"]) for i in items if i.get("at")]
    return sorted(set(taken))


def free_times(count: int, now: datetime, taken: list[datetime], table: list[dict], making: timedelta = MAKING, ahead: int = 0) -> list[datetime]:
    """Las mejores horas libres, de la más temprana a la más tardía. Lo que ya no cabe hoy pasa a mañana. 'ahead': videos que se crean antes."""
    chosen: list[datetime] = []
    for day in range(30):
        date = (now + timedelta(days=day)).date()
        for n in _preference(table):
            if len(chosen) == count:
                return sorted(chosen)
            when = datetime.combine(date, datetime.min.time()).replace(hour=SLOTS[n].hour, minute=SLOTS[n].minute)
            ready = now + making * (ahead + 1 + sum(c < when for c in chosen)) + MARGIN
            if when >= ready and all(abs(when - other) >= APART for other in [*taken, *chosen]):
                chosen.append(when)
    return sorted(chosen)


def choose_kinds(count: int, done: list[dict]) -> list[str]:
    """El tipo que mejor funciona y, para el resto, los menos probados. Con uno al día se alternan."""
    views: dict[str, list[int]] = {}
    for row in done:
        if row["views"]:
            views.setdefault(row["format"], []).append(row["views"])
    proven = {kind: median(v) for kind, v in views.items() if len(v) >= 3 and kind in FORMATS}
    best = max(proven, key=proven.get) if proven else "historia"
    made, last = Counter(r["format"] for r in done), {}
    for row in done:
        last[row["format"]] = max(last.get(row["format"], ""), row.get("when", ""))
    rest = sorted((k for k in FORMATS if k != best), key=lambda k: (made[k], last.get(k, "")))
    if count == 1 and last and max(last, key=last.get) == best:
        return rest[:1]
    return [best, *rest][:count]


class Proposal(BaseModel):
    kind: str = Field(description="historia, quien, mito o ranking")
    topic: str = Field(description="El tema. En ranking, la lista con su número: «5 inventos venezolanos»; en los demás, el nombre que usa la gente: «Oso frontino», no «Tremarctos ornatus»")
    articles: List[str] = Field(description="Títulos exactos en la Wikipedia en español: uno; en ranking, uno por cada cosa que podría entrar en la lista, entre 6 y 8")


class Proposals(BaseModel):
    proposals: List[Proposal]


_WHAT = {
    "historia": "«historia»: una persona, un invento o un suceso concretos, con un giro difícil de creer.",
    "quien": "«quien»: un acertijo. Una persona de la que el público de este canal haya oído hablar, con varios hechos sorprendentes que no digan quién es.",
    "mito": "«mito»: un lugar, un fenómeno, una tradición, un animal o un personaje del que la gente cree cosas falsas, y con verdades que parecen mentira.",
    "ranking": "«ranking»: una lista de 4 o 5 cosas o personas del mismo tipo, cada una con su artículo y con una historia difícil de creer: «5 inventos venezolanos», «4 barcos que se hundieron en su primer viaje», «5 venezolanos que cambiaron la medicina». El título ya promete una sorpresa: «5 pintores venezolanos» no vale, y una guía turística (plazas, museos, puentes) tampoco.",
}


def _same_list(a: str, b: str) -> bool:
    """«5 inventos venezolanos» y «4 inventos de Venezuela» son la misma lista."""
    words = lambda text: {w[:6] for w in _name(text).split() if len(w) > 3 and not w.isdigit()}
    return bool(words(a)) and len(words(a) & words(b)) >= min(len(words(a)), len(words(b)))


def _checked(idea: Proposal, done: list[dict], used: list[str], known: dict[str, dict]) -> Optional[dict]:
    """La propuesta con lo que hay para contarla; None si ya está contada o no da para un video."""
    if idea.kind == "ranking":
        if any(_same_list(idea.topic, r["topic"]) for r in done if r["format"] == "ranking") or any(_same_list(idea.topic, u) for u in used):
            return None
        with ThreadPoolExecutor(max_workers=4) as pool:
            able = [m for m in pool.map(lambda title: _material(title, letters=1500, least=1), dict.fromkeys(idea.articles)) if m]
        places = min(FORMATS["ranking"].count(idea.topic), len(able))
        if places < 4 or not re.search(r"\d", idea.topic):
            return None
        return {"topic": re.sub(r"\d+", str(places), idea.topic, count=1), "about": ", ".join(m["article"] for m in able[:places + 1]) + "…"}
    for title in dict.fromkeys([idea.topic, *idea.articles[:1]]):
        if _told(title, done) or _name(title) in map(_name, used):
            return None
        found = known.get(title) or _material(title)
        if found:
            break
    else:
        return None
    if _told(found["article"], done) or idea.kind == "quien" and not found["person"]:
        return None
    return {"topic": title, "about": found["about"], **({"minutes": found["minutes"]} if found.get("minutes") else {})}


def choose_topics(kinds: list[str], done: list[dict], avoid: list[str]) -> list[dict]:
    """Un tema para cada tipo pedido, comprobado: con artículo, con fotos y sin repetir. Puede devolver menos si no hay material."""
    used, chosen, ready = list(avoid), {}, _read(IDEAS).get("ideas", [])
    why, known = {i["article"]: i.get("reason", "") for i in ready}, {i["article"]: i for i in ready if "person" in i}

    def take(n: int, options: list[Proposal]) -> None:
        for idea in options:
            found = _checked(idea, done, used, known)
            if found:
                used.append(found["topic"])
                chosen[n] = {"kind": idea.kind, **found, "reason": why.get(idea.topic, "")}
                return

    # Para una historia, primero las ideas que ya se buscaron con calma (topic_ideas.py): no gastan cupo.
    saved = [Proposal(kind="historia", topic=i["article"], articles=[i["article"]]) for i in ready]
    for n, kind in enumerate(kinds):
        if kind == "historia":
            take(n, saved)
    missing = [kind for n, kind in enumerate(kinds) if n not in chosen]
    if not missing:
        return [chosen[n] for n in sorted(chosen)]
    table = "\n".join(f"- {r['topic']} ({r['format']}): {r['views']} vistas, {r.get('watched') or '¿?'} % visto, {r.get('shares', 0)} compartidos, dura {r.get('duration', 0)} s"
                      for r in done if r["views"]) or "(todavía no hay videos con resultados)"
    others = "; ".join(dict.fromkeys([r["topic"] for r in done if not r["views"]] + avoid)) or "ninguno"
    try:
        ideas = _ask("temas del día", f"""Este canal publica documentales de alrededor de un minuto en Instagram, TikTok y YouTube. Sus videos, del más visto al menos visto:
{table}

Elige los temas de los videos de hoy. Para cada tipo de esta lista propón {PROPOSALS}, del más al menos prometedor:
{chr(10).join('- ' + _WHAT[k] for k in dict.fromkeys(missing))}

1. Fíjate en qué comparten los más vistos y compartidos (el tipo de persona, de dónde sale, qué logró contra pronóstico) y busca lo mismo. Uno con muchas más vistas que el resto pesa mucho más.
2. Cada tema necesita un artículo largo y con fotografías en la Wikipedia en español. Escribe su título exacto.
3. Que sean variados: no más de un militar o político por tipo.
4. No propongas nada de la lista de arriba ni ya propuesto: {others}.
No afirmes datos de los que no estés seguro.""", Proposals).proposals
    except ConnectionError:
        raise
    except Exception as exc:
        logger.warning("Los temas salen de las ideas guardadas: {}", str(exc)[:160])
        ideas = []
    for n, kind in enumerate(kinds):
        if n not in chosen:
            take(n, [i for i in ideas if i.kind == kind])
        if n not in chosen:
            take(n, saved)  # si un tipo se queda sin tema, ese hueco lo ocupa una historia
    return [chosen[n] for n in sorted(chosen)]


def _load() -> dict:
    data = _read(FILE)
    return {"items": data.get("items", []), "rejected": data.get("rejected", []), "last": data.get("last", 0), "slots": data.get("slots", [])}


def _store(data: dict, now: datetime) -> None:
    data["day"] = f"{now:%Y-%m-%d}"  # la aplicación lo pone al día cuando cambia la fecha
    data["items"].sort(key=lambda i: i["at"])
    data["rejected"] = data["rejected"][-60:]
    FILE.parent.mkdir(parents=True, exist_ok=True)
    save(FILE, data)


def _jobs(jobs_dir: Path) -> dict[str, Path]:
    """Carpeta de cada video del plan; si se repitió porque falló, la última."""
    folders = sorted(jobs_dir.iterdir(), key=lambda f: f.name[-15:])
    return {plan: folder for folder in folders if (plan := _read(folder / "request.json").get("plan"))}


def _folder(item: dict, jobs_dir: Path, folders: dict[str, Path]) -> Optional[Path]:
    return jobs_dir / item["job"] if item.get("job") else folders.get(item["id"])


def _tidy(data: dict, jobs_dir: Path, now: datetime) -> list[dict]:
    """Quita lo que ya salió otro día y lo que lleva dos días sin llegar a hacerse. Devuelve los que aún esperan hora."""
    folders, kept, waiting = _jobs(jobs_dir), [], []
    for item in data["items"]:
        folder = _folder(item, jobs_dir, folders)
        sent = _sent(_read(folder / "publication.json")) if folder else {}
        if sent and max(when for when, _ in sent.values()).date() < now.date():
            continue
        if not (folder and (folder / "quality_report.json").is_file()) and item["id"][:8] < f"{now - timedelta(days=1):%Y%m%d}":
            continue
        kept.append(item)
        if not sent:
            waiting.append(item)
    data["items"] = kept
    return waiting


def _new_id(data: dict, now: datetime) -> str:
    data["last"] += 1
    return f"{now:%Y%m%d}-{data['last']}"


def plan(jobs_dir: Path, count: int, now: Optional[datetime] = None) -> list[dict]:
    """Añade 'count' videos al día: tema, tipo y hora."""
    now, data = now or datetime.now(), _load()
    folders = _jobs(jobs_dir)
    ahead = sum(not (folder := _folder(i, jobs_dir, folders)) or not (folder / "quality_report.json").is_file() for i in _tidy(data, jobs_dir, now))
    done, data["slots"] = history(jobs_dir), performance(jobs_dir, now)
    planned = [{"format": i["kind"], "views": 0, "when": now.isoformat(), "topic": i["topic"], "article": i["topic"]} for i in data["items"]]
    topics = choose_topics(choose_kinds(count, done + planned), done, [i["topic"] for i in data["items"]] + data["rejected"])
    if not topics:
        raise RuntimeError("Esta vez no han salido temas con material suficiente. Vuelve a intentarlo.")
    times = free_times(len(topics), now, busy(jobs_dir, data["items"]), data["slots"], ahead=ahead)
    added = []
    for topic, when in zip(topics, times):
        added.append({"id": _new_id(data, now), **topic, "at": when.isoformat(timespec="minutes")})
        data["items"].append(added[-1])
    _store(data, now)
    logger.success("Videos del día: {}", "; ".join(f"{i['topic']} ({FORMATS[i['kind']].name}, {i['at'][11:]})" for i in added))
    return added


def swap(jobs_dir: Path, item_id: str, now: Optional[datetime] = None) -> dict:
    """Otro tema del mismo tipo para ese hueco."""
    now, data = now or datetime.now(), _load()
    item = next((i for i in data["items"] if i["id"] == item_id), None)
    if not item:
        raise RuntimeError("Ese video ya no está en el plan.")
    data["rejected"].append(item["topic"])
    topics = choose_topics([item["kind"]], history(jobs_dir), [i["topic"] for i in data["items"]] + data["rejected"])
    if not topics:
        raise RuntimeError("No he encontrado otro tema con material suficiente. Vuelve a intentarlo.")
    fresh = {"id": _new_id(data, now), **topics[0], "at": item["at"]}
    data["items"][data["items"].index(item)] = fresh
    _store(data, now)
    logger.success("Tema cambiado: {} en lugar de {}.", fresh["topic"], item["topic"])
    return fresh


def add(jobs_dir: Path, folder: Path, now: Optional[datetime] = None) -> None:
    """Un video ya hecho entra en el reparto."""
    now, data = now or datetime.now(), _load()
    _tidy(data, jobs_dir, now)
    if any(i.get("job") == folder.name for i in data["items"]):
        return
    script, report = _read(folder / "script.json"), _read(folder / "quality_report.json")
    [when] = free_times(1, now, busy(jobs_dir, data["items"]), performance(jobs_dir, now), making=timedelta())
    data["items"].append({"id": _new_id(data, now), "kind": script.get("format") or "historia", "topic": report.get("topic") or folder.name, "about": "", "reason": "",
                          "job": folder.name, "at": when.isoformat(timespec="minutes")})
    _store(data, now)


def retime(jobs_dir: Path, now: Optional[datetime] = None) -> None:
    """Da otra hora a los que se han quedado sin tiempo para salir a la suya."""
    now, data = now or datetime.now(), _load()
    data["slots"] = performance(jobs_dir, now)
    for item in _tidy(data, jobs_dir, now):
        if _local(item["at"]) < now + MARGIN:
            others = [i for i in data["items"] if i is not item]
            [when] = free_times(1, now, busy(jobs_dir, others), data["slots"], making=timedelta())
            item["at"] = when.isoformat(timespec="minutes")
    _store(data, now)


def approved(jobs_dir: Path, now: Optional[datetime] = None) -> list[tuple[Path, str]]:
    """Carpeta y hora de los que tienen el visto bueno y aún no han salido. Vale solo para el archivo que se vio: si cambió, no cuenta."""
    now = now or datetime.now()
    retime(jobs_dir, now)
    data, folders, ready = _load(), _jobs(jobs_dir), []
    for item in _tidy(data, jobs_dir, now):
        folder = _folder(item, jobs_dir, folders)
        report = _read(folder / "quality_report.json") if folder else {}
        if item.get("ok") and item["ok"] == report.get("master_sha256") and not report.get("pending_render"):
            ready.append((folder, item["at"]))
    return ready


def run(order: list[str], jobs_dir: Path) -> None:
    """Órdenes de la aplicación: plan N, swap ID, add CARPETA, retime."""
    name, *rest = order
    if name == "plan":
        plan(jobs_dir, max(1, min(3, int(rest[0]))))
    elif name == "swap":
        swap(jobs_dir, rest[0])
    elif name == "add":
        add(jobs_dir, Path(rest[0]))
    elif name == "retime":
        retime(jobs_dir)
    else:
        raise ValueError(f"No conozco la orden «{name}».")

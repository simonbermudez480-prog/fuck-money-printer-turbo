"""Qué pasó de verdad con cada publicación: si la red la confirmó, su enlace y sus cifras."""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

import requests
from googleapiclient.errors import HttpError

from src import youtube_uploader as youtube
from src.config import CACHE_DIR, settings
from src.logger import logger

BUFFER_API = "https://api.buffer.com"
DELIVERED = ("success", "scheduled")  # no hay nada que volver a enviar
PER_QUERY = 25  # Buffer cuenta consultas, no publicaciones: 3.000 al mes
STAMP = CACHE_DIR / "resultados.json"
CHANNELS = CACHE_DIR / "canales.json"  # qué redes hay en Buffer, para que la aplicación solo ofrezca esas
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_ALIAS = re.compile(r"\b(p\d+):")
_FIELDS = "status dueAt sentAt externalLink error{message} metrics{type value}"
_FIGURES = {"views": "views", "averageTimeWatched": "seconds", "reactions": "likes", "comments": "comments", "shares": "shares",
            "saves": "saves", "reach": "reach"}


def _buffer_posts(ids: Iterable[str]) -> dict[str, Optional[dict]]:
    """Estado y cifras de cada publicación de Buffer. None si Buffer ya no la tiene."""
    clean = [i for i in dict.fromkeys(ids) if _ID.match(i)]
    found: dict[str, Optional[dict]] = {}

    def ask(part: list[str]) -> None:
        if not part:
            return
        query = "{" + " ".join(f'p{n}:post(input:{{id:"{i}"}}){{{_FIELDS}}}' for n, i in enumerate(part)) + "}"
        answer = requests.post(BUFFER_API, headers={"Authorization": f"Bearer {settings.BUFFER_ACCESS_TOKEN}"}, json={"query": query}, timeout=40)
        if answer.status_code != 200:
            raise RuntimeError(f"Buffer no respondió (HTTP {answer.status_code}).")
        body = answer.json()
        if body.get("data") is None:
            # Una sola publicación borrada anula la respuesta entera: se aparta y se pregunta por las demás.
            errors = body.get("errors") or []
            gone = {part[int(e["path"][0][1:])] for e in errors if e.get("path") and (e.get("extensions") or {}).get("code") == "NOT_FOUND"}
            if not gone:
                raise RuntimeError(f"Buffer no respondió: {(errors or [{}])[0].get('message') or 'sin motivo'}")
            found.update(dict.fromkeys(gone))
            ask([i for i in part if i not in gone])
            return
        found.update({i: body["data"].get(f"p{n}") for n, i in enumerate(part)})

    for start in range(0, len(clean), PER_QUERY):
        ask(clean[start:start + PER_QUERY])
    return found


def _youtube_videos(ids: list[str]) -> dict[str, Optional[dict]]:
    """Estado y cifras de los videos subidos directamente. Vacío si YouTube no está conectado."""
    if not ids or not youtube.is_connected():
        return {}
    found: dict[str, Optional[dict]] = dict.fromkeys(ids)
    try:
        for start in range(0, len(ids), 50):
            answer = youtube.service().videos().list(part="status,statistics", id=",".join(ids[start:start + 50])).execute()
            found.update({v["id"]: v for v in answer.get("items", [])})
    except (youtube.NotConnected, HttpError, OSError) as exc:
        logger.warning("No se pudieron consultar los videos de YouTube: {}", youtube.explain(exc))
        return {}  # las demás redes se comprueban igual
    return found


def _from_buffer(info: dict, post: Optional[dict]) -> dict:
    if post is None:
        if info.get("status") != "scheduled":
            return info
        return {**info, "status": "error", "message": "Se quitó de la cola de Buffer antes de publicarse."}
    state = post.get("status")
    if state == "error":
        return {**info, "status": "error", "message": (post.get("error") or {}).get("message") or "La red rechazó el video."}
    if state == "scheduled":
        return {**info, "status": "scheduled", "due_at": post.get("dueAt")}
    if state != "sent":
        return info
    done = {**info, "status": "success", "confirmed": True, "message": None}
    done.update({key: post[source] for key, source in (("link", "externalLink"), ("sent_at", "sentAt")) if post.get(source)})
    figures = {_FIGURES[m["type"]]: m["value"] for m in post.get("metrics") or [] if m.get("type") in _FIGURES and m.get("value") is not None}
    return {**done, "metrics": figures} if figures else done


def _from_youtube(info: dict, video: Optional[dict]) -> dict:
    if video is None:
        return {**info, "status": "error", "message": "El video ya no está en YouTube."}
    state = video.get("status") or {}
    if state.get("uploadStatus") in ("failed", "rejected", "deleted"):
        reason = state.get("rejectionReason") or state.get("failureReason") or state["uploadStatus"]
        return {**info, "status": "error", "message": f"YouTube rechazó el video ({reason})."}
    if state.get("publishAt"):
        return {**info, "status": "scheduled", "due_at": state["publishAt"]}
    counts = video.get("statistics") or {}
    figures = {key: int(counts[source]) for key, source in (("views", "viewCount"), ("likes", "likeCount"), ("comments", "commentCount")) if source in counts}
    return {**info, "status": "success", "confirmed": True, "message": None, "metrics": figures}


def _publications(jobs_dir: Path) -> dict[Path, dict]:
    read = {p: json.loads(p.read_text(encoding="utf-8")) for p in sorted(jobs_dir.glob("*/publication.json"))}
    return {p: data for p, data in read.items() if isinstance(data.get("platforms"), dict)}


def sync(jobs_dir: Path) -> dict:
    """
    Pregunta a cada red por lo publicado y guarda en cada trabajo el estado real, el enlace y las cifras.
    Aceptar un envío no es publicarlo: Buffer puede fallar minutos después.
    """
    entries = [info for data in _publications(jobs_dir).values() for info in data["platforms"].values()]
    posts = _buffer_posts(i["post_id"] for i in entries if i.get("post_id"))
    videos = _youtube_videos([i["video_id"] for i in entries if i.get("video_id")])
    summary = {"checked": 0, "failed": []}
    # Se vuelve a leer cada archivo: mientras respondían las redes se pudo publicar algo más.
    for path, data in _publications(jobs_dir).items():
        before = json.dumps(data)
        for name, info in data["platforms"].items():
            fresh = info
            if info.get("post_id") in posts:
                fresh = _from_buffer(info, posts[info["post_id"]])
            elif info.get("video_id") in videos:
                fresh = _from_youtube(info, videos[info["video_id"]])
            else:
                continue
            summary["checked"] += 1
            if fresh["status"] == "error" and info.get("status") != "error":
                summary["failed"].append(f"{path.parent.name} · {name}")
                logger.warning("{} no llegó a {}: {}", path.parent.name, name, fresh["message"])
            data["platforms"][name] = fresh
        if json.dumps(data) != before:
            save(path, data)
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    save(STAMP, {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **summary})
    return summary


def sync_channels(every_h: float = 20) -> None:
    """Apunta qué redes están conectadas en Buffer. Cambian poco: una vez al día basta."""
    from src.buffer_publisher import BufferPublisher

    if not settings.BUFFER_ACCESS_TOKEN or CHANNELS.is_file() and time.time() - CHANNELS.stat().st_mtime < every_h * 3600:
        return
    try:
        services = sorted(BufferPublisher().get_channels())
    except (RuntimeError, requests.RequestException, ValueError, AttributeError) as exc:
        logger.warning("No se pudo mirar qué redes hay en Buffer: {}", str(exc)[:160])
        return
    CHANNELS.parent.mkdir(parents=True, exist_ok=True)
    save(CHANNELS, {"services": services})


def unschedule(job_dir: Path, name: str) -> None:
    """Quita de Buffer una publicación programada que aún no ha salido."""
    path = job_dir / "publication.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    info = data["platforms"].get(name) or {}
    if info.get("status") != "scheduled" or not info.get("post_id"):
        raise ValueError("Esa publicación no está programada en Buffer.")
    query = "mutation D($input: DeletePostInput!){deletePost(input:$input){__typename ... on VoidMutationError{message}}}"
    answer = requests.post(BUFFER_API, headers={"Authorization": f"Bearer {settings.BUFFER_ACCESS_TOKEN}"}, timeout=40,
                           json={"query": query, "variables": {"input": {"id": info["post_id"]}}}).json()
    result = (answer.get("data") or {}).get("deletePost") or {}
    if result.get("__typename") != "DeletePostSuccess":
        raise RuntimeError(f"Buffer no la quitó: {result.get('message') or 'sin motivo'}")
    del data["platforms"][name]
    save(path, data)
    logger.success("Publicación quitada de {}.", name)


def save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)

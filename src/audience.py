"""En qué segundo se va la gente. YouTube lo da video a video y punto por punto; las demás redes, solo el tiempo medio visto."""
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from googleapiclient.errors import HttpError

from src import youtube_uploader as youtube
from src.logger import logger
from src.results import save
from src.topic_ideas import _read

SETTLED = timedelta(hours=48)  # antes, YouTube aún no tiene datos
FRESH = timedelta(hours=20)
_VIDEO = re.compile(r"(?:youtu\.be/|/shorts/|[?&]v=)([A-Za-z0-9_-]{11})")


def video_id(info: dict) -> Optional[str]:
    """El identificador en YouTube, también de lo que subió Buffer."""
    found = _VIDEO.search(info.get("link") or "")
    return info.get("video_id") or (found and found[1])


def _due(info: dict, publication: dict, now: datetime) -> bool:
    sent = info.get("sent_at") or info.get("due_at") or publication.get("published_at")
    if info.get("status") != "success" or not video_id(info) or not sent:
        return False
    when = datetime.fromisoformat(sent.replace("Z", "+00:00"))
    when = when if when.tzinfo else when.astimezone()
    last = (info.get("retention") or {}).get("at")
    return now - when > SETTLED and not (last and now - datetime.fromisoformat(last) < FRESH)


def retention(client, video: str, since: str) -> list[list[float]]:
    """Cuánta gente sigue viendo en cada punto del video: 1 es todo el que empezó; más de 1, quien repite."""
    answer = client.reports().query(ids="channel==MINE", startDate=since, endDate=f"{datetime.now():%Y-%m-%d}", metrics="audienceWatchRatio",
                                    dimensions="elapsedVideoTimeRatio", filters=f"video=={video}").execute()
    return [[round(at, 3), round(ratio, 3)] for at, ratio in answer.get("rows") or []]


def sync(jobs_dir: Path, now: Optional[datetime] = None) -> int:
    """Guarda en cada publicación de YouTube su curva de retención. Devuelve cuántas se han puesto al día; sin cuenta conectada, ninguna."""
    if not youtube.is_connected():
        return 0
    now, client, count = now or datetime.now(timezone.utc), None, 0
    for path in jobs_dir.glob("*/publication.json"):
        publication = _read(path)
        info = publication.get("platforms", {}).get("youtube") or {}
        if not _due(info, publication, now):
            continue
        try:
            client = client or youtube.service("youtubeAnalytics", "v2")
            points = retention(client, video_id(info), (publication.get("published_at") or "2026-01-01")[:10])
        except (youtube.NotConnected, HttpError, OSError) as exc:
            logger.warning("No se pudo leer dónde se va la gente en YouTube: {}", youtube.explain(exc))
            return count
        publication = _read(path)  # mientras respondía YouTube, otra tarea pudo cambiarlo
        publication["platforms"]["youtube"]["retention"] = {"at": now.isoformat(timespec="seconds"), "points": points}
        save(path, publication)
        count += bool(points)
    return count

"""
Mantiene pequeño el repo de alojamiento de videos para Buffer (FR-19.12).

Uso:  python limpiar_cdn.py [días]            -> solo muestra qué haría (por defecto 14 días)
      python limpiar_cdn.py [días] --aplicar  -> lo hace

Borrar archivos con commits normales no reduce el repo (siguen en el historial). Por eso la rama main se
rehace con un único commit sin historial que conserva solo los videos subidos en los últimos N días; GitHub
elimina después los videos viejos. Sus enlaces dejan de funcionar, pero Buffer ya los descargó al publicar.
"""
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import requests
from dotenv import load_dotenv

load_dotenv(override=True)
REPO = os.getenv("GITHUB_CDN_REPO", "") or "simonbermudez480-prog/video-assets"
API = f"https://api.github.com/repos/{REPO}"
_ACTIVE_TOKEN = (os.getenv("GITHUB_CDN_TOKEN", "") or "").strip()
_USING_GH_FALLBACK = False
README = "# video-assets\n\nAlojamiento temporal de videos para Buffer. Solo se conservan los de las últimas semanas.\n"


def _gh_cli_token() -> str:
    gh = shutil.which("gh")
    if not gh:
        return ""
    res = subprocess.run([gh, "auth", "token"], capture_output=True, text=True, timeout=10)
    return (res.stdout or "").strip() if res.returncode == 0 else ""


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {_ACTIVE_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _switch_to_gh_token() -> bool:
    global _ACTIVE_TOKEN, _USING_GH_FALLBACK
    if _USING_GH_FALLBACK:
        return False
    gh_tok = _gh_cli_token()
    if not gh_tok or gh_tok == _ACTIVE_TOKEN:
        return False
    _ACTIVE_TOKEN = gh_tok
    _USING_GH_FALLBACK = True
    print("Aviso: GITHUB_CDN_TOKEN rechazado o ausente; usando sesión activa de gh CLI.")
    return True


def _get(endpoint: str, **params):
    resp = requests.get(f"{API}{endpoint}", headers=_headers(), params=params, timeout=30)
    if resp.status_code in (401, 403) and _switch_to_gh_token():
        resp = requests.get(f"{API}{endpoint}", headers=_headers(), params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _post(path: str, payload: dict, method: str = "POST"):
    resp = requests.request(method, f"{API}{path}", headers=_headers(), json=payload, timeout=60)
    if resp.status_code in (401, 403) and _switch_to_gh_token():
        resp = requests.request(method, f"{API}{path}", headers=_headers(), json=payload, timeout=60)
    resp.raise_for_status()
    return resp.json()


def uploaded_at(name: str) -> datetime:
    """Fecha del último commit que tocó el archivo."""
    commit = _get("/commits", path=name, per_page=1)[0]
    return datetime.fromisoformat(commit["commit"]["committer"]["date"].replace("Z", "+00:00"))


def main() -> int:
    args = [a for a in sys.argv[1:] if a != "--aplicar"]
    days = int(args[0]) if args else 14
    apply = "--aplicar" in sys.argv
    if not _ACTIVE_TOKEN and not _switch_to_gh_token():
        print("Falta GITHUB_CDN_TOKEN en el archivo .env y no hay sesión activa de gh CLI.")
        return 1

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    videos = [f for f in _get("/contents/") if f["type"] == "file" and f["name"].endswith(".mp4")]
    keep, drop = [], []
    for f in videos:
        (keep if uploaded_at(f["name"]) >= cutoff else drop).append(f)
    size = _get("").get("size", 0) / 1024
    print(f"Repo {REPO}: {size:.0f} MB, {len(videos)} videos. Se conservan {len(keep)} (últimos {days} días) "
          f"y se quitan {len(drop)} ({sum(f['size'] for f in drop) / 1e6:.0f} MB).")
    if not drop:
        print("No hay nada que limpiar.")
        return 0
    if not apply:
        print("Simulación: no se cambió nada. Ejecuta con --aplicar para hacerlo.")
        return 0

    readme = _post("/git/blobs", {"content": README, "encoding": "utf-8"})["sha"]
    tree = [{"path": "README.md", "mode": "100644", "type": "blob", "sha": readme}]
    tree += [{"path": f["name"], "mode": "100644", "type": "blob", "sha": f["sha"]} for f in keep]
    tree_sha = _post("/git/trees", {"tree": tree})["sha"]
    commit = _post("/git/commits", {"message": f"Limpieza: solo videos de los últimos {days} días", "tree": tree_sha, "parents": []})
    _post("/git/refs/heads/main", {"sha": commit["sha"], "force": True}, method="PATCH")
    print(f"Listo: main tiene ahora {len(keep)} videos. GitHub liberará el espacio de los antiguos en los próximos días.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

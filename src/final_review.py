"""
Último control: mira el video ya montado, un fotograma por cada foto que enseña, y relee sus textos. Avisa; no bloquea ni decide.
Con el video entero el modelo confundía los segundos. Con un fotograma por tramo no dio ninguna falsa alarma en cinco videos, pero cada
pasada se dejaba algo: de las tres fotos malas de Jesús Soto veía una, dos o tres. Por eso mira dos veces y se suma lo que encuentra.
"""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import List

from pydantic import BaseModel, Field

from src.config import settings, thinking_for
from src.logger import logger
from src.quality_gate import SOURCE_KINDS, load_manifest
from src.results import save
from src.script_generator import ScriptOutput, _ask, _cascade
from src.spelling import on_screen, only_accents, typos

FILE = "revision_final.json"
MAX_LOOKS = 40  # un video de tres minutos no llega; más fotogramas alargan la revisión sin aportar
PASSES = 2


class Look(BaseModel):
    n: int
    seen: str = Field(description="Qué se ve de verdad, en 4 a 12 palabras, sin mirar la frase")
    fits: bool = Field(description="False solo si lo que se ve no es lo que la frase nombra ni el protagonista o el tema del video")
    watermark: bool = Field(description="True si la foto lleva una marca de agua, un logotipo añadido o el nombre de un banco de imágenes")
    blurry: bool = Field(description="True si la foto está tan borrosa que no se distingue qué enseña")
    why: str = Field(description="Una frase en español, solo si hay algún problema")
    search: str = Field(description="Si no encaja, qué buscar en su lugar: el nombre propio de la persona, el lugar o la obra que nombra la frase. Vacío si encaja")


class Looks(BaseModel):
    looks: List[Look]


_SYSTEM = """Eres el último control de un canal de documentales cortos. Te doy un fotograma de cada tramo del video terminado, con la frase que se oye en ese momento.
Para CADA fotograma, describe primero lo que se ve de verdad y después contesta. Una lápida, un edificio cualquiera u otra persona no encajan cuando la frase habla de una obra o de un hecho concreto. El tramo de apertura puede enseñar cualquier imagen del tema.
Los titulares, rótulos y subtítulos los pone el propio canal, igual que las etiquetas «Recreación con IA» e «Imagen ilustrativa» y el lugar y el año de las películas antiguas: no son marcas de agua. Un tramo con esas etiquetas encaja si enseña lo que la frase nombra. Los subtítulos están a medio decir y las palabras en gris aún no se han oído: no es un fallo. Sé exigente con el contenido, pero no inventes problemas: si dudas, no lo marques."""


def segments(score: dict, lines: list[str]) -> list[dict]:
    """Tramos en los que se ve una misma foto con nitidez. Los mapas y las fotos borrosas de fondo no cuentan."""
    found: list[dict] = []
    for shot in score.get("shots", []):
        if shot["kind"] == "map" or shot.get("soft") or not shot.get("photo") or shot["scene"] >= len(lines):
            continue
        last = found[-1] if found else None
        if last and last["photo"] == shot["photo"] and last["scene"] == shot["scene"] + 1 and shot["a"] - last["b"] < 0.1:
            last["b"] = shot["b"]
        else:
            found.append({"photo": shot["photo"], "scene": shot["scene"] + 1, "a": shot["a"], "b": shot["b"], "text": lines[shot["scene"]]})
    return found[:MAX_LOOKS]


def _frame(video: Path, at: float) -> bytes:
    return subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-vf", "scale=540:-2",
                           "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "-"], capture_output=True, timeout=60, check=True).stdout


def _look(parts: list[dict], video: Path, topic: str) -> list[Look]:
    from google import genai
    from google.genai import types

    with ThreadPoolExecutor(max_workers=3) as pool:
        frames = list(pool.map(lambda p: _frame(video, p["a"] + (p["b"] - p["a"]) * 0.6), parts))
    contents: list = [f"TEMA: {topic}"]
    for n, (part, frame) in enumerate(zip(parts, frames), 1):
        contents += [f"TRAMO {n}{' (apertura)' if part['scene'] == 1 else ''} · frase: {part['text']}", types.Part.from_bytes(data=frame, mime_type="image/jpeg")]

    def ask(model: str) -> Looks:
        client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options={"timeout": 120000})
        response = client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(
            system_instruction=_SYSTEM, temperature=0.2, response_mime_type="application/json", response_schema=Looks, thinking_config=thinking_for(model)))
        return Looks.model_validate_json(response.text or "")

    def look() -> list[Look] | Exception:
        try:
            return _cascade(ask, "revisión del video", quick=True, optional=True).looks
        except Exception as exc:
            return exc

    with ThreadPoolExecutor(max_workers=PASSES) as pool:
        passes = [done.result() for done in [pool.submit(look) for _ in range(PASSES)]]
    seen = [p for p in passes if isinstance(p, list)]
    if not seen:
        raise passes[0]
    return [look for one in seen for look in one]


def picture_findings(looks: list[Look], parts: list[dict], made: frozenset = frozenset()) -> list[dict]:
    """Un aviso por foto, aunque salga en varios tramos. `made`: las creadas con IA y los videos, que llevan nuestra etiqueta y no la marca de nadie."""
    found: dict[str, dict] = {}
    for look in looks:
        if not 1 <= look.n <= len(parts):
            continue
        part = parts[look.n - 1]
        marked = look.watermark and part["photo"] not in made
        if not (marked or look.blurry or not look.fits):
            continue
        what = "Lleva una marca de agua." if marked else "Se ve muy borrosa." if look.blurry else look.why.strip() or f"Se ve: {look.seen}."
        found.setdefault(part["photo"], {"kind": "photo", "photo": part["photo"], "scene": part["scene"], "at": round(part["a"], 2), "what": what,
                                         "search": look.search.strip()[:80] if not look.fits else ""})
    return list(found.values())


def spelling_findings(found: dict[str, str], script: ScriptOutput, words: list[dict]) -> list[dict]:
    notes = []
    for wrong, right in found.items():
        scene = next((n for n, s in enumerate(script.scenes, 1) if wrong in (s.narration_text or "")), 0)
        at = next((w["start"] for w in words if wrong in w["text"]), 0.0)
        # Con otra letra puede cambiar lo que se oye: eso se arregla regrabando la frase, no solo el texto.
        kind = "spelling" if only_accents({wrong: right}) else "word"
        notes.append({"kind": kind, "wrong": wrong, "right": right, "scene": scene, "at": round(at, 2), "what": f"«{wrong}» se escribe «{right}»."})
    return notes


def voice_findings(report: dict) -> list[dict]:
    """Palabras que la voz pudo decir de otra manera, anotadas al alinear la toma. Oír mal también es posible: por eso se pide escucharlas."""
    return [{"kind": "voice", "scene": s["scene"], "at": s["at"], "what": (f"Puede que la voz diga «{s['heard']}» y no «{s['said']}»." if s["heard"] else f"Puede que falte «{s['said']}» en la voz.") + " Escúchalo."}
            for s in (report.get("voice_report") or {}).get("suspects", [])]


def _read(path: Path) -> dict | list:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def words_of(job_dir: Path) -> list[dict]:
    return [w for block in _read(job_dir / "subtitles/subtitles.blocks.json") or [] for w in block.get("words", [])]


def settle(job_dir: Path, *, photo: str = "", spelling: bool = False, line: int = 0) -> None:
    """Quita de la lista lo que ya se ha arreglado; lo demás sigue ahí hasta volver a montar el video."""
    saved = _read(job_dir / FILE)
    if saved:
        saved["findings"] = [f for f in saved.get("findings", []) if not (spelling and f["kind"] == "spelling") and not (photo and f.get("photo") == photo)
                             and not (line and f["kind"] != "photo" and f["scene"] == line)]
        save(job_dir / FILE, saved)


def review(job_dir: Path) -> dict:
    """Revisa el máster del trabajo y guarda lo encontrado. Si el modelo no responde, queda anotado y el video sigue su camino."""
    report = _read(job_dir / "quality_report.json")
    logger.info("[Revisión] Mirando el video terminado...")
    result = {"master": report.get("master_sha256"), "at": datetime.now().isoformat(timespec="seconds"), "findings": []}
    try:
        script = ScriptOutput.model_validate_json((job_dir / "aligned_scenes.json").read_text(encoding="utf-8"))
        # El titular que se ve puede ser el que escribió el usuario.
        script.hook_text = _read(job_dir / "estudio/ajustes.json").get("hook") or script.hook_text
        parts = segments(_read(job_dir / "estudio/partitura.json"), [s.narration_text for s in script.scenes])
        with ThreadPoolExecutor(max_workers=2) as pool:
            spelling = pool.submit(typos, on_screen(script), _ask)
            looks = _look(parts, Path(report["video_path"]), report.get("topic") or "") if parts else []
            entries = load_manifest(job_dir / "images")["scenes"]
            made = frozenset(p for n, entry in entries.items() for p, photo in [(n, entry), *((m["id"], m) for m in entry.get("more", []))]
                             if photo.get("clip") or SOURCE_KINDS.get(photo.get("source") or "") == "ai")
            try:
                wrong = spelling.result()
            except Exception as exc:
                wrong, result["unread"] = {}, True
                logger.warning("[Revisión] Las fotos están miradas, pero los textos no se pudieron repasar: {}", str(exc)[:160])
            result["findings"] = sorted(picture_findings(looks, parts, made) + spelling_findings(wrong, script, words_of(job_dir)) + voice_findings(report), key=lambda f: f["at"])
        result["looks"] = len({p["photo"] for p in parts})
        logger.success("[Revisión] {} foto(s) miradas, {} aviso(s).", result["looks"], len(result["findings"]))
    except Exception as exc:
        result["error"] = "No se pudo revisar el video: el servicio no respondió. Míralo entero antes de publicarlo."
        logger.warning("[Revisión] No se pudo revisar el video terminado: {}", str(exc)[:200])
    save(job_dir / FILE, result)
    return result

"""
Cola de publicación diferida (Fase 17 / FR-14.4 y FR-14.5).
Un video que no pudo revisarse por falta de cuota de visión se guarda en output/queue/.
`python main.py --process-queue` re-audita las escenas pendientes, vuelve a montar el video con las
fusiones finales y lo publica solo si supera el control de calidad completo.
"""
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Callable

from src.config import OUTPUT_DIR, normalize_render_engine, settings, text_cover_for
from src.job_version import input_version, is_current, stamp_master
from src.logger import logger
from src.results import DELIVERED
from src.quality_gate import (
    audit_images_batch, choose_opening_image, image_context, load_manifest, run_quality_gate, save_manifest,
    selection_conflicts,
)
from src.script_generator import ScriptOutput, category_tag_for, hook_for
from src.video_assembler import assemble_video, choose_look

QUEUE_DIR = OUTPUT_DIR / "queue"


def ask_yes_no(question: str) -> bool:
    """Pregunta en la terminal; sin terminal real (o con la entrada cerrada) la respuesta es 'no'."""
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    try:
        return input(question).strip().lower() in ("s", "si", "sí", "y", "yes")
    except EOFError:
        return False


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def enqueue(entry: dict) -> Path:
    """Guarda un trabajo en la cola. entry incluye rutas de guion, imágenes, audio, subtítulos y opciones de publicación."""
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    entry = {**entry, "queued_at": datetime.now().isoformat(timespec="seconds"), "attempts": 0}
    entry["input_version"] = input_version(Path(entry["job_dir"]))
    path = QUEUE_DIR / f"{Path(entry['video_path']).stem}.json"
    _save(path, entry)
    logger.warning("Video en cola de publicación diferida (sin capacidad de revisión visual ahora): {}", path)
    return path


def _reaudit_pending(images_dir: Path, script: ScriptOutput, topic: str) -> bool:
    """
    Audita las escenas sin revisar (marcadas 'unaudited' o ausentes del manifiesto).
    Retorna False si la visión sigue sin estar disponible.
    """
    manifest = load_manifest(images_dir)
    entries = manifest.setdefault("scenes", {})
    for i in range(1, len(script.scenes) + 1):
        entries.setdefault(str(i), {"source": None, "audit": "unaudited", "reason": "", "issues": []})
    pending = sorted(int(k) for k, e in entries.items() if e.get("audit") == "unaudited")
    if not pending:
        return True
    items = []
    for i in pending:
        e, scene = entries[str(i)], script.scenes[i - 1]
        items.append({"idx": i, "path": images_dir / f"scene_{i:03d}.png",
                      **image_context(scene, e.get("source"), e.get("credit") or {})})
    contract = script.visual_contract
    verdicts = audit_images_batch(
        items,
        era=getattr(contract, "era_setting", "") or "",
        topic=topic or ", ".join(getattr(contract, "archive_search_terms", None) or []),
    )
    if verdicts is None:
        return False
    for i, (approved, reason, issues, impact) in verdicts.items():
        entries[str(i)].update(audit="approved" if approved else "rejected", reason=reason, issues=issues, impact=impact)
    save_manifest(images_dir, manifest)
    return True


def _move(qfile: Path, entry: dict, folder: str) -> None:
    target = QUEUE_DIR / folder
    target.mkdir(parents=True, exist_ok=True)
    _save(qfile, entry)
    qfile.replace(target / qfile.name)


def _pending(platforms: list[str], results: dict) -> list[str]:
    return [p for p in dict.fromkeys(platforms)
            if not isinstance(results.get(p), dict) or results[p].get("status") not in DELIVERED]


def _process_entry(qfile: Path, entry: dict, publish: Callable, require_approval: bool) -> str:
    job_dir = Path(entry["job_dir"])
    report_path = job_dir / "quality_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
    if (any(data.get("pending_render") or data.get("status") == "discarded" for data in (entry, report or {}))
            or entry.get("input_version") != input_version(job_dir)):
        entry["status"] = "needs_review"
        return "needs_review"

    # main puede haber guardado los éxitos antes de una interrupción de la cola.
    platforms = entry["platforms"]
    if not isinstance(platforms, list) or not platforms:
        raise ValueError("Entrada sin destinos de publicación")
    history = job_dir / "publication.json"
    saved = json.loads(history.read_text(encoding="utf-8"))["platforms"] if history.exists() else {}
    pending = _pending(platforms, saved)
    if not pending:
        return "published"
    entry["platforms"] = pending
    entry.pop("last_error", None)
    video_path = Path(entry["video_path"])
    script = ScriptOutput.model_validate_json(Path(entry["script_path"]).read_text(encoding="utf-8"))
    images_dir = Path(entry["images_dir"])
    if (report and report.get("status") == "passed" and not report.get("reasons")
            and entry.get("approved_master") == report.get("master_sha256")
            and is_current(report, job_dir, video_path)):
        conflicts = selection_conflicts(script.scenes, load_manifest(images_dir))
        if conflicts:
            entry.update(status="needs_review", gate_reasons=[f"Imágenes incompatibles: {conflicts}"])
            return "needs_review"
        return _send_pending(entry, publish, video_path)

    if not _reaudit_pending(images_dir, script, entry.get("topic", "")):
        logger.warning("Sigue sin haber capacidad de revisión visual; '{}' queda en cola.", qfile.stem)
        return "waiting"

    image_paths = [images_dir / f"scene_{i:03d}.png" for i in range(1, len(script.scenes) + 1)]
    # La revisión de imágenes modifica el manifiesto, que forma parte de la versión.
    entry["input_version"] = input_version(job_dir)
    gate = run_quality_gate(image_paths, Path(entry["contact_sheet"]), scenes=script.scenes,
                            text_cover=text_cover_for(normalize_render_engine(entry.get("render_engine") or settings.RENDER_ENGINE)),
                            unverified=script.unverified)
    entry["gate_reasons"] = gate.reasons
    if not gate.passed:
        if gate.unaudited:
            return "waiting"
        entry["status"] = "needs_review"
        return "needs_review"

    if require_approval and entry.get("require_approval", True):
        if not (sys.stdin and sys.stdin.isatty()):
            logger.warning("'{}' requiere aprobación humana y no hay terminal interactiva; queda en cola.", qfile.stem)
            return "waiting"
        if not ask_yes_no(f"\nRevisa la hoja de contacto: {entry['contact_sheet']}\n¿Publicar '{qfile.stem}'? [s/N]: "):
            entry["status"] = "rejected_by_human"
            return "needs_review"

    media_report = {}
    video_path = assemble_video(
        scenes=script.scenes,
        image_paths=image_paths,
        merges=gate.merges,  # pueden haber cambiado al completar la revisión
        audio_path=Path(entry["audio_path"]),
        subtitles_path=Path(entry["subtitles_path"]) if entry.get("subtitles_path") else None,
        output_video_path=Path(entry["video_path"]),
        burn_subtitles=entry.get("burn_subtitles", True),
        aspect_ratio=entry.get("aspect_ratio", "9:16"),
        temp_dir=job_dir / "temp",
        look=choose_look(script.visual_contract),
        hook_text=hook_for(script),
        closing_question=script.closing_question,
        opening_image=choose_opening_image(image_paths, load_manifest(images_dir), gate.merges, opening=script.scenes[0]),
        music_mood=getattr(script.visual_contract, "music_mood", "epic_history"),
        category_tag=category_tag_for(script.visual_contract),
        cta_keyword=getattr(script, "cta_keyword", None),
        render_engine=entry.get("render_engine"),
        media_report=media_report,
    )
    entry["merged_scenes"] = {str(k): v for k, v in sorted(gate.merges.items())}
    # No pisar una edición o descarte realizado durante la revisión o el montaje.
    current = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else None
    if current != report:
        entry["status"] = "needs_review"
        return "needs_review"
    if report is not None:
        report.update(status="passed", reasons=gate.reasons, failing_scenes=sorted(gate.failing_scenes),
                      merged_scenes=entry["merged_scenes"], contact_sheet=entry["contact_sheet"],
                      video_path=str(video_path), media_report=media_report)
        stamp_master(report, job_dir, video_path, expected_inputs=entry["input_version"])
        _save(report_path, report)
        entry["approved_master"] = report["master_sha256"]
        _save(qfile, entry)

    return _send_pending(entry, publish, video_path)


def _send_pending(entry: dict, publish: Callable, video_path: Path) -> str:
    results = publish(entry, video_path) or {}
    failed = _pending(entry["platforms"], results)
    if failed:
        entry["platforms"] = failed
        entry["status"] = "publish_failed"
        return "waiting"
    return "published"


def process_queue(publish: Callable[[dict, Path], dict], require_approval: bool = True) -> dict[str, int]:
    """
    Procesa cada trabajo en cola. Resultados: 'published' (publicado y movido a done/),
    'needs_review' (rechazos reales, movido a needs_review/), 'waiting' (sigue en cola).
    publish(entry, video_path) devuelve {plataforma: {"status": "success" | "scheduled" | "error"}}.
    """
    counts = {"published": 0, "needs_review": 0, "waiting": 0}
    for qfile in sorted(QUEUE_DIR.glob("*.json")):
        entry = None
        try:
            entry = json.loads(qfile.read_text(encoding="utf-8"))
            entry["attempts"] = entry.get("attempts", 0) + 1
            entry["last_attempt"] = datetime.now().isoformat(timespec="seconds")
            logger.info("Procesando cola: {} (intento {})", qfile.stem, entry["attempts"])
            outcome = _process_entry(qfile, entry, publish, require_approval)
            if outcome == "published":
                entry["status"] = "published"
                _move(qfile, entry, "done")
            elif outcome == "needs_review":
                _move(qfile, entry, "needs_review")
            else:
                _save(qfile, entry)
            counts[outcome] += 1
        except Exception as exc:
            logger.error("Error procesando '{}'; queda en cola: {}", qfile.stem, exc)
            counts["waiting"] += 1
            if isinstance(entry, dict):
                entry["last_error"] = str(exc)
                try:
                    _save(qfile, entry)
                except OSError as err:
                    logger.error("No se pudo guardar {}: {}", qfile, err)

    logger.info("Cola procesada: {} publicados, {} a revisión, {} en espera.", counts["published"], counts["needs_review"], counts["waiting"])
    return counts

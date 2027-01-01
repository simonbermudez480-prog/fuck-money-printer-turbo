"""
Pipeline de Automatización Multimedia 100% Autónomo.
Ejecución individual: python main.py --topic "Tema del video" --aspect-ratio 9:16 --publish-all
Ejecución en lote (Batch): python main.py --topic "Tema 1" "Tema 2" "Tema 3" --aspect-ratio 9:16 --publish-all
O vía archivo: python main.py --topics-file temas.txt --aspect-ratio 9:16 --publish-all

Formatos soportados:
- 9:16 (1080x1920) Vertical: Optimizado para YouTube Shorts, Instagram Reels y TikTok con área segura de subtítulos.
- 16:9 (1920x1080) Horizontal: Documental cinematográfico panorámico.

Flujo de producción:
Idea/Tema -> Guion estructurado -> Síntesis de voz bilingüe -> Timestamps & Subtítulos Ground-Truth ->
Imágenes generativas/documentales -> Montaje audiovisual Ken Burns -> Acumulación sin sobreescritura en output/ ->
Copies y Hashtags con IA -> Publicación y empaquetado Multi-Plataforma (Shorts, Reels, TikTok)
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unicodedata
from typing import List, Optional

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

from src.config import normalize_render_engine, settings, text_cover_for, TEMP_DIR, OUTPUT_DIR, JOBS_DIR
from src.job_version import digest, input_version, is_current, stamp_master
from src.logger import logger
from src.motion_assembler import is_motion_html_available
from src.studio_engine import is_studio_available
from src.formats import FORMATS
from src.script_generator import (
    ScriptOutput, _ask, _sync_narration_full, apply_edits, category_tag_for, generate_script, hook_for, polish_edits, recheck, save_script_to_disk, validate_topic,
)
from src.voice_synthesizer import synthesize_voice
from src.audio_processor import NarrationError, Passage, process_audio_and_align
from src.voice_repair import add_pauses, repair_narration
from src.image_generator import (
    _normalize_image_to_resolution,
    _prompt_signature,
    fetch_single_scene_with_query,
    generate_images_for_scenes,
    raw_source_path,
)
from src.quality_gate import (
    MANIFEST_NAME,
    audit_images_batch,
    choose_opening_image,
    image_context,
    load_manifest,
    media_credits,
    run_quality_gate,
    save_manifest,
    selection_conflicts,
)
from src import audience, clips, comments, daily, direction, final_review, more_photos, results as publications, spelling, variants, youtube_uploader
from src.results import DELIVERED
from src.topic_ideas import add_idea, suggest, suggest_people
from src.publish_queue import ask_yes_no, enqueue, process_queue
from src.video_assembler import _remove_render_temps, assemble_video, choose_look
from src import social_copywriter
from src.social_copywriter import generate_social_copy
from src.multiplatform_publisher import publish_video_multiplatform


def slugify(text: str, max_length: int = 35) -> str:
    """Convierte un texto o tema a un slug limpio para nombres de archivo."""
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^\w\s-]", "", normalized).strip().lower()
    slug = re.sub(r"[-\s]+", "_", cleaned)
    return slug[:max_length].rstrip("_") or "video"


def clean_temp_workspace() -> None:
    """Solo intermedios conocidos del montador; nunca recursos, trabajos ni cola."""
    _remove_render_temps(TEMP_DIR)


def clean_topic(text: str) -> str:
    """Quita restos de listas al inicio del tema ("3. ", "2) ", "- ", ". ") y comillas o espacios sobrantes (FR-19.4)."""
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:\d{1,3}\s*[.)\-:–—](?!\d)\s*|[-–—•*·.,;:]+\s*)+", "", text)
    return text.strip(" \"'«»“”").strip()


def extract_topics(args: argparse.Namespace) -> List[str]:
    """Extrae y normaliza la lista de temas desde --topic y/o --topics-file."""
    raw_topics = []

    # 1. Leer desde archivo de temas si fue provisto
    if getattr(args, "topics_file", None):
        t_file = Path(args.topics_file)
        if t_file.exists():
            with open(t_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#"):
                        raw_topics.append(line)
            logger.info("Cargados {} temas desde archivo: {}", len(raw_topics), t_file.name)
        else:
            logger.warning("El archivo de temas especificado no existe: {}", t_file)

    # 2. Leer desde argumento --topic: cada valor es un tema completo (puede contener comas, ej. "Poyais, 1822")
    if getattr(args, "topic", None):
        topic_arg = args.topic
        items = topic_arg if isinstance(topic_arg, list) else [topic_arg]
        raw_topics.extend(t.strip() for t in items if t and t.strip())

    # 3. Limpiar restos de listas copiadas y eliminar duplicados manteniendo orden de inserción
    unique_topics = []
    for t in filter(None, map(clean_topic, raw_topics)):
        if t not in unique_topics:
            unique_topics.append(t)

    if not unique_topics:
        unique_topics = ["La teoria de la muerte y el multiverso"]

    return unique_topics


def _load_job_context(job_dir: Path) -> tuple[dict, ScriptOutput, Path]:
    """Carga quality_report.json y el guion alineado (o script.json) de un job."""
    report_path = job_dir / "quality_report.json"
    if not report_path.exists():
        raise FileNotFoundError(f"La carpeta {job_dir} no tiene quality_report.json")
    script_path = next((p for p in (job_dir / "aligned_scenes.json", job_dir / "script.json") if p.exists()), None)
    if not script_path:
        raise FileNotFoundError(f"La carpeta {job_dir} no tiene guion")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if os.getenv("ESTUDIO_WORK_DIR"):
        # En una carpeta de prueba, un trabajo copiado aún guarda la ruta del original: montarlo sobrescribía aquel MP4.
        for key, home in (("video_path", OUTPUT_DIR), ("contact_sheet", OUTPUT_DIR / "review")):
            if report.get(key) and not Path(report[key]).resolve().is_relative_to(OUTPUT_DIR.resolve()):
                report[key] = str(home / Path(report[key]).name)
    script = ScriptOutput.model_validate_json(script_path.read_text(encoding="utf-8"))
    return report, script, report_path


def _invalidate_master(report: dict, report_path: Path) -> None:
    report.update(pending_render=True, status="needs_review")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


def _refresh_job_gate_and_report(job_dir: Path, script: ScriptOutput, report: dict, report_path: Path):
    """Regenera la hoja de contacto y actualiza quality_report.json tras editar o reparar escenas."""
    images_dir = job_dir / "images"
    image_paths = [images_dir / f"scene_{i:03d}.png" for i in range(1, len(script.scenes) + 1)]
    video_path = Path(report["video_path"])
    contact_path = Path(report.get("contact_sheet") or OUTPUT_DIR / "review" / f"{video_path.stem}_contact.png")
    engine = normalize_render_engine(report.get("render_engine") or settings.RENDER_ENGINE)
    gate = run_quality_gate(image_paths, contact_path, scenes=script.scenes, text_cover=text_cover_for(engine), unverified=script.unverified)
    report.update(
        status="needs_review",
        pending_render=True,
        reasons=gate.reasons,
        failing_scenes=sorted(gate.failing_scenes),
        merged_scenes={str(k): v for k, v in sorted(gate.merges.items())},
        contact_sheet=str(contact_path),
    )
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return gate, image_paths


def publish_social(
    topic: str,
    narration_full: str,
    video_path: Path,
    platforms: List[str],
    create_social_pack: bool,
    privacy: Optional[str],
    llm_provider: Optional[str],
    duration_minutes: Optional[float],
    closing_question: Optional[str] = None,
    images_dir: Optional[Path] = None,
    merged: frozenset = frozenset(),
    publish_at: Optional[datetime] = None,
    script: Optional[ScriptOutput] = None,
    trial: bool = False,
) -> Optional[dict]:
    """
    Redacta los copies con IA y publica/empaqueta el video (usado por el flujo normal, la cola y la interfaz).
    Retorna el resultado por plataforma ({plataforma: {status, post_id, ...}}) o None si falló.
    """
    kind = FORMATS[script.format] if script else FORMATS["historia"]
    secret = kind.secret(script) if script else None
    try:
        social_bundle = generate_social_copy(
            topic=topic,
            narration_summary=narration_full,
            duration_seconds=(duration_minutes or 1.0) * 60.0,
            provider=llm_provider,
            note=kind.social_note(secret or ""),
            secret=secret,
        )
        logger.info("Copies listos: Título YouTube = '{}'", social_bundle.youtube_shorts.title)
        if closing_question:
            # La pregunta final del video va en los 3 textos y como comentario (primer comentario en Instagram)
            q = closing_question.strip()
            social_bundle.tiktok.caption = f"{social_bundle.tiktok.caption.rstrip()} {q}"
            social_bundle.instagram_reels.caption = f"{social_bundle.instagram_reels.caption.rstrip()}\n\n{q}"
            social_bundle.youtube_shorts.description = f"{q}\n\n{social_bundle.youtube_shorts.description}"
            social_bundle.youtube_shorts.pinned_comment = q

        # Créditos de imágenes con licencia que exige atribución y marca de contenido con IA (FR-19.10)
        credits, ai_generated = media_credits(images_dir, set(merged)) if images_dir else ("", False)
        if images_dir and script:
            credits = " ".join(filter(None, [credits, direction.credits(images_dir.parent, script.scenes)]))
        if credits:
            social_bundle.youtube_shorts.description = f"{social_bundle.youtube_shorts.description.rstrip()}\n\n{credits}"
            social_bundle.instagram_reels.caption = f"{social_bundle.instagram_reels.caption.rstrip()}\n\n{credits}"
            if len(social_bundle.tiktok.caption) + len(credits) < 1900:
                social_bundle.tiktok.caption = f"{social_bundle.tiktok.caption.rstrip()}\n\n{credits}"
            logger.info("Créditos añadidos a los textos: {}", credits)
        if ai_generated:
            logger.info("El video usa imágenes generadas por IA: se marca como contenido con IA.")

        pub_results = publish_video_multiplatform(
            video_path=video_path,
            bundle=social_bundle,
            platforms=platforms,
            create_package=create_social_pack,
            privacy=privacy,
            ai_generated=ai_generated,
            publish_at=publish_at,
            trial=trial,
        )
        pub_results["copy_source"] = social_copywriter.LAST_COPY_SOURCE
        return pub_results
    except Exception as e:
        logger.error("Error durante la generación de copies o publicación social: {}", e)
        return {"error": f"Fallo al redactar los textos o publicar: {e}"}


def save_publication(job_dir: Path, platforms: List[str], results: Optional[dict]) -> bool:
    """
    Guarda en publication.json el resultado de la publicación (IDs de Buffer) para el historial.
    Solo reemplaza las plataformas publicadas ahora: las demás conservan su registro y sus enlaces.
    """
    results = results or {}
    path = job_dir / "publication.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"platforms": {}}
    data["published_at"] = datetime.now().isoformat(timespec="seconds")
    if results.get("copy_source"):
        data["copy_source"] = results["copy_source"]
    # Si la plataforma no tiene respuesta propia (falló la subida o la redacción), se guarda el motivo general (FR-19.6)
    general = (results.get("buffer") or {}).get("message") or results.get("error") or "No hubo respuesta de la publicación."
    for p in platforms:
        raw_info = results.get(p)
        if not raw_info:
            info = {"status": "error", "post_id": None, "message": general}
        else:
            msg = raw_info.get("message") or raw_info.get("error")
            if raw_info.get("status") not in DELIVERED and not msg:
                msg = general
            info = {"status": raw_info.get("status"), "post_id": raw_info.get("post_id"), "message": msg}
            info.update({k: raw_info[k] for k in ("video_id", "link", "due_at", "trial") if raw_info.get(k)})
        data.setdefault("platforms", {})[p] = info
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return bool(data["platforms"]) and all(v.get("status") in DELIVERED for v in data["platforms"].values())


def parse_publish_at(text: str, now: Optional[datetime] = None) -> datetime:
    """Fecha y hora local elegidas en la aplicación. Deja margen para subir el video antes."""
    now = now or datetime.now()
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("Esa fecha no es válida.") from exc
    moment = moment.astimezone(timezone.utc)
    if not timedelta(minutes=15) <= moment - now.astimezone(timezone.utc) <= timedelta(days=90):
        raise ValueError("Elige una fecha entre dentro de 15 minutos y dentro de 90 días.")
    return moment


def repair_job(job_dir: Path, render_engine: Optional[str] = None) -> bool:
    """
    Reparar escenas (FR-19.3): rehace solo las imágenes no aprobadas de un video ya producido, vuelve a pasar el
    control de calidad y re-monta el video en el mismo archivo. Retorna True si ahora supera el control.
    """
    report_path = job_dir / "quality_report.json"
    script_path = job_dir / "aligned_scenes.json"
    if not report_path.exists() or not script_path.exists():
        logger.error("La carpeta {} no tiene reporte o guion alineado; no se puede reparar.", job_dir)
        return False
    report = json.loads(report_path.read_text(encoding="utf-8"))
    script = ScriptOutput(**json.loads(script_path.read_text(encoding="utf-8")))
    images_dir = job_dir / "images"
    manifest = load_manifest(images_dir)
    aspect_ratio = manifest.get("aspect_ratio") or "9:16"
    before = sum(1 for e in manifest["scenes"].values() if e.get("audit") == "approved")
    logger.info(">>> Reparando escenas de '{}' ({}/{} imágenes aprobadas)...", report.get("topic"), before, len(script.scenes))

    _invalidate_master(report, report_path)
    generate_images_for_scenes(
        scenes=script.scenes,
        output_dir=images_dir,
        topic=manifest.get("topic") or report.get("topic"),
        aspect_ratio=aspect_ratio,
        visual_contract=script.visual_contract,
        repair=True,
        catalog=script.archive_catalog,
    )
    after = sum(1 for e in load_manifest(images_dir)["scenes"].values() if e.get("audit") == "approved")
    logger.info("Reparación terminada: {} -> {} de {} imágenes aprobadas.", before, after, len(script.scenes))
    return reassemble_job(job_dir, render_engine, repaired=True)


def _more_photos(images_dir: Path, scenes: list, script: ScriptOutput, aspect_ratio: str, topic: str) -> int:
    """Una mejora, no un requisito: si falla, el video sale con las fotos que tenía."""
    try:
        return more_photos.add_photos(images_dir, scenes, script.archive_catalog, aspect_ratio,
                                      getattr(script.visual_contract, "era_setting", "") if script.visual_contract else "", topic, script.visual_contract)
    except Exception as exc:
        logger.warning("No se pudieron añadir más fotos: {}", str(exc)[:200])
        return 0


def _clips(images_dir: Path, scenes: list, script: ScriptOutput, aspect_ratio: str, topic: str) -> int:
    """También una mejora: sin clips, el video sale con sus fotos."""
    try:
        era = getattr(script.visual_contract, "era_setting", "") if script.visual_contract else ""
        return clips.add_clips(images_dir, scenes, topic, era, aspect_ratio == "9:16")
    except Exception as exc:
        logger.warning("No se pudieron añadir videos: {}", str(exc)[:200])
        return 0


def add_more_photos(job_dir: Path) -> bool:
    """Busca más fotos y clips de video para un trabajo ya hecho. Después hay que volver a montarlo."""
    report, script, report_path = _load_job_context(job_dir)
    images_dir = job_dir / "images"
    wanted = images_dir, script.scenes, script, load_manifest(images_dir).get("aspect_ratio") or "9:16", report.get("topic") or ""
    if _more_photos(*wanted) + _clips(*wanted):
        _invalidate_master(report, report_path)
        _refresh_job_gate_and_report(job_dir, script, report, report_path)
    return True


def _install_scene(candidate: Path, dest: Path, report: dict, report_path: Path) -> None:
    _invalidate_master(report, report_path)
    candidate.replace(dest)
    raw = raw_source_path(candidate)
    if raw.is_file():
        raw.replace(raw_source_path(dest))
    else:
        raw_source_path(dest).unlink(missing_ok=True)
    film = candidate.with_suffix(".h264")
    if film.is_file():
        film.replace(dest.with_suffix(".h264"))
    else:
        dest.with_suffix(".h264").unlink(missing_ok=True)


def search_scene_clip(job_dir: Path, scene_num: int, query: str) -> bool:
    """Busca un clip de video para una escena, en la filmoteca o de stock. Acompaña a sus fotos."""
    report, script, report_path = _load_job_context(job_dir)
    images_dir = job_dir / "images"
    tall = (load_manifest(images_dir).get("aspect_ratio") or "9:16") == "9:16"
    found = clips.find_clip(images_dir, script.scenes[scene_num - 1], query, tall)
    if not found:
        logger.warning("No se encontró ningún video que enseñe eso para la escena #{:03d} con '{}'.", scene_num, query)
        return False
    _invalidate_master(report, report_path)
    _refresh_job_gate_and_report(job_dir, script, report, report_path)
    logger.success("Escena #{:03d}: video añadido ({}).", scene_num, found["credit"]["label"])
    return True


def replace_scene_image(job_dir: Path, scene_num: int, image_file: Path) -> bool:
    """Reemplaza la imagen de una escena por una foto o un video del usuario y la aprueba."""
    if not image_file.exists():
        logger.error("No existe la imagen local: {}", image_file)
        return False
    report, script, report_path = _load_job_context(job_dir)
    if not (1 <= scene_num <= len(script.scenes)):
        logger.error("Escena {} fuera de rango (1..{}).", scene_num, len(script.scenes))
        return False

    images_dir = job_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(images_dir)
    aspect_ratio = manifest.get("aspect_ratio") or "9:16"
    dest_path = images_dir / f"scene_{scene_num:03d}.png"
    with TemporaryDirectory(dir=images_dir) as tmp:
        candidate, clip = Path(tmp) / dest_path.name, None
        if clips.is_video(image_file):
            try:
                clip = {**clips.install(str(image_file), candidate, aspect_ratio == "9:16", seconds=clips.OWN_SECONDS), "tag": ""}
            except (subprocess.SubprocessError, ValueError, KeyError, IndexError):
                logger.error("Ese video no se puede leer o dura menos de dos segundos.")
                return False
        else:
            shutil.copy2(image_file, candidate)
            if not _normalize_image_to_resolution(candidate, aspect_ratio):
                logger.error("La imagen seleccionada no puede decodificarse.")
                return False
        _install_scene(candidate, dest_path, report, report_path)

    scene = script.scenes[scene_num - 1]
    manifest.setdefault("scenes", {})[str(scene_num)] = more_photos.keep(manifest["scenes"].get(str(scene_num), {}), {
        "prompt_sig": _prompt_signature(scene, aspect_ratio),
        "source": "manual",
        "audit": "approved",
        "reason": "Imagen seleccionada manualmente por el usuario",
        "issues": [],
        "impact": 8,
        **({"clip": clip} if clip else {}),
        "credit": {"title": image_file.name, "author": "Manual (usuario)", "license": "Local", "attribution_required": False},
    })
    save_manifest(images_dir, manifest)
    _refresh_job_gate_and_report(job_dir, script, report, report_path)
    final_review.settle(job_dir, photo=str(scene_num))
    logger.success("Escena #{:03d} reemplazada manualmente con '{}'.", scene_num, image_file.name)
    return True


def search_scene_image(job_dir: Path, scene_num: int, query: str, use_ai: bool = False) -> bool:
    """Busca o genera con IA una nueva imagen solo para la escena indicada con consulta manual."""
    report, script, report_path = _load_job_context(job_dir)
    if not (1 <= scene_num <= len(script.scenes)):
        logger.error("Escena {} fuera de rango (1..{}).", scene_num, len(script.scenes))
        return False

    images_dir = job_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(images_dir)
    aspect_ratio = manifest.get("aspect_ratio") or "9:16"
    dest_path = images_dir / f"scene_{scene_num:03d}.png"
    scene = script.scenes[scene_num - 1]

    with TemporaryDirectory(dir=images_dir) as tmp:
        candidate = Path(tmp) / dest_path.name
        found = fetch_single_scene_with_query(
            scene=scene, query=query, output_path=candidate, aspect_ratio=aspect_ratio,
            visual_contract=script.visual_contract, use_ai=use_ai,
        )
        if found:
            _install_scene(candidate, dest_path, report, report_path)
    if not found:
        logger.warning("No se encontró/generó ninguna imagen nueva para escena #{:03d} con '{}'.", scene_num, query)
        return False

    source = found["source"]
    meta = found["meta"]
    audit_status, reason, issues, impact = "approved", "Actualizada desde el inspector", [], 7
    if getattr(settings, "ENABLE_IMAGE_QA_GATEKEEPER", True):
        verdicts = audit_images_batch(
            [{"idx": scene_num, "path": dest_path, **image_context(scene, source, meta or {})}],
            era=getattr(script.visual_contract, "era_setting", "") if script.visual_contract else "",
            topic=report.get("topic", ""),
        )
        if verdicts and scene_num in verdicts:
            ok, reason, issues, impact = verdicts[scene_num]
            audit_status = "approved" if ok else "rejected"
        else:
            audit_status, reason = "unaudited", "Visión no disponible (fail-closed)"

    manifest.setdefault("scenes", {})[str(scene_num)] = more_photos.keep(manifest["scenes"].get(str(scene_num), {}), {
        "prompt_sig": _prompt_signature(scene, aspect_ratio),
        "source": source,
        "audit": audit_status,
        "reason": reason,
        "issues": issues,
        "impact": impact,
        "credit": meta,
    })
    save_manifest(images_dir, manifest)
    _refresh_job_gate_and_report(job_dir, script, report, report_path)
    final_review.settle(job_dir, photo=str(scene_num))
    logger.info("Escena #{:03d} actualizada vía {} ({}): {}", scene_num, source, audit_status, reason)
    return True


def _verify_job_voice(job_dir: Path, script: ScriptOutput, report: dict, aspect_ratio: str) -> None:
    """Una edición visual no sustituye la validación de la locución original."""
    validate_topic(report["topic"], script)
    if _sync_narration_full(script.model_copy(deep=True)).narration_full != script.narration_full:
        raise ValueError("El guion no es canónico. Reanuda con --skip-script y una locución nueva.")
    audio = job_dir / "audio/narration.mp3"
    srt = job_dir / "subtitles/subtitles.srt"
    aligned = job_dir / "aligned_scenes.json"
    checks = report.get("voice_report") or {}
    if checks.get("audio_sha256"):
        if any(s.start_time is None or s.end_time is None for s in script.scenes):
            raise ValueError("Se han perdido los tiempos de la voz y las fotos saldrían desfasadas. Vuelve a crear el video.")
        if (checks["audio_sha256"] != digest(audio) or checks["alignment_sha256"] != digest(aligned)
                or aspect_ratio != checks["aspect_ratio"]
                or checks["subtitles"] != _subtitle_hashes(srt)):
            raise ValueError("La voz, la alineación o los subtítulos cambiaron. Reanuda sin --skip-alignment.")
        return
    # Trabajos antiguos: no confiar en el MP4 ni en las marcas interpoladas.
    with TemporaryDirectory(dir=job_dir) as tmp:
        script.scenes, new_srt = process_audio_and_align(audio, script.scenes, Path(tmp) / srt.name, aspect_ratio)
        srt.parent.mkdir(exist_ok=True)
        for file in new_srt.parent.glob("subtitles.*"):
            file.replace(srt.parent / file.name)
    save_script_to_disk(script, target_path=aligned)
    report["voice_report"] = _stamp_alignment(audio, aligned, srt, aspect_ratio, 0)


def _subtitle_hashes(srt: Path) -> dict:
    return {suffix: digest(srt.with_suffix(suffix)) for suffix in (".srt", ".ass", ".blocks.json")
            if srt.with_suffix(suffix).is_file()}


MAX_VOICE_REPAIRS = 2


THINKING_MS = 900  # silencio que se añade tras cada pregunta de «Mito o verdad»


def _same_voice(voice: dict):
    """Graba unas escenas con la voz de la toma y el tono de cada una. Nunca recurre a otra voz: se notaría el cambio."""
    return lambda scenes, path: synthesize_voice(text=" ".join(s.narration_text for s in scenes), output_path=path, provider=voice["provider"],
                                                 voice=voice.get("voice"), turns=direction.turns(scenes), tempo=voice.get("tempo", 1.0), fallback=False)


def _align_or_repair(audio: Path, scenes: list, srt: Path, aspect_ratio: str, voice: dict) -> tuple[list, Path, list]:
    """
    Valida y alinea la locución. Si el daño está localizado, regraba solo ese pasaje con la misma voz en lugar
    de repetir la toma completa. Retorna las escenas alineadas, el .srt y los pasajes regrabados.
    """
    repairs: list = []
    while True:
        try:
            aligned, srt_out = process_audio_and_align(
                audio_path=audio, scenes=[s.model_copy() for s in scenes], srt_output_path=srt, aspect_ratio=aspect_ratio)
            return aligned, srt_out, repairs
        except NarrationError as exc:
            damaged = sum(p.last - p.first + 1 for p in exc.passages)
            if not damaged or damaged > len(scenes) / 2 or len(repairs) >= MAX_VOICE_REPAIRS or not voice.get("provider"):
                raise
            logger.warning("{} Se regraba solo ese pasaje con la misma voz.", exc)
            try:
                repair_narration(audio, scenes, exc.passages, _same_voice(voice))
            except (NarrationError, RuntimeError) as failed:
                logger.warning("No se pudo regrabar el pasaje: {}", failed)
                raise exc
            repairs += [[p.first + 1, p.last + 1] for p in exc.passages]


def _stamp_alignment(audio: Path, aligned: Path, srt: Path, aspect_ratio: str, retries: int, **extra) -> dict:
    metrics_file = srt.with_suffix(".voice.json")
    metrics = json.loads(metrics_file.read_text(encoding="utf-8"))
    metrics.update(audio_sha256=digest(audio), alignment_sha256=digest(aligned),
                   aspect_ratio=aspect_ratio, retries=retries, subtitles=_subtitle_hashes(srt), **extra)
    metrics_file.write_text(json.dumps(metrics), encoding="utf-8")
    return metrics


def reassemble_job(job_dir: Path, render_engine: Optional[str] = None, *, repaired: bool = False) -> bool:
    """Re-monta rápidamente el video de un job existente usando las imágenes actuales."""
    report, script, report_path = _load_job_context(job_dir)
    images_dir = job_dir / "images"
    manifest = load_manifest(images_dir)
    aspect_ratio = manifest.get("aspect_ratio") or "9:16"
    engine = report["render_engine"] = normalize_render_engine(render_engine or report.get("render_engine") or settings.RENDER_ENGINE)
    gate, image_paths = _refresh_job_gate_and_report(job_dir, script, report, report_path)
    if not gate.renderable:
        logger.error("Montaje detenido: revisa las imágenes en {}.", report["contact_sheet"])
        return False
    _verify_job_voice(job_dir, script, report, aspect_ratio)
    version = input_version(job_dir)

    video_path = Path(report["video_path"])
    report["media_report"] = {}
    assemble_video(
        scenes=script.scenes,
        image_paths=image_paths,
        merges=gate.merges,
        audio_path=job_dir / "audio" / "narration.mp3",
        subtitles_path=job_dir / "subtitles" / "subtitles.srt",
        output_video_path=video_path,
        burn_subtitles=report.get("burn_subtitles", True),
        aspect_ratio=aspect_ratio,
        temp_dir=job_dir / "temp",
        look=choose_look(script.visual_contract),
        hook_text=hook_for(script),
        closing_question=script.closing_question,
        opening_image=choose_opening_image(image_paths, load_manifest(images_dir), gate.merges, opening=script.scenes[0]),
        music_mood=getattr(script.visual_contract, "music_mood", "epic_history"),
        category_tag=category_tag_for(script.visual_contract),
        cta_keyword=getattr(script, "cta_keyword", None),
        render_engine=engine,
        media_report=report["media_report"],
    )
    stamp_master(report, job_dir, video_path, expected_inputs=version)
    report["status"] = "passed" if gate.passed else "needs_review"
    report["reassembled_at"] = datetime.now().isoformat(timespec="seconds")
    if repaired:
        report["repaired_at"] = report["reassembled_at"]
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if engine == "estudio":
        final_review.review(job_dir)
    logger.success("Video re-montado correctamente: {}", video_path)
    return gate.passed


def _published_before(report: dict, video: Path, history: dict) -> bool:
    """Los videos anteriores a la huella del máster valen si el archivo es el mismo que ya salió en otra red."""
    when = history.get("published_at")
    return bool(when and not report.get("master_sha256") and not report.get("pending_render") and report.get("status") != "discarded"
                and any(p.get("status") == "success" for p in history["platforms"].values())
                and datetime.fromtimestamp(video.stat().st_mtime) <= datetime.fromisoformat(when))


def publish_job(job_dir: Path, platforms: List[str], privacy: Optional[str], llm_provider: Optional[str],
                allow_unreviewed: bool = False, publish_at: Optional[datetime] = None, trial: bool = False) -> bool:
    """Publica un video ya producido a partir de su carpeta de trabajo (usado por la interfaz con --publish-job)."""
    report_path = job_dir / "quality_report.json"
    if not report_path.exists():
        logger.error("La carpeta {} no tiene quality_report.json; no se puede publicar.", job_dir)
        return False
    report = json.loads(report_path.read_text(encoding="utf-8"))
    history = job_dir / "publication.json"
    past = json.loads(history.read_text(encoding="utf-8")) if history.exists() else {"platforms": {}}
    video = Path(report["video_path"])
    if not video.is_file() or not (is_current(report, job_dir, video) or _published_before(report, video, past)):
        logger.error("El máster cambió o ya no existe desde la última revisión. Vuelve a montar el video antes de publicar.")
        return False
    unreviewed = report.get("status") not in ("passed", "published") or report.get("reasons")
    if unreviewed and not allow_unreviewed:
        for reason in report.get("reasons") or []:
            logger.error("Pendiente de revisión: {}", reason)
        if not report.get("reasons"):
            logger.error("Pendiente de revisión: el control de calidad no está superado (estado: {}).", report.get("status") or "sin revisar")
        logger.error("Publicación detenida. Repara las escenas y vuelve a montar; si aun así quieres publicar, confírmalo con «Publicar igualmente» en la interfaz.")
        return False
    if unreviewed:
        logger.warning("Publicación confirmada manualmente a pesar del control de calidad: {}", report.get("reasons") or report.get("status"))
    saved = past["platforms"]
    platforms = [p for p in dict.fromkeys(platforms) if saved.get(p, {}).get("status") not in DELIVERED]
    if not platforms:
        logger.info("Los destinos solicitados ya tienen una publicación confirmada.")
        return bool(saved) and all(v.get("status") in DELIVERED for v in saved.values())
    script_path = next((p for p in (job_dir / "aligned_scenes.json", job_dir / "script.json") if p.exists()), None)
    if not script_path:
        logger.error("La carpeta {} no tiene guion.", job_dir)
        return False
    script = ScriptOutput.model_validate_json(script_path.read_text(encoding="utf-8"))
    unseen = {int(i) for i in report.get("merged_scenes", {})}
    conflicts = {i: why for i, why in selection_conflicts(script.scenes, load_manifest(job_dir / "images")).items() if i not in unseen}
    if conflicts and not allow_unreviewed:
        logger.error("Imágenes incompatibles en las escenas {}. Repara las escenas antes de publicar; si aun así quieres publicar, confírmalo con «Publicar igualmente» en la interfaz.", sorted(conflicts))
        return False
    if conflicts:
        logger.warning("Publicación confirmada manualmente a pesar de imágenes incompatibles: {}", sorted(conflicts))
    duration = (script.scenes[-1].end_time or 0) / 60.0 if script.scenes and script.scenes[-1].end_time else None
    results = publish_social(
        topic=report.get("topic", ""),
        narration_full=script.narration_full,
        video_path=Path(report["video_path"]),
        platforms=platforms,
        create_social_pack=False,
        privacy=privacy,
        llm_provider=llm_provider,
        duration_minutes=duration,
        closing_question=script.closing_question,
        images_dir=job_dir / "images",
        merged=frozenset(int(k) for k in report.get("merged_scenes", {})),
        publish_at=publish_at,
        script=script,
        trial=trial,
    )
    if trial:
        for name in platforms:
            ((results or {}).get(name) or {})["trial"] = True
    complete = save_publication(job_dir, platforms, results)
    # Lo programado aún puede fallar o quitarse: no cuenta como publicado hasta que salga.
    report["status"] = "published" if complete and not publish_at else "passed"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return complete


def _title_of(job_dir: Path, script: ScriptOutput) -> str:
    """El titular que se ve: el que eligió el usuario o el del guion."""
    path = job_dir / "estudio/ajustes.json"
    return (json.loads(path.read_text(encoding="utf-8")).get("hook") if path.is_file() else None) or hook_for(script) or ""


def more_starts(job_dir: Path) -> None:
    """Escribe otras dos maneras de empezar un video que se hizo sin ellas."""
    _, script, _ = _load_job_context(job_dir)
    found = variants.propose(job_dir, script, _title_of(job_dir, script))
    logger.success("Otros comienzos: {}", " | ".join(f"«{o.line}»" for o in found))


def use_start(job_dir: Path, line: str, hook: str, photo: str) -> None:
    """Empieza el video de otra manera. Solo se graba la primera frase, y solo si es otra; después hay que volver a montarlo."""
    report, script, report_path = _load_job_context(job_dir)
    before = variants.Opening(line=script.scenes[0].narration_text, hook=_title_of(job_dir, script))
    if line.strip() and line.strip() != before.line:
        others = [o for o in variants.starts(job_dir, script) if o.line != line.strip()]
        rewrite_scene(job_dir, 1, line)
        variants.keep(job_dir, [before, *others])  # para poder volver al que había
        report = json.loads(report_path.read_text(encoding="utf-8"))
    variants.set_look(job_dir, hook=hook.strip() or _title_of(job_dir, script), **({"opening": photo} if photo else {}))
    _invalidate_master(report, report_path)
    logger.success("Nuevo comienzo: «{}»", line)


def add_sounds(job_dir: Path) -> bool:
    """Elige sonidos de fondo para un video ya hecho. La voz y el guion no se tocan: solo cambia la mezcla."""
    report, script, report_path = _load_job_context(job_dir)
    draft = script.model_copy(deep=True)
    if not direction.direct(draft, _ask):
        raise RuntimeError("Gemini no respondió. Vuelve a intentarlo en unos minutos.")
    sounds = {str(n): scene.sound for n, scene in enumerate(draft.scenes, 1) if scene.sound}
    if not sounds:
        logger.warning("Ninguna escena ocurre en un sitio con un sonido reconocible.")
        return False
    variants.set_look(job_dir, sounds=sounds, quiet=False)
    _invalidate_master(report, report_path)
    logger.success("Sonido de fondo en {} escena(s).", len(sounds))
    return True


def make_variant(job_dir: Path) -> Path:
    """Otra versión del video con otro comienzo, para compararlas en Instagram. Si algo falla, no queda nada a medias."""
    report, script, _ = _load_job_context(job_dir)
    if (script.format or "historia") != "historia":
        raise ValueError("Solo los videos de tipo Historia admiten otro comienzo: los demás tienen una estructura fija.")
    sent = json.loads((job_dir / "publication.json").read_text(encoding="utf-8")) if (job_dir / "publication.json").is_file() else {}
    if sent.get("platforms", {}).get("instagram", {}).get("status") in DELIVERED:
        raise ValueError("Este video ya salió en Instagram. La prueba se hace antes de publicarlo.")
    logger.info("Buscando otro comienzo...")
    opening = (variants.starts(job_dir, script) or variants.propose(job_dir, script, _title_of(job_dir, script)))[0]
    photo = variants.photo_for(job_dir, script, opening.line)
    made = variants.copy_job(job_dir, OUTPUT_DIR)
    try:
        rewrite_scene(made, 1, opening.line)
        variants.set_look(made, hook=opening.hook, **({"opening": photo} if photo else {}))
        reassemble_job(made, render_engine="estudio")
    except BaseException:
        shutil.rmtree(made, ignore_errors=True)
        raise
    logger.success("Otro comienzo listo: «{}»", opening.line)
    return made


def publish_trial(jobs: List[Path], publish_at: Optional[datetime] = None) -> bool:
    """Publica las dos versiones como Reels de prueba: Instagram las enseña primero a quien no sigue la cuenta."""
    done = [publish_job(job, ["instagram"], None, None, allow_unreviewed=True, publish_at=publish_at, trial=True) for job in jobs]
    return all(done)


def publish_day(platforms: List[str], privacy: Optional[str], llm_provider: Optional[str]) -> bool:
    """Programa a su hora cada video del día con el visto bueno del usuario. Uno que falle no detiene a los demás."""
    done = []
    for folder, at in daily.approved(JOBS_DIR):
        try:
            done.append(publish_job(folder, platforms, privacy, llm_provider, allow_unreviewed=True, publish_at=parse_publish_at(at)))
        except Exception as exc:
            logger.error("No se pudo programar {}: {}", folder.name, exc)
            done.append(False)
    logger.info("Videos programados: {} de {}.", sum(done), len(done))
    return bool(done) and all(done)


def publish_queued(entry: dict, video_path: Path) -> dict:
    """Publica un trabajo de la cola diferida con las opciones guardadas al encolarlo."""
    job_dir = Path(entry["job_dir"])
    report_path = job_dir / "quality_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "passed" or report.get("reasons") or not is_current(report, job_dir, video_path):
        raise RuntimeError("El máster de la cola no está aprobado o ya no es el actual.")
    script = ScriptOutput.model_validate_json(Path(entry["script_path"]).read_text(encoding="utf-8"))
    results = publish_social(
        topic=entry["topic"],
        narration_full=script.narration_full,
        video_path=video_path,
        platforms=entry["platforms"],
        create_social_pack=entry.get("create_social_pack", True),
        privacy=entry.get("privacy"),
        llm_provider=entry.get("llm_provider"),
        duration_minutes=entry.get("duration_minutes"),
        closing_question=script.closing_question,
        images_dir=Path(entry["images_dir"]) if entry.get("images_dir") else None,
        merged=frozenset(int(k) for k in entry.get("merged_scenes", {})),
        script=script,
    )
    if save_publication(job_dir, entry["platforms"], results):
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["status"] = "published"
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return results or {}


def _copy_alignment(source: Path, target: Path, script: ScriptOutput, audio: Path,
                    aligned_path: Path, dest: Path, aspect_ratio: str) -> None:
    aligned = ScriptOutput.model_validate_json(source.read_text(encoding="utf-8"))
    checks = json.loads(target.with_suffix(".voice.json").read_text(encoding="utf-8"))
    if (checks.get("audio_sha256") != digest(audio) or checks.get("alignment_sha256") != digest(source)
            or checks.get("aspect_ratio") != aspect_ratio
            or [s.narration_text for s in aligned.scenes] != [s.narration_text for s in script.scenes]):
        raise ValueError("Alineación incompatible con el audio, guion o formato. Omite --skip-alignment.")
    for suffix, checksum in checks["subtitles"].items():
        if suffix not in (".srt", ".ass", ".blocks.json") or digest(target.with_suffix(suffix)) != checksum:
            raise ValueError("Subtítulos modificados. Omite --skip-alignment para regenerarlos.")
        shutil.copy2(target.with_suffix(suffix), dest.with_suffix(suffix))
    for scene, saved in zip(script.scenes, aligned.scenes):
        scene.start_time, scene.end_time, scene.duration = saved.start_time, saved.end_time, saved.duration
    save_script_to_disk(script, target_path=aligned_path)
    checks["alignment_sha256"] = digest(aligned_path)
    dest.with_suffix(".voice.json").write_text(json.dumps(checks), encoding="utf-8")


def _copy_images(source: Path, dest: Path, script: ScriptOutput, aspect_ratio: str) -> list[Path]:
    manifest = load_manifest(source)
    if manifest.get("aspect_ratio") != aspect_ratio or len(manifest["scenes"]) != len(script.scenes):
        raise ValueError("Las imágenes guardadas no coinciden con el formato o número de escenas.")
    paths = []
    for i, scene in enumerate(script.scenes, 1):
        entry = manifest["scenes"].get(str(i), {})
        if entry.get("prompt_sig") != _prompt_signature(scene, aspect_ratio):
            raise ValueError(f"La imagen {i} no corresponde al guion o a la versión de QA. Omite --skip-images.")
        image = source / f"scene_{i:03d}.png"
        paths.append(shutil.copy2(image, dest / image.name))
        raw = raw_source_path(image)
        if raw.is_file():
            shutil.copy2(raw, dest / raw.name)
        for extra in (*source.glob(f"scene_{i:03d}[bcv]*"), *source.glob(f"scene_{i:03d}.h264")):
            shutil.copy2(extra, dest / extra.name)
        annotation = image.with_suffix(".motion.json")
        if annotation.is_file():
            shutil.copy2(annotation, dest / annotation.name)
    save_manifest(dest, manifest)
    return paths


def execute_single_video_job(topic: str, args: argparse.Namespace, job_index: int, total_jobs: int) -> Optional[Path]:
    """Ejecuta el ciclo de vida completo de creación para un video individual en su propio entorno aislado."""
    start_time = time.time()
    # Segundos por paso (FR-19.7): se guardan en quality_report.json para ver dónde se va el tiempo
    timings: dict[str, float] = {}
    step_start = [start_time]

    def mark(step: str) -> None:
        now = time.time()
        timings[step] = round(now - step_start[0], 1)
        step_start[0] = now
    aspect_ratio = args.aspect_ratio or settings.DEFAULT_ASPECT_RATIO
    render_engine = normalize_render_engine(args.render_engine or settings.RENDER_ENGINE)
    if render_engine != "ffmpeg" and not args.skip_video:
        available, reason = is_studio_available() if render_engine == "estudio" else is_motion_html_available()
        if not available and args.render_engine:
            raise RuntimeError(reason)
        if not available:
            logger.warning("{} Se monta con la Ruta A.", reason)
            render_engine = "ffmpeg"
    revised = Path(args.continue_job) if args.continue_job else None  # guion ya escrito: se sigue en su misma carpeta
    if args.skip_alignment and not args.skip_audio:
        raise ValueError("--skip-alignment requiere --skip-audio: una voz nueva necesita sus propios tiempos.")
    origin = Path(args.resume_from) if args.resume_from else None
    if origin and not args.skip_script:
        raise ValueError("Usa --resume-from con --skip-script y los recursos que quieras reutilizar.")
    ratio_tag = "9x16" if aspect_ratio == "9:16" else "16x9"
    slug = slugify(topic)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    # Carpeta aislada para assets de este trabajo
    job_dir = revised or JOBS_DIR / f"{slug}_{ratio_tag}_{timestamp}"
    job_audio_dir = job_dir / "audio"
    job_subtitles_dir = job_dir / "subtitles"
    job_images_dir = job_dir / "images"
    job_temp_dir = job_dir / "temp"

    for d in [job_dir, job_audio_dir, job_subtitles_dir, job_images_dir, job_temp_dir]:
        d.mkdir(parents=True, exist_ok=bool(revised))
    # El encargo queda guardado desde el principio: si algo falla, se puede repetir sin volver a escribirlo.
    if not revised:
        (job_dir / "request.json").write_text(json.dumps(
            {"topic": topic, "minutes": args.duration_minutes, "aspect_ratio": args.aspect_ratio, "format": args.format,
             **({"plan": args.plan_item} if args.plan_item else {})}, ensure_ascii=False), encoding="utf-8")

    job_script_path = job_dir / "script.json"
    job_aligned_path = job_dir / "aligned_scenes.json"
    job_audio_path = job_audio_dir / "narration.mp3"
    job_subtitles_path = job_subtitles_dir / "subtitles.srt"

    # Definir nombre de salida único en la carpeta output/
    output_dir = Path(args.output_dir) if getattr(args, "output_dir", None) else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    if getattr(args, "output_name", None) and total_jobs == 1:
        out_filename = args.output_name if args.output_name.endswith(".mp4") else f"{args.output_name}.mp4"
    else:
        out_filename = f"{job_dir.name}.mp4"

    target_video_path = (output_dir / out_filename).resolve()
    if target_video_path.exists():
        target_video_path = target_video_path.with_stem(f"{target_video_path.stem}_{timestamp}")
        if target_video_path.exists():
            raise FileExistsError(target_video_path)

    width, height = settings.get_dimensions(aspect_ratio)
    logger.info("=" * 70)
    logger.info("INICIANDO PRODUCCIÓN [{}/{}]: '{}'", job_index, total_jobs, topic)
    logger.info("Formato: {} ({}x{}) | Archivo Destino: {}", aspect_ratio, width, height, target_video_path.name)
    logger.info("Espacio de trabajo aislado: {}", job_dir.name)
    logger.info("=" * 70)

    # -------------------------------------------------------------
    # PASO 1: Generación de Guion y Prompts Visuales
    # -------------------------------------------------------------
    script_data: ScriptOutput
    if revised:
        logger.info("\n>>> [{}/{}] [PASO 1/6] Recuperando el guion...", job_index, total_jobs)
        script_data = ScriptOutput.model_validate_json(job_script_path.read_text(encoding="utf-8"))
        changes = job_dir / "revision.json"
        if changes.is_file():
            recheck(script_data, polish_edits(script_data, apply_edits(script_data, json.loads(changes.read_text(encoding="utf-8"))["lines"])))
            save_script_to_disk(script_data, target_path=job_script_path)
            changes.unlink()
    elif not args.skip_script:
        logger.info("\n>>> [{}/{}] [PASO 1/6] Generando guion estructurado y prompts visuales ({:.1f} min, {})...", job_index, total_jobs, args.duration_minutes, aspect_ratio)
        script_data = generate_script(
            topic=topic,
            duration_minutes=args.duration_minutes,
            target_words=args.target_words,
            provider=args.llm_provider,
            aspect_ratio=aspect_ratio,
            keep_doubts=args.review_script,
            format=args.format,
        )
    else:
        source = origin / "script.json" if origin else settings.SCRIPT_JSON_PATH
        logger.info("\n>>> [{}/{}] [PASO 1/6] Recuperando guion: {}", job_index, total_jobs, source)
        script_data = ScriptOutput.model_validate_json(source.read_text(encoding="utf-8"))
        _sync_narration_full(script_data)
    topic = script_data.topic or topic  # corregido si se escribió con una errata
    if not revised:
        validate_topic(topic, script_data)
        save_script_to_disk(script_data, target_path=job_script_path)
    if args.review_script and not revised:
        logger.success("Guion listo para revisar: {}", job_dir.name)
        return None

    logger.info("Título: {}", script_data.metadata.title)
    logger.info("Número de escenas definidas: {}", len(script_data.scenes))

    mark("guion")
    # -------------------------------------------------------------
    # PASOS 2, 3 y 4: Voz + Subtítulos EN PARALELO con Imágenes + QA
    # -------------------------------------------------------------
    def _run_audio_and_align() -> tuple[Path, list, Path]:
        voice: dict = {}
        speaker = args.tts_voice or script_data.voice or None
        if settings.ENABLE_DIRECTION and not args.skip_audio and not any(s.tone or s.sound for s in script_data.scenes) and direction.direct(script_data, _ask):
            save_script_to_disk(script_data, target_path=job_script_path)
        for attempt in range(2):
            t0 = time.time()
            logger.info("\n>>> [{}/{}] [PASO 2/6] Preparando locución...", job_index, total_jobs)
            if args.skip_audio:
                shutil.copy2(origin / "audio/narration.mp3" if origin else settings.NARRATION_AUDIO_PATH, job_audio_path)
            else:
                # Una segunda toma va sin tonos: si la primera salió mal, lo primero es que se entienda.
                synthesize_voice(text=script_data.narration_full, output_path=job_audio_path, provider=args.tts_provider, voice=speaker,
                                 turns=None if attempt else direction.turns(script_data.scenes),
                                 pace=FORMATS[script_data.format].wpm or settings.NARRATION_WPM, info=voice)
                if voice.get("provider", args.tts_provider) != args.tts_provider:
                    logger.warning("La voz configurada ({}) no respondió. Esta locución usa {} · {}.",
                                   args.tts_provider, voice["provider"], voice.get("voice"))
            timings["voz"] = round(timings.get("voz", 0) + time.time() - t0, 1)
            t1 = time.time()
            logger.info("\n>>> [{}/{}] [PASO 3/6] Verificando locución, tiempos y subtítulos...", job_index, total_jobs)
            if args.skip_alignment:
                _copy_alignment(origin / "aligned_scenes.json" if origin else settings.ALIGNED_SCENES_PATH,
                                origin / "subtitles/subtitles.srt" if origin else settings.SUBTITLES_SRT_PATH,
                                script_data, job_audio_path, job_aligned_path, job_subtitles_path, aspect_ratio)
                return job_audio_path, script_data.scenes, job_subtitles_path
            try:
                aligned, srt_out, repairs = _align_or_repair(
                    job_audio_path, script_data.scenes, job_subtitles_path, aspect_ratio, voice)
                break
            except NarrationError as exc:
                if attempt or args.skip_audio:
                    raise
                logger.warning("Voz rechazada: {} Se graba otra toma completa.", exc)
            finally:
                timings["subtitulos"] = round(timings.get("subtitulos", 0) + time.time() - t1, 1)
        if not args.skip_audio and (pauses := FORMATS[script_data.format].pauses(aligned)):
            logger.info("Dejando tiempo para pensar tras {} pregunta(s)...", len(pauses))
            add_pauses(job_audio_path, aligned, pauses, THINKING_MS)
            aligned, srt_out, _ = _align_or_repair(job_audio_path, script_data.scenes, job_subtitles_path, aspect_ratio, voice)
        script_data.scenes = aligned
        save_script_to_disk(script_data, target_path=job_aligned_path)
        _stamp_alignment(job_audio_path, job_aligned_path, srt_out, aspect_ratio, attempt, voice=voice, repairs=repairs)
        return job_audio_path, aligned, srt_out

    def _run_images_branch(scenes_snapshot: list) -> list[Path]:
        t0 = time.time()
        logger.info("\n>>> [{}/{}] [PARALELO · Imágenes] Buscando y auditando imágenes {} por escena...", job_index, total_jobs, aspect_ratio)
        if args.skip_images:
            return _copy_images(origin / "images" if origin else settings.IMAGES_DIR,
                                job_images_dir, script_data, aspect_ratio)
        imgs = generate_images_for_scenes(
            scenes=scenes_snapshot,
            output_dir=job_images_dir,
            provider=args.image_provider,
            topic=topic,
            aspect_ratio=aspect_ratio,
            visual_contract=getattr(script_data, "visual_contract", None),
            catalog=script_data.archive_catalog,
        )
        if render_engine == "estudio":
            _more_photos(job_images_dir, scenes_snapshot, script_data, aspect_ratio, topic)
            _clips(job_images_dir, scenes_snapshot, script_data, aspect_ratio, topic)
        timings["imagenes"] = round(time.time() - t0, 1)
        return imgs

    if not (args.skip_audio or args.skip_images):
        t_par = time.time()
        scenes_copy = [s.model_copy() for s in script_data.scenes]
        with ThreadPoolExecutor(max_workers=2) as par_exec:
            fut_audio = par_exec.submit(_run_audio_and_align)
            fut_images = par_exec.submit(_run_images_branch, scenes_copy)
            narration_audio, script_data.scenes, subtitles_file = fut_audio.result()
            image_paths = fut_images.result()
        logger.info("\n>>> [{}/{}] [PASO 4/6] Imágenes y audio sincronizados en paralelo ({:.1f}s muro).", job_index, total_jobs, time.time() - t_par)
    else:
        narration_audio, script_data.scenes, subtitles_file = _run_audio_and_align()
        image_paths = _run_images_branch(script_data.scenes)
    if len(image_paths) != len(script_data.scenes) or not image_paths:
        raise ValueError("Faltan imágenes para completar la línea temporal.")
    step_start[0] = time.time()
    voice_metrics = json.loads(subtitles_file.with_suffix(".voice.json").read_text(encoding="utf-8"))
    if not origin:
        try:
            shutil.copy2(job_script_path, settings.SCRIPT_JSON_PATH)
            shutil.copy2(narration_audio, settings.NARRATION_AUDIO_PATH)
            shutil.copy2(job_aligned_path, settings.ALIGNED_SCENES_PATH)
            for suffix in [*voice_metrics["subtitles"], ".voice.json"]:
                shutil.copy2(subtitles_file.with_suffix(suffix), settings.SUBTITLES_SRT_PATH.with_suffix(suffix))
            for img in [*image_paths, job_images_dir / MANIFEST_NAME]:
                shutil.copy2(img, settings.IMAGES_DIR / img.name)
                if img.suffix == ".png":
                    raw = raw_source_path(img)
                    cached = settings.IMAGES_DIR / raw.name
                    if raw.is_file():
                        shutil.copy2(raw, cached)
                    else:
                        cached.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("No se actualizó la caché compartida: {}", exc)
    # Control de calidad visual (FR-12 / FR-14.6): decide qué escenas se fusionan antes del montaje
    contact_sheet = OUTPUT_DIR / "review" / f"{target_video_path.stem}_contact.png"
    gate = run_quality_gate(image_paths, contact_sheet, scenes=script_data.scenes, text_cover=text_cover_for(render_engine),
                            unverified=script_data.unverified)
    quality_report = {}
    actual_seconds = sum(scene.duration or 0 for scene in script_data.scenes)
    if abs(actual_seconds - args.duration_minutes * 60) > args.duration_minutes * 6:
        logger.warning("Duración real {:.1f}s, objetivo {:.1f}s. Revisa NARRATION_WPM para esta voz.",
                       actual_seconds, args.duration_minutes * 60)
    if gate:
        # Se escribe siempre: la interfaz lo usa para revisar y publicar videos ya producidos
        quality_report = {
            "topic": topic,
            "title": script_data.metadata.title,
            "video_path": str(target_video_path),
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "status": "needs_review",
            "pending_render": True,
            "burn_subtitles": not args.no_subtitles,
            "voice_report": voice_metrics,
            "target_duration_s": args.duration_minutes * 60,
            "actual_wpm": round(len(script_data.narration_full.split()) * 60 / max(actual_seconds, 1), 1),
            "media_report": {},
            "reasons": gate.reasons,
            "failing_scenes": sorted(gate.failing_scenes),
            "merged_scenes": {str(k): v for k, v in sorted(gate.merges.items())},
            "contact_sheet": str(contact_sheet),
            "hook_text": hook_for(script_data),
            "closing_question": script_data.closing_question,
            "render_engine": render_engine,
        }
        (job_dir / "quality_report.json").write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")
        if not args.skip_video and not gate.renderable:
            raise ValueError(f"Imágenes pendientes de revisión antes del montaje: {gate.reasons}. Ver {contact_sheet}")
    # Apertura con la imagen de mayor impacto si supera claramente a la escena 1 (FR-17.2)
    opening_image = choose_opening_image(image_paths, load_manifest(image_paths[0].parent), gate.merges,
                                         opening=script_data.scenes[0]) if gate else None

    mark("control_calidad")
    # -------------------------------------------------------------
    # PASO 5: Montaje Audiovisual con Efecto Dinámico (Ruta A FFmpeg / Ruta B Motion HTML)
    # -------------------------------------------------------------
    final_video = target_video_path
    if not args.skip_video:
        version = input_version(job_dir)
        engine_label = {"estudio": "Estudio (motor propio)", "motion_html": "Motion HTML (Ruta B)"}.get(render_engine, "FFmpeg (Ruta A)")
        logger.info("\n>>> [{}/{}] [PASO 5/6] Ensamblando video {} vía {} en zona segura...", job_index, total_jobs, aspect_ratio, engine_label)
        final_video = assemble_video(
            scenes=script_data.scenes,
            image_paths=image_paths,
            merges=gate.merges if gate else None,
            audio_path=narration_audio,
            subtitles_path=subtitles_file,
            output_video_path=target_video_path,
            burn_subtitles=not args.no_subtitles,
            aspect_ratio=aspect_ratio,
            temp_dir=job_temp_dir,
            look=choose_look(getattr(script_data, "visual_contract", None)),
            hook_text=hook_for(script_data),
            closing_question=script_data.closing_question,
            opening_image=opening_image,
            music_mood=getattr(getattr(script_data, "visual_contract", None), "music_mood", "epic_history"),
            category_tag=category_tag_for(getattr(script_data, "visual_contract", None)),
            cta_keyword=getattr(script_data, "cta_keyword", None),
            render_engine=render_engine,
            media_report=quality_report["media_report"],
        )
        stamp_master(quality_report, job_dir, final_video, expected_inputs=version)
        quality_report["status"] = "passed" if gate.passed else "needs_review"
        (job_dir / "quality_report.json").write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")
        if render_engine == "estudio":
            final_review.review(job_dir)
        # Sincronizar copia con video_final.mp4 para conveniencia
        try:
            shutil.copy2(final_video, settings.FINAL_VIDEO_PATH)
        except Exception:
            pass
    else:
        logger.info("Recursos preparados en {}. Sin montaje ni publicación.", job_dir)
        return None

    mark("montaje")
    # -------------------------------------------------------------
    # PASO 6: Copys con IA y Publicación Multi-Plataforma (Shorts, Reels, TikTok)
    # -------------------------------------------------------------
    platforms_to_publish: List[str] = []
    if args.publish_all or "all" in (args.publish_platforms or []):
        platforms_to_publish = ["youtube", "instagram", "tiktok"]
    elif getattr(args, "publish_platforms", None):
        platforms_to_publish = [p.lower() for p in args.publish_platforms]
    elif getattr(args, "upload", False):
        platforms_to_publish = ["youtube"]

    create_social_pack = not getattr(args, "no_social_pack", False)

    # Control de calidad visual previo a publicar (FR-12): bloquea la publicación automática si falla
    if platforms_to_publish and gate:
        approved = gate.passed and not args.require_approval
        images_dir = image_paths[0].parent
        if not gate.passed and gate.unaudited:
            # Falta capacidad de revisión visual (no hay rechazos que lo impidan): se publica más tarde desde la cola
            enqueue({
                "topic": topic,
                "job_dir": str(job_dir),
                "script_path": str(job_aligned_path),
                "images_dir": str(images_dir),
                "audio_path": str(narration_audio),
                "subtitles_path": str(subtitles_file) if subtitles_file else None,
                "burn_subtitles": not args.no_subtitles,
                "aspect_ratio": aspect_ratio,
                "video_path": str(target_video_path),
                "contact_sheet": str(contact_sheet),
                "platforms": platforms_to_publish,
                "privacy": args.privacy,
                "require_approval": args.require_approval,
                "create_social_pack": create_social_pack,
                "llm_provider": args.llm_provider,
                "duration_minutes": actual_seconds / 60,
                "render_engine": render_engine,
            })
            quality_report["status"] = "queued"
            platforms_to_publish = []
            create_social_pack = False
        elif gate.passed and args.require_approval:
            if sys.stdin and sys.stdin.isatty():
                approved = ask_yes_no(
                    f"\nRevisa la hoja de contacto: {contact_sheet}\n"
                    f"Control de calidad: {'SUPERADO' if gate.passed else 'FALLIDO'}. ¿Publicar en {', '.join(platforms_to_publish)}? [s/N]: "
                )
                quality_report["human_decision"] = "approved" if approved else "rejected"
            else:
                logger.warning("Se requiere aprobación humana y no hay terminal interactiva (usa --no-approval para omitirla).")
        if not approved and quality_report["status"] != "queued":
            logger.error("Publicación BLOQUEADA: el video queda marcado 'needs_review'. Solo se genera el paquete local.")
            quality_report["status"] = "needs_review"
            platforms_to_publish = []
        (job_dir / "quality_report.json").write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")

    if final_video.exists() and (create_social_pack or platforms_to_publish):
        if not is_current(quality_report, job_dir, final_video):
            raise RuntimeError("Los recursos cambiaron después del montaje; no se enviará el video.")
        logger.info(
            "\n>>> [{}/{}] [PASO 6/6] Redactando copies optimizados con IA y organizando distribución multi-plataforma...",
            job_index,
            total_jobs,
        )
        pub_results = publish_social(
            topic=topic,
            narration_full=script_data.narration_full,
            video_path=final_video,
            platforms=platforms_to_publish,
            create_social_pack=create_social_pack,
            privacy=args.privacy,
            llm_provider=args.llm_provider,
            duration_minutes=actual_seconds / 60,
            closing_question=script_data.closing_question,
            images_dir=image_paths[0].parent if image_paths else None,
            merged=frozenset(gate.merges) if gate else frozenset(),
            script=script_data,
        )
        if platforms_to_publish:
            save_publication(job_dir, platforms_to_publish, pub_results)
            pub_ok = bool(pub_results) and all((pub_results.get(p) or {}).get("status") in DELIVERED for p in platforms_to_publish)
            if quality_report and pub_ok:
                quality_report["status"] = "published"
                (job_dir / "quality_report.json").write_text(json.dumps(quality_report, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        logger.info(
            "\n>>> [{}/{}] [PASO 6/6] Publicación social omitida (usa --publish-all o --publish para publicar en Shorts, Reels y TikTok).",
            job_index,
            total_jobs,
        )

    mark("publicacion")
    job_elapsed = time.time() - start_time
    report_path = job_dir / "quality_report.json"
    if report_path.exists():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["timings"] = {**timings, "total": round(job_elapsed, 1)}
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Tiempos por paso (s): {}", ", ".join(f"{k}={v}" for k, v in timings.items()))
    file_size_mb = final_video.stat().st_size / (1024 * 1024) if final_video.exists() else 0.0
    logger.success(
        "VIDEO [{}/{}] FINALIZADO CON ÉXITO EN {:.2f}s | Salida: {} ({:.2f} MB)",
        job_index,
        total_jobs,
        job_elapsed,
        final_video.name,
        file_size_mb,
    )
    return final_video


def continue_job(job_dir: Path, args: argparse.Namespace) -> Optional[Path]:
    """Graba y monta un guion ya escrito, con los cambios que hizo el usuario, en su misma carpeta."""
    request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
    args.continue_job, args.aspect_ratio, args.duration_minutes = str(job_dir), request["aspect_ratio"], request["minutes"]
    return execute_single_video_job(request["topic"], args, 1, 1)


def rewrite_scene(job_dir: Path, scene_num: int, text: str, tone: Optional[str] = None, again: bool = False) -> bool:
    """
    Cambia una frase de un video ya hecho, o el tono con que se dice: regraba solo ese pasaje con la misma voz y recoloca los tiempos.
    Con `again` se graba aunque diga lo mismo, porque la voz se equivocó.
    Si algo falla, el trabajo queda como estaba. Después hay que volver a montar el video.
    """
    report, script, report_path = _load_job_context(job_dir)
    checks = report.get("voice_report") or {}
    voice = checks.get("voice") or {}
    if not voice.get("provider"):
        raise ValueError("Este video es de una versión anterior y no se guardó con qué voz se grabó: no se puede cambiar una sola frase.")
    if not 1 <= scene_num <= len(script.scenes):
        raise ValueError(f"La escena {scene_num} no existe.")
    n, total = scene_num - 1, len(script.scenes)
    old = script.scenes[n].model_copy()
    edited = apply_edits(script, {str(scene_num): text})
    if len(script.scenes) != total:
        raise ValueError("La frase no puede quedar vacía ni repetir otra del guion.")
    if tone is not None and tone not in ("", *direction.TONES):
        raise ValueError(f"No conozco el tono «{tone}».")
    said = script.scenes[n].tone or ""
    if tone is not None:
        script.scenes[n].tone = tone or None
    if not edited and not again and (tone is None or tone == said):
        logger.info("La escena {} ya decía eso.", scene_num)
        return True
    edited = polish_edits(script, edited)
    manifest = load_manifest(job_dir / "images")
    aspect_ratio = manifest.get("aspect_ratio") or "9:16"
    passage = Passage(n, n, (old.start_time,) * 2, (old.end_time,) * 2 if scene_num < total else None)
    audio, srt, aligned_path = job_dir / "audio/narration.mp3", job_dir / "subtitles/subtitles.srt", job_dir / "aligned_scenes.json"

    logger.info("Regrabando la escena {} con la misma voz...", scene_num)
    with TemporaryDirectory(dir=job_dir) as tmp, ThreadPoolExecutor(max_workers=1) as checker:
        checking = checker.submit(recheck, script, edited)
        take = Path(shutil.copy2(audio, Path(tmp) / audio.name))
        repair_narration(take, script.scenes, [passage], _same_voice(voice))
        aligned, new_srt, repairs = _align_or_repair(take, script.scenes, Path(tmp) / srt.name, aspect_ratio, voice)
        checking.result()
        # A partir de aquí ya no puede fallar la grabación: se cambia todo a la vez.
        _invalidate_master(report, report_path)
        save_script_to_disk(script, target_path=job_dir / "script.json")
        script.scenes = aligned
        save_script_to_disk(script, target_path=aligned_path)
        take.replace(audio)
        for file in new_srt.parent.glob("subtitles.*"):
            file.replace(srt.parent / file.name)
    entry = manifest["scenes"].get(str(scene_num))
    if entry and entry.get("prompt_sig") == _prompt_signature(old, aspect_ratio):
        # La foto la ha visto quien cambia la frase: sigue siendo la suya.
        entry["prompt_sig"] = _prompt_signature(script.scenes[n], aspect_ratio)
    if entry:
        more_photos.recheck(entry, script.scenes[n], report.get("topic") or "")
        save_manifest(job_dir / "images", manifest)
    report["voice_report"] = _stamp_alignment(audio, aligned_path, srt, aspect_ratio, checks.get("retries", 0), voice=voice,
                                              repairs=[*checks.get("repairs", []), [scene_num, scene_num], *repairs])
    _refresh_job_gate_and_report(job_dir, script, report, report_path)
    final_review.settle(job_dir, line=scene_num)
    logger.success("Escena {} cambiada. Vuelve a montar el video para verla.", scene_num)
    return True


def fix_spelling_job(job_dir: Path) -> bool:
    """Corrige en los textos de un video ya hecho las faltas que señaló el revisor. La voz no cambia: solo lo que se lee."""
    report, script, report_path = _load_job_context(job_dir)
    notes = json.loads((job_dir / final_review.FILE).read_text(encoding="utf-8"))["findings"]
    found = {n["wrong"]: n["right"] for n in notes if n["kind"] == "spelling"}
    if not found:
        logger.info("No hay faltas que corregir.")
        return True
    _invalidate_master(report, report_path)
    aligned_path, srt = job_dir / "aligned_scenes.json", job_dir / "subtitles/subtitles.srt"
    for path in (job_dir / "script.json", aligned_path):
        saved = ScriptOutput.model_validate_json(path.read_text(encoding="utf-8"))
        spelling.fix_script(saved, found)
        save_script_to_disk(saved, target_path=path)
    for path in (*srt.parent.glob("subtitles.srt"), *srt.parent.glob("subtitles.ass"), *srt.parent.glob("subtitles.blocks.json"), *(job_dir / "estudio").glob("ajustes.json")):
        path.write_text(spelling.fix(path.read_text(encoding="utf-8"), found), encoding="utf-8")
    script = ScriptOutput.model_validate_json(aligned_path.read_text(encoding="utf-8"))
    aspect_ratio = load_manifest(job_dir / "images").get("aspect_ratio") or "9:16"
    checks = report.get("voice_report") or {}
    metrics = srt.with_suffix(".voice.json")
    if not metrics.is_file():
        metrics.write_text(json.dumps(checks), encoding="utf-8")
    report["voice_report"] = _stamp_alignment(job_dir / "audio/narration.mp3", aligned_path, srt, aspect_ratio, checks.get("retries", 0),
                                              voice=checks.get("voice"), repairs=checks.get("repairs", []))
    report["title"] = spelling.fix(report.get("title"), found)
    report["pending_render"] = True
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _refresh_job_gate_and_report(job_dir, script, report, report_path)
    final_review.settle(job_dir, spelling=True)
    logger.success("Textos corregidos: {}. Vuelve a montar el video para verlos.", ", ".join(found.values()))
    return True


def execute_pipeline(args: argparse.Namespace) -> List[Path]:
    """Ejecuta el ciclo de vida del pipeline para uno o múltiples videos (modo Batch)."""
    overall_start = time.time()
    topics = extract_topics(args)
    if args.resume_from and not args.topics_file and not args.topic:
        saved = json.loads((Path(args.resume_from) / "quality_report.json").read_text(encoding="utf-8"))
        topics = [saved["topic"]]
    total_jobs = len(topics)

    logger.info("=" * 70)
    logger.info("PIPELINE DE AUTOMATIZACIÓN MULTIMEDIA (BATCH & VERTICAL)")
    logger.info("Total de videos a procesar: {}", total_jobs)
    logger.info("Formato seleccionado: {} ({}x{})", args.aspect_ratio, *settings.get_dimensions(args.aspect_ratio))
    for i, t in enumerate(topics, start=1):
        logger.info("  {}. {}", i, t)
    logger.info("=" * 70)

    # Modo Dry-Run (validación de configuración sin consumo de recursos)
    if args.dry_run:
        logger.info("[DRY RUN] Verificando configuración y disponibilidad de dependencias...")
        logger.info("LLM Provider: {} (Key configurada: {})", args.llm_provider, bool(settings.GEMINI_API_KEY or settings.DEEPSEEK_API_KEY))
        logger.info("TTS Provider: {} (ElevenLabs Key: {})", args.tts_provider, bool(settings.ELEVENLABS_API_KEY))
        logger.info("Whisper Model: {} on {}", settings.WHISPER_MODEL, settings.WHISPER_DEVICE)
        logger.info("Image Provider: {} (Image Key: {})", args.image_provider, bool(settings.IMAGE_API_KEY))
        logger.info("Escala: {} ({}x{}) @ {}fps", args.aspect_ratio, *settings.get_dimensions(args.aspect_ratio), settings.OUTPUT_FPS)
        logger.info("Render Engine: {}", normalize_render_engine(getattr(args, "render_engine", None) or settings.RENDER_ENGINE))
        logger.info("Publicación Social: Todo={} (Plataformas: {}, Pack Local: {})", bool(args.publish_all), args.publish_platforms, not args.no_social_pack)
        logger.info("Buffer Publisher: Token Configurado={} (Modo: {})", bool(settings.BUFFER_ACCESS_TOKEN), settings.BUFFER_SHARE_MODE)
        logger.info("Subida a YouTube: {} (Privacidad: {})", bool(args.upload or args.publish_all), args.privacy)
        logger.success("[DRY RUN] Plan de ejecución verificado correctamente para {} video(s).", total_jobs)
        return []

    if args.clean:
        clean_temp_workspace()

    produced_videos: List[Path] = []
    for idx, topic in enumerate(topics, start=1):
        try:
            video_path = execute_single_video_job(topic, args, job_index=idx, total_jobs=total_jobs)
            if video_path is not None:
                produced_videos.append(video_path)
        except Exception as e:
            logger.exception("Error procesando video [{}/{} - '{}']: {}", idx, total_jobs, topic, e)
            if total_jobs == 1:
                raise e
            logger.warning("Continuando con los siguientes videos del lote...")

    overall_elapsed = time.time() - overall_start
    logger.info("\n" + "=" * 70)
    logger.success("PROCESAMIENTO FINALIZADO: {} DE {} VIDEO(S) GENERADOS CON ÉXITO ({:.2f}s)", len(produced_videos), total_jobs, overall_elapsed)
    for idx, v in enumerate(produced_videos, start=1):
        mb = v.stat().st_size / (1024 * 1024) if v.exists() else 0.0
        logger.success("  {}. {} ({:.2f} MB)", idx, v, mb)
    logger.info("=" * 70)
    return produced_videos


def build_parser() -> argparse.ArgumentParser:
    """Configura los argumentos de línea de comandos."""
    parser = argparse.ArgumentParser(
        description="Pipeline 100%% Automatizado de Creación Audiovisual (Shorts, Reels, TikTok y Horizontal)",
    )
    parser.add_argument(
        "--topic",
        nargs="+",
        type=str,
        default=None,
        help="Uno o varios temas para generar videos; cada valor es un tema completo y puede llevar comas (ej: --topic 'Tema 1' 'Tema 2, 1822')",
    )
    parser.add_argument(
        "--topics-file",
        type=str,
        default=None,
        help="Ruta a un archivo .txt con un tema por línea para generación masiva en lote (Batch)",
    )
    parser.add_argument(
        "--aspect-ratio",
        type=str,
        choices=["9:16", "16:9"],
        default=settings.DEFAULT_ASPECT_RATIO,
        help="Escala de aspecto visual: 9:16 (Vertical Shorts/TikTok/Reels 1080x1920) o 16:9 (Panorámico 1920x1080). Default: 9:16",
    )
    parser.add_argument(
        "--render-engine",
        type=str,
        choices=["estudio", "motion_html", "ffmpeg"],
        default=None,
        help="Motor de montaje: estudio (propio, por defecto: cámara 3D, mapas y sonido), motion_html (Ruta B) o ffmpeg (Ruta A).",
    )
    parser.add_argument(
        "--duration-minutes",
        type=float,
        default=settings.DEFAULT_DURATION_MINUTES,
        help="Duración estimada de cada video en minutos (ej: 2.0 a 3.0 para videos largos, default: 2.5 min)",
    )
    parser.add_argument(
        "--target-words",
        type=int,
        default=None,
        help="Cantidad objetivo explícita de palabras para el guion (ej: 140 para Shorts de 1 min, 500 para 3.5 min)",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=str(settings.OUTPUT_DIR),
        help="Directorio donde se acumulan los videos generados sin sobreescribirse (Default: output/)",
    )
    parser.add_argument(
        "--output-name",
        type=str,
        default=None,
        help="Nombre de archivo específico para el video final (solo cuando se procesa un único tema)",
    )
    parser.add_argument(
        "--llm-provider",
        type=str,
        choices=["gemini", "deepseek"],
        default=settings.LLM_PROVIDER,
        help="Proveedor para la generación del guion y prompts",
    )
    parser.add_argument(
        "--tts-provider",
        type=str,
        choices=["gemini", "elevenlabs", "edge-tts"],
        default=settings.TTS_PROVIDER,
        help="Motor de síntesis de voz (gemini: nativo y expresivo, elevenlabs, edge-tts)",
    )
    parser.add_argument(
        "--tts-voice",
        type=str,
        default=None,
        help="Voz específica para el sintetizador (ej. 'Puck', 'Charon', 'Aoede', 'Fenrir' en Gemini, o 'es-MX-DaliaNeural' en Edge-TTS)",
    )
    parser.add_argument(
        "--image-provider",
        type=str,
        choices=["imagen", "fal", "replicate", "stability", "pollinations", "pexels"],
        default=settings.IMAGE_PROVIDER,
        help="Proveedor para generar o descargar imágenes coherentes",
    )
    parser.add_argument(
        "--resume-from", metavar="CARPETA",
        help="Origen aislado para --skip-script y otros pasos omitidos. Se crea un trabajo nuevo.",
    )
    parser.add_argument(
        "--skip-script",
        action="store_true",
        help="Omitir generación de guion y usar assets/script.json existente",
    )
    parser.add_argument(
        "--skip-audio",
        action="store_true",
        help="Omitir síntesis de voz y usar assets/audio/narration.mp3 existente",
    )
    parser.add_argument(
        "--skip-alignment",
        action="store_true",
        help="Omitir detección de pausas y alineación con Whisper",
    )
    parser.add_argument(
        "--skip-images",
        action="store_true",
        help="Omitir generación de imágenes y usar assets/images/ existentes",
    )
    parser.add_argument(
        "--skip-video",
        action="store_true",
        help="Omitir renderizado del video final",
    )
    parser.add_argument(
        "--no-subtitles",
        action="store_true",
        help="No quemar subtítulos en el video final",
    )
    parser.add_argument(
        "--upload",
        action="store_true",
        help="Subir los videos finales automáticamente a YouTube vía API v3",
    )
    parser.add_argument(
        "--publish",
        "--publish-all",
        dest="publish_all",
        action="store_true",
        help="Generar copies/hashtags con IA y distribuir simultáneamente a YouTube Shorts, Instagram Reels y TikTok",
    )
    parser.add_argument(
        "--publish-platforms",
        nargs="+",
        choices=["youtube", "instagram", "tiktok", "facebook", "all"],
        default=None,
        help="Especificar redes para publicación (ej: --publish-platforms youtube instagram)",
    )
    parser.add_argument(
        "--publish-at",
        type=str,
        default=None,
        metavar="AAAA-MM-DDTHH:MM",
        help="Fecha y hora local para programar --publish-job en lugar de publicar al momento",
    )
    parser.add_argument(
        "--sync-results",
        action="store_true",
        help="Preguntar a cada red qué pasó con lo publicado: estado real, enlace y cifras",
    )
    parser.add_argument(
        "--cancel-post",
        nargs=2,
        default=None,
        metavar=("CARPETA", "RED"),
        help="Quitar de Buffer una publicación programada que aún no ha salido",
    )
    parser.add_argument(
        "--suggest-topics",
        action="store_true",
        help="Buscar temas parecidos a los que mejor han funcionado, con artículo y fotos comprobados",
    )
    parser.add_argument(
        "--day",
        nargs="+",
        default=None,
        metavar=("ORDEN", "DATO"),
        help="Videos del día: «plan N» elige temas, tipos y horas; «swap ID» cambia un tema; «add CARPETA» reparte uno ya hecho; «retime» corrige las horas pasadas",
    )
    parser.add_argument(
        "--publish-day",
        action="store_true",
        help="Programar los videos del día que ya tienen el visto bueno, cada uno a su hora (usar con --publish-platforms)",
    )
    parser.add_argument(
        "--plan-item",
        default=None,
        metavar="ID",
        help="Video del día al que corresponde este encargo (lo usa la aplicación)",
    )
    parser.add_argument(
        "--connect-youtube",
        action="store_true",
        help="Dar permiso una vez para publicar en tu canal de YouTube sin pasar por Buffer",
    )
    parser.add_argument(
        "--process-queue",
        action="store_true",
        help="Procesar la cola de publicación diferida (output/queue/): re-auditar, re-montar y publicar lo que pase el control",
    )
    parser.add_argument(
        "--format",
        choices=list(FORMATS),
        default="historia",
        help="Tipo de video: historia, quien («¿Quién soy?»), mito («Mito o verdad») o ranking (cuenta atrás)",
    )
    parser.add_argument(
        "--review-script",
        action="store_true",
        help="Parar cuando el guion esté escrito, para leerlo y corregirlo antes de grabar la voz",
    )
    parser.add_argument(
        "--continue-job",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Grabar y montar un guion ya escrito, con los cambios de revision.json",
    )
    parser.add_argument(
        "--rewrite-scene",
        nargs=2,
        default=None,
        metavar=("CARPETA", "ESCENA"),
        help="Cambiar una frase de un video ya hecho y regrabar solo ese pasaje (usar junto con --text)",
    )
    parser.add_argument(
        "--text",
        type=str,
        default="",
        help="Frase nueva para --rewrite-scene",
    )
    parser.add_argument("--again", action="store_true", help="Con --rewrite-scene, grabar otra vez la misma frase")
    parser.add_argument(
        "--tone",
        type=str,
        default=None,
        choices=["", *direction.TONES],
        help="Tono con el que se dice la frase de --rewrite-scene; vacío, sin ninguno. Si no se indica, el que tenía",
    )
    parser.add_argument(
        "--repair-job",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Rehacer solo las escenas rechazadas de un video ya producido y volver a montarlo (usado por la interfaz)",
    )
    parser.add_argument(
        "--replace-scene",
        nargs=2,
        default=None,
        metavar=("CARPETA", "ESCENA"),
        help="Reemplazar una escena por una imagen local (usar junto con --image-file)",
    )
    parser.add_argument(
        "--image-file",
        type=str,
        default=None,
        help="Ruta del archivo de imagen local para --replace-scene",
    )
    parser.add_argument(
        "--search-scene",
        nargs=2,
        default=None,
        metavar=("CARPETA", "ESCENA"),
        help="Buscar o generar con IA una imagen nueva para una escena (usar junto con --query)",
    )
    parser.add_argument(
        "--query",
        type=str,
        default="",
        help="Consulta de búsqueda o descripción para --search-scene",
    )
    parser.add_argument(
        "--use-ai",
        action="store_true",
        help="Generar la escena con IA (Cloudflare Workers AI) en --search-scene",
    )
    parser.add_argument(
        "--clip",
        action="store_true",
        help="Buscar un clip de video en lugar de una foto en --search-scene",
    )
    parser.add_argument(
        "--state",
        type=str,
        default=None,
        help="Con --suggest-topics: buscar personas del siglo XX de ese estado de Venezuela que la gente pudo conocer",
    )
    parser.add_argument(
        "--more-starts",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Escribir otras dos maneras de empezar un video ya hecho",
    )
    parser.add_argument(
        "--use-start",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Empezar un video de otra manera: primera frase (--text), titular (--hook) y foto (--photo)",
    )
    parser.add_argument("--hook", type=str, default="", help="Titular para --use-start")
    parser.add_argument("--photo", type=str, default="", help="Foto con la que abre el video, para --use-start («3», «3b»)")
    parser.add_argument(
        "--add-sounds",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Elegir sonidos de fondo para un video ya hecho",
    )
    parser.add_argument(
        "--new-opening",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Crear otra versión de un video con otra primera frase y otro titular, para comparar cuál retiene más",
    )
    parser.add_argument(
        "--publish-trial",
        nargs=2,
        default=None,
        metavar=("CARPETA", "CARPETA"),
        help="Publicar las dos versiones en Instagram como Reels de prueba: las ve primero quien no sigue la cuenta",
    )
    parser.add_argument(
        "--sync-channels",
        action="store_true",
        help="Comprobar qué redes están conectadas en Buffer",
    )
    parser.add_argument(
        "--sync-comments",
        action="store_true",
        help="Leer los comentarios nuevos de los videos y preparar una respuesta para los que la merecen; no publica nada",
    )
    parser.add_argument(
        "--reply-comments",
        action="store_true",
        help="Publicar las respuestas a comentarios que el usuario aprobó en la aplicación",
    )
    parser.add_argument(
        "--answer-comments",
        action="store_true",
        help="Una ronda de respuestas solas, si está encendido en la aplicación: lee lo nuevo y publica las que dos IA dan por buenas",
    )
    parser.add_argument(
        "--add-idea",
        nargs=2,
        metavar=("TEMA", "MOTIVO"),
        help="Guardar un tema en la lista de ideas, si tiene artículo y fotos suficientes",
    )
    parser.add_argument(
        "--more-photos",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Añadir a un video ya hecho más fotos distintas en las escenas donde quepan",
    )
    parser.add_argument(
        "--review-video",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Mirar el video terminado de un trabajo y anotar las fotos que no encajan y las faltas de ortografía",
    )
    parser.add_argument(
        "--fix-spelling",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Corregir en los textos de un video las faltas que señaló el revisor, sin volver a grabar la voz",
    )
    parser.add_argument(
        "--reassemble-job",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Re-montar rápidamente el video de un trabajo existente usando sus imágenes actuales",
    )
    parser.add_argument(
        "--publish-job",
        type=str,
        default=None,
        metavar="CARPETA",
        help="Publicar un video ya producido a partir de su carpeta de trabajo (jobs/...), usado por la interfaz",
    )
    parser.add_argument(
        "--publish-unreviewed",
        action="store_true",
        help="Publicar aunque el control de calidad no esté superado; lo usa la interfaz tras la confirmación expresa del usuario",
    )
    parser.add_argument(
        "--no-approval",
        dest="require_approval",
        action="store_false",
        help="Publicar sin confirmación humana si el control de calidad visual se supera (por defecto se pide confirmación)",
    )
    parser.add_argument(
        "--no-social-pack",
        action="store_true",
        help="No generar el paquete local con video, textos y manifiesto en output/social_packages/",
    )
    parser.add_argument(
        "--privacy",
        type=str,
        choices=["private", "unlisted", "public"],
        default=settings.YOUTUBE_PRIVACY_STATUS,
        help="Estado de privacidad para el video en YouTube",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verificar configuración y rutas sin consumir créditos ni procesar video",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Limpiar solo los intermedios de montaje; conserva la caché y los trabajos",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.sync_results:
            publications.sync_channels()
            summary = publications.sync(JOBS_DIR)
            audience.sync(JOBS_DIR)
            logger.success("Publicaciones comprobadas: {}. Nuevos fallos: {}.", summary["checked"], len(summary["failed"]))
            return
        if args.sync_channels:
            publications.sync_channels(every_h=0)
            return
        if args.cancel_post:
            publications.unschedule(Path(args.cancel_post[0]), args.cancel_post[1])
            return
        if args.suggest_topics:
            suggest_people(JOBS_DIR, args.state) if args.state else suggest(JOBS_DIR)
            return
        if args.sync_comments:
            comments.sync(JOBS_DIR)
            return
        if args.reply_comments:
            comments.send()
            return
        if args.answer_comments:
            comments.answer_alone(JOBS_DIR)
            return
        if args.add_idea:
            add_idea(args.add_idea[0], args.add_idea[1])
            return
        if args.day:
            daily.run(args.day, JOBS_DIR)
            return
        if args.publish_day:
            sys.exit(0 if publish_day(args.publish_platforms or ["instagram", "tiktok"], args.privacy, args.llm_provider) else 1)
        if args.connect_youtube:
            logger.success("YouTube conectado: {}", youtube_uploader.connect())
            return
        if args.process_queue:
            process_queue(publish_queued, require_approval=args.require_approval)
            return
        if args.continue_job:
            continue_job(Path(args.continue_job), args)
            return
        if args.rewrite_scene:
            sys.exit(0 if rewrite_scene(Path(args.rewrite_scene[0]), int(args.rewrite_scene[1]), args.text, args.tone, args.again) else 1)
        if args.repair_job:
            sys.exit(0 if repair_job(Path(args.repair_job), render_engine=args.render_engine) else 2)
        if args.replace_scene:
            if not args.image_file:
                logger.error("Debes indicar --image-file junto con --replace-scene.")
                sys.exit(1)
            sys.exit(0 if replace_scene_image(Path(args.replace_scene[0]), int(args.replace_scene[1]), Path(args.image_file)) else 1)
        if args.search_scene and args.clip:
            sys.exit(0 if search_scene_clip(Path(args.search_scene[0]), int(args.search_scene[1]), args.query) else 1)
        if args.search_scene:
            sys.exit(0 if search_scene_image(Path(args.search_scene[0]), int(args.search_scene[1]), args.query, use_ai=args.use_ai) else 1)
        if args.more_photos:
            sys.exit(0 if add_more_photos(Path(args.more_photos)) else 1)
        if args.review_video:
            sys.exit(1 if final_review.review(Path(args.review_video)).get("error") else 0)
        if args.fix_spelling:
            sys.exit(0 if fix_spelling_job(Path(args.fix_spelling)) else 1)
        if args.reassemble_job:
            sys.exit(0 if reassemble_job(Path(args.reassemble_job), render_engine=args.render_engine) else 2)
        if args.more_starts:
            more_starts(Path(args.more_starts))
            return
        if args.use_start:
            use_start(Path(args.use_start), args.text, args.hook, args.photo)
            return
        if args.add_sounds:
            sys.exit(0 if add_sounds(Path(args.add_sounds)) else 1)
        if args.new_opening:
            make_variant(Path(args.new_opening))
            return
        if args.publish_trial:
            sys.exit(0 if publish_trial([Path(p) for p in args.publish_trial]) else 1)
        if args.publish_job:
            platforms = args.publish_platforms or ["all"]
            if "all" in platforms:
                platforms = ["youtube", "instagram", "tiktok"]
            ok = publish_job(Path(args.publish_job), platforms, args.privacy, args.llm_provider, allow_unreviewed=args.publish_unreviewed,
                             publish_at=parse_publish_at(args.publish_at) if args.publish_at else None)
            sys.exit(0 if ok else 1)
        execute_pipeline(args)
    except KeyboardInterrupt:
        logger.warning("\nOperación cancelada por el usuario.")
        sys.exit(130)
    except Exception as e:
        logger.exception("Error crítico durante la ejecución del pipeline: {}", e)
        sys.exit(1)


if __name__ == "__main__":
    main()

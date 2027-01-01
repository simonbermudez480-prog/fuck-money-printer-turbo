"""Script comparativo A vs B sobre la misma historia de Napoleón (16s, cero llamadas a API)."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from prototypes.ruta_b_motion.render_prototype import render_html_motion_video
from src.audio_processor import (
    _build_non_overlapping_blocks,
    generate_ground_truth_subtitles_srt,
    generate_karaoke_subtitles_ass,
)
from src.script_generator import (
    Scene,
    ScriptOutput,
    VideoMetadata,
    VisualContract,
    category_tag_for,
    hook_for,
    timeline_nodes_for,
)
from src.sound_design import mix_narration_with_sound_design
from src.video_assembler import assemble_video


OUT_DIR = Path(__file__).resolve().parent / "out"
STAGED_DIR = OUT_DIR / "staged_images"
SCREENSHOTS_DIR = ROOT / "screenshots"


def _crop_to_file(src: Path, dst: Path, box: tuple[int, int, int, int]) -> Path:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        cropped = im.convert("RGB").crop(box)
        cropped.save(dst, quality=95)
    return dst


def _slice_audio_16s(src_mp3: Path, dst_wav: Path, duration: float = 16.0) -> Path:
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src_mp3),
        "-t",
        f"{duration:.2f}",
        "-af",
        f"afade=t=out:st={duration - 0.6:.2f}:d=0.6",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(dst_wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    _ = proc
    return dst_wav


def _build_demo_script_and_words() -> tuple[ScriptOutput, list[dict]]:
    scenes = [
        Scene(
            scene_id=1,
            narration_text="París, mil setecientos noventa y nueve: un joven general toma el poder.",
            visual_prompt="Pintura histórica neoclásica de Napoleón joven entrando en París en 1799.",
            shot_type="wide_establishing",
            start_time=0.0,
            end_time=4.0,
            duration=4.0,
            location_date_tag="PARÍS · 1799",
            highlight_word="poder",
            stat_callout="1799 · GOLPE DECISIVO",
            narrative_beat="stakes",
        ),
        Scene(
            scene_id=2,
            narration_text="Cinco años después se corona emperador frente a toda Europa.",
            visual_prompt="Ceremonia imperial solemne en Notre Dame en 1804 bajo iluminación barroca.",
            shot_type="medium_action",
            start_time=4.0,
            end_time=8.0,
            duration=4.0,
            location_date_tag="NOTRE DAME · 1804",
            highlight_word="emperador",
            stat_callout="1804 · CORONACIÓN",
            narrative_beat="curiosity",
        ),
        Scene(
            scene_id=3,
            narration_text="Pero su ambición convirtió la república en un imperio en guerra.",
            visual_prompt="Retrato épico de campaña europea entre humo de cañón y estandartes.",
            shot_type="portrait_detail",
            start_time=8.0,
            end_time=12.2,
            duration=4.2,
            location_date_tag="EUROPA · 1805",
            highlight_word="imperio",
            stat_callout="3-6M · BAJAS EN GUERRA",
            narrative_beat="twist",
        ),
        Scene(
            scene_id=4,
            narration_text="Acabó desterrado en una isla remota. ¿Héroe o tirano?",
            visual_prompt="Vista crepuscular de la isla volcánica de Santa Elena sobre el Atlántico.",
            shot_type="climactic_panorama",
            start_time=12.2,
            end_time=16.0,
            duration=3.8,
            location_date_tag="SANTA ELENA · 1821",
            highlight_word="tirano",
            stat_callout="1821 · EXILIO FINAL",
            narrative_beat="payoff",
        ),
    ]

    script = ScriptOutput(
        metadata=VideoMetadata(
            title="¿Genio o tirano? El ascenso y caída de Napoleón",
            description="Crónica visual de 16 segundos sobre el ascenso imperial y el exilio de Napoleón.",
            tags=["historia", "napoleon", "documental"],
        ),
        hook_text="De general a emperador... y al exilio.",
        closing_question="¿Genio militar o tirano ambicioso?",
        cta_keyword="CRONICA",
        narration_full=" ".join(sc.narration_text for sc in scenes),
        visual_contract=VisualContract(
            era_setting="Francia napoleónica y Europa imperial (1799-1821)",
            art_style="Óleo neoclásico histórico con acabado museístico",
            color_palette="Obsidiana, oro antiguo y marfil",
            lighting_atmosphere="Claroscuro dramático de galería europea",
            character_anchor="Napoleón Bonaparte, joven general con bicornio y casaca imperial",
            shot_progression_rules="Alternancia de planos generales de París a retratos intensos y exilio marino",
            music_mood="epic_history",
            category_tag="HISTORIA",
        ),
        scenes=scenes,
    )

    timed_segments = [
        ("París,", 0.12, 0.55),
        ("mil", 0.55, 0.80),
        ("setecientos", 0.80, 1.32),
        ("noventa", 1.32, 1.72),
        ("y", 1.72, 1.85),
        ("nueve:", 1.85, 2.22),
        ("un", 2.28, 2.46),
        ("joven", 2.46, 2.86),
        ("general", 2.86, 3.28),
        ("toma", 3.28, 3.55),
        ("el", 3.55, 3.68),
        ("poder.", 3.68, 3.96),
        ("Cinco", 4.10, 4.48),
        ("años", 4.48, 4.80),
        ("después", 4.80, 5.26),
        ("se", 5.26, 5.44),
        ("corona", 5.44, 5.90),
        ("emperador", 5.90, 6.56),
        ("frente", 6.60, 6.96),
        ("a", 6.96, 7.10),
        ("toda", 7.10, 7.42),
        ("Europa.", 7.42, 7.90),
        ("Pero", 8.10, 8.38),
        ("su", 8.38, 8.54),
        ("ambición", 8.54, 9.06),
        ("convirtió", 9.06, 9.56),
        ("la", 9.56, 9.72),
        ("república", 9.72, 10.30),
        ("en", 10.34, 10.50),
        ("un", 10.50, 10.66),
        ("imperio", 10.66, 11.24),
        ("en", 11.24, 11.42),
        ("guerra.", 11.42, 12.02),
        ("Acabó", 12.26, 12.66),
        ("desterrado", 12.66, 13.26),
        ("en", 13.26, 13.42),
        ("una", 13.42, 13.62),
        ("isla", 13.62, 13.94),
        ("remota.", 13.94, 14.38),
        ("¿Héroe", 14.52, 14.98),
        ("o", 14.98, 15.16),
        ("tirano?", 15.16, 15.82),
    ]
    whisper_segments = [
        {"text": w, "start": s, "end": e, "words": [{"word": w, "start": s, "end": e}]}
        for w, s, e in timed_segments
    ]
    return script, whisper_segments


def _extract_frame(video_path: Path, t: float, out_png: Path) -> Path:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{t:.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        str(out_png),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True)
    return out_png


def _build_contact_sheet(pairs: list[tuple[str, Path, Path]], out_path: Path) -> Path:
    cell_w, cell_h = 360, 640
    pad = 24
    header_h = 110
    subhdr_h = 46
    cols = len(pairs)
    canvas_w = pad * (cols + 1) + cell_w * cols
    canvas_h = header_h + subhdr_h * 2 + cell_h * 2 + pad * 3
    sheet = Image.new("RGB", (canvas_w, canvas_h), (9, 12, 18))
    draw = ImageDraw.Draw(sheet)

    try:
        title_font = ImageFont.truetype(r"C:\Windows\Fonts\georgiab.ttf", 26)
        sub_font = ImageFont.truetype(r"C:\Windows\Fonts\bahnschrift.ttf", 22)
    except OSError:
        title_font = ImageFont.load_default()
        sub_font = ImageFont.load_default()

    draw.text(
        (pad, 26),
        "FASE 28 · RUTA A (Pillow + FFmpeg) vs RUTA B (HTML/CSS/SVG + Edge)",
        fill=(244, 217, 122),
        font=title_font,
    )
    draw.text(
        (pad, 68),
        "Misma historia (16s), mismo audio SFX y misma identidad Obsidiana y Oro Antiguo",
        fill=(212, 220, 230),
        font=sub_font,
    )

    y_row_a = header_h
    y_row_b = header_h + subhdr_h + cell_h + pad

    for idx, (label, path_a, path_b) in enumerate(pairs):
        x = pad + idx * (cell_w + pad)
        draw.text((x, y_row_a + 10), f"RUTA A · {label}", fill=(238, 246, 250), font=sub_font)
        with Image.open(path_a) as im_a:
            thumb_a = im_a.convert("RGB").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            sheet.paste(thumb_a, (x, y_row_a + subhdr_h))
        draw.rectangle(
            [x, y_row_a + subhdr_h, x + cell_w - 1, y_row_a + subhdr_h + cell_h - 1],
            outline=(212, 175, 55),
            width=2,
        )

        draw.text((x, y_row_b + 10), f"RUTA B · {label}", fill=(244, 217, 122), font=sub_font)
        with Image.open(path_b) as im_b:
            thumb_b = im_b.convert("RGB").resize((cell_w, cell_h), Image.Resampling.LANCZOS)
            sheet.paste(thumb_b, (x, y_row_b + subhdr_h))
        draw.rectangle(
            [x, y_row_b + subhdr_h, x + cell_w - 1, y_row_b + subhdr_h + cell_h - 1],
            outline=(244, 217, 122),
            width=2,
        )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path)
    return out_path


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Stage 4 clean non-letterboxed images from cached assets
    img1 = _crop_to_file(ROOT / "assets/images/scene_001.png", STAGED_DIR / "scene_01.jpg", (0, 578, 1080, 1341))
    img2 = _crop_to_file(ROOT / "assets/images/scene_002.png", STAGED_DIR / "scene_02.jpg", (0, 602, 1080, 1317))
    img3 = _crop_to_file(ROOT / "assets/images/scene_003.png", STAGED_DIR / "scene_03.jpg", (0, 260, 1080, 1140))
    img4 = _crop_to_file(ROOT / "screenshots/fase23_padilla_02_badge.png", STAGED_DIR / "scene_04.jpg", (0, 601, 1080, 1217))
    image_paths = [img1, img2, img3, img4]

    # 2. Prepare 16s mixed audio with callout_tick SFX (.m4a for clean AAC container)
    raw_wav = _slice_audio_16s(ROOT / "assets/audio/narration.mp3", OUT_DIR / "narration_16s.wav", 16.0)
    mixed_m4a = OUT_DIR / "mixed_16s.m4a"
    mix_narration_with_sound_design(
        narration_path=raw_wav,
        output_path=mixed_m4a,
        mood="epic_history",
        quick_open_at=0.85,
        chapter_times=[0.2, 4.0, 8.0],
        transition_times=[4.0, 8.0, 12.2],
        closing_at=12.4,
        callout_times=[4.2, 8.2],
    )

    # 3. Shared script + subtitles
    script, whisper_segments = _build_demo_script_and_words()
    srt_path = OUT_DIR / "subtitles.srt"
    ass_path = OUT_DIR / "subtitles.ass"
    generate_ground_truth_subtitles_srt(script.scenes, whisper_segments, srt_path)
    generate_karaoke_subtitles_ass(script.scenes, whisper_segments, ass_path, aspect_ratio="9:16")

    # 4. Render Ruta A (Production Python + Pillow + FFmpeg)
    video_a = OUT_DIR / "comparativa_ruta_a_ffmpeg.mp4"
    t0_a = time.perf_counter()
    assemble_video(
        scenes=script.scenes,
        image_paths=image_paths,
        audio_path=raw_wav,
        subtitles_path=srt_path,
        output_video_path=video_a,
        burn_subtitles=True,
        aspect_ratio="9:16",
        temp_dir=OUT_DIR / "temp_a",
        look="painterly_warm",
        hook_text=hook_for(script),
        closing_question=script.closing_question,
        music_mood="epic_history",
        category_tag=category_tag_for(script.visual_contract),
        cta_keyword=script.cta_keyword,
    )
    ruta_a_seconds = round(time.perf_counter() - t0_a, 2)
    ruta_a_bytes = video_a.stat().st_size

    # 5. Render Ruta B (HTML/CSS/SVG + Playwright Edge + FFmpeg)
    subtitle_blocks = _build_non_overlapping_blocks(script.scenes, whisper_segments)
    station_titles = [
        "Golpe del 18 de Brumario",
        "Coronación en Notre Dame",
        "Guerras de la Coalición",
        "Últimos Días en Santa Elena",
    ]
    payload = {
        "duration": 16.0,
        "category_tag": category_tag_for(script.visual_contract),
        "closing_question": script.closing_question,
        "cta_keyword": script.cta_keyword,
        "timeline_nodes": timeline_nodes_for(script.scenes),
        "scenes": [
            {
                "scene_id": sc.scene_id,
                "start_time": sc.start_time,
                "end_time": sc.end_time,
                "location_date_tag": sc.location_date_tag,
                "highlight_word": sc.highlight_word,
                "stat_callout": sc.stat_callout,
                "narrative_beat": sc.narrative_beat,
                "station_title": station_titles[idx],
                "image_src": image_paths[idx].resolve().as_uri(),
            }
            for idx, sc in enumerate(script.scenes)
        ],
        "subtitle_blocks": subtitle_blocks,
    }
    video_b = OUT_DIR / "comparativa_ruta_b_motion.mp4"
    ruta_b_metrics = render_html_motion_video(
        html_path=Path(__file__).resolve().parent / "composition.html",
        payload=payload,
        audio_path=mixed_m4a,
        output_video_path=video_b,
        fps=30,
        use_qsv=True,
    )

    # 6. Extract synchronized comparison PNGs at key moments
    stamps = [
        ("t=1.0s (Gancho)", 1.00, "01"),
        ("t=6.05s (Hero + Rail)", 6.05, "02"),
        ("t=9.85s (Flip 3D + Giro)", 9.85, "03"),
        ("t=15.3s (Cierre + CTA)", 15.30, "04"),
    ]
    pairs: list[tuple[str, Path, Path]] = []
    for label, ts, code in stamps:
        pa = _extract_frame(video_a, ts, SCREENSHOTS_DIR / f"fase28_ruta_a_{code}.png")
        pb = _extract_frame(video_b, ts, SCREENSHOTS_DIR / f"fase28_ruta_b_{code}.png")
        pairs.append((label, pa, pb))

    contact_sheet = _build_contact_sheet(pairs, SCREENSHOTS_DIR / "fase28_comparativa_a_vs_b.png")
    summary = {
        "ruta_a": {
            "video": str(video_a),
            "render_seconds": ruta_a_seconds,
            "file_size_bytes": ruta_a_bytes,
        },
        "ruta_b": ruta_b_metrics,
        "contact_sheet": str(contact_sheet),
    }
    (OUT_DIR / "comparison_metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

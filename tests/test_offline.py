"""
Pruebas sin internet del pipeline (FR-19.5). Ejecutar desde la carpeta del programa:

    python -m unittest discover -s tests -v

La prueba de montaje necesita FFmpeg y tarda unos segundos; las demás son instantáneas.
"""
import argparse
import json
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image  # noqa: E402

import main  # noqa: E402
from src.buffer_publisher import BufferPublisher  # noqa: E402
from src.job_version import stamp_master  # noqa: E402
from src import quality_gate  # noqa: E402
from src.quality_gate import evaluate_gate  # noqa: E402
from src.script_generator import Scene  # noqa: E402
from src.video_assembler import apply_scene_merges, assemble_video  # noqa: E402


def make_images(folder: Path, count: int, size=(108, 192)) -> list[Path]:
    """Imágenes de ruido distintas entre sí (no parecen fondo procedural ni duplicados)."""
    paths = []
    for i in range(1, count + 1):
        rng = random.Random(i)
        im = Image.new("RGB", size)
        im.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256)) for _ in range(size[0] * size[1])])
        path = folder / f"scene_{i:03d}.png"
        im.save(path)
        paths.append(path)
    return paths


def manifest(statuses: dict[int, str]) -> dict:
    return {"scenes": {str(i): {"audit": s} for i, s in statuses.items()}}


def scene(i: int, duration: float, start: float = 0.0) -> Scene:
    return Scene(scene_id=i, narration_text=f"Escena {i}", visual_prompt=f"prompt {i}",
                 start_time=start, end_time=start + duration, duration=duration)


def setUpModule():
    """Sin red: ni el revisor final ni la búsqueda de más fotos forman parte de estas pruebas."""
    for name in ("main.final_review.review", "main._more_photos"):
        off = mock.patch(name, return_value=0)
        off.start()
        unittest.addModuleCleanup(off.stop)


class TopicTests(unittest.TestCase):
    def test_clean_topic_removes_list_prefixes(self):
        cases = {
            "3. El espía que salvó el Día D": "El espía que salvó el Día D",
            ". La batalla de Karánsebes": "La batalla de Karánsebes",
            "2) La guerra": "La guerra",
            "- Poyais, 1822": "Poyais, 1822",
            "  «El Emú (1932)» ": "El Emú (1932)",
            "• 4. Doble viñeta": "Doble viñeta",
        }
        for raw, expected in cases.items():
            self.assertEqual(main.clean_topic(raw), expected, raw)

    def test_clean_topic_keeps_numbers_that_belong_to_the_title(self):
        for title in ("3.5 millones de muertos", "1914-1918 la guerra", "1932: la guerra del emú"):
            self.assertEqual(main.clean_topic(title), title)

    def test_topic_with_commas_is_one_video(self):
        args = argparse.Namespace(topic=["El hombre que vendió un país (Gregor MacGregor y Poyais, 1822)"], topics_file=None)
        self.assertEqual(main.extract_topics(args), ["El hombre que vendió un país (Gregor MacGregor y Poyais, 1822)"])

    def test_cleaned_duplicates_are_removed(self):
        args = argparse.Namespace(topic=["1. La Navidad negra", "La Navidad negra", "  "], topics_file=None)
        self.assertEqual(main.extract_topics(args), ["La Navidad negra"])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.images = make_images(self.tmp, 6)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_all_approved_passes(self):
        result = evaluate_gate(self.images, manifest({i: "approved" for i in range(1, 7)}))
        self.assertTrue(result.passed)
        self.assertEqual(result.merges, {})

    def test_two_rejected_scenes_merge_with_previous_valid_scene(self):
        statuses = {i: "approved" for i in range(1, 7)} | {3: "rejected", 4: "rejected"}
        result = evaluate_gate(self.images, manifest(statuses))
        self.assertTrue(result.passed)
        self.assertEqual(result.merges, {3: 2, 4: 2})

    def test_three_rejected_scenes_block(self):
        statuses = {i: "approved" for i in range(1, 7)} | {2: "rejected", 4: "rejected", 6: "rejected"}
        result = evaluate_gate(self.images, manifest(statuses))
        self.assertFalse(result.passed)
        self.assertEqual(result.failing_scenes, {2, 4, 6})

    def test_first_scene_never_merges(self):
        statuses = {i: "approved" for i in range(1, 7)} | {1: "rejected"}
        self.assertFalse(evaluate_gate(self.images, manifest(statuses)).passed)

    def test_duplicate_image_is_detected(self):
        shutil.copy(self.images[0], self.images[3])
        result = evaluate_gate(self.images, manifest({i: "approved" for i in range(1, 7)}))
        self.assertIn(4, result.failing_scenes)

    def test_unaudited_scenes_are_reported_for_the_queue(self):
        statuses = {i: "approved" for i in range(1, 7)} | {5: "unaudited"}
        self.assertEqual(evaluate_gate(self.images, manifest(statuses)).unaudited, {5})

    def test_merge_adds_duration_without_changing_narration(self):
        scenes = [scene(1, 4.0, 0), scene(2, 3.0, 4), scene(3, 5.0, 7)]
        kept, paths = apply_scene_merges(scenes, self.images[:3], {2: 1})
        self.assertEqual([s.scene_id for s in kept], [1, 3])
        self.assertEqual(kept[0].duration, 7.0)
        self.assertEqual(kept[0].end_time, 7.0)
        self.assertEqual(paths, [self.images[0], self.images[2]])
        self.assertAlmostEqual(sum(s.duration for s in kept), 12.0)


class MajorityVoteTests(unittest.TestCase):
    ITEMS = [{"idx": 1, "source_kind": "archive"}, {"idx": 2, "source_kind": "stock"}, {"idx": 3, "source_kind": "archive"}]
    OK, BAD = (True, "bien", [], 7), (False, "otra época", ["ANACHRONISM"], 3)

    def run_vote(self, first, opinions):
        """opinions: veredictos que devolverán la 2.ª y 3.ª llamada al revisor."""
        calls = []

        def fake_audit(items, era="", topic=""):
            calls.append([it["idx"] for it in items])
            return {it["idx"]: opinions[len(calls) - 1][it["idx"]] for it in items}

        with mock.patch.object(quality_gate, "audit_images_batch", side_effect=fake_audit):
            return quality_gate.vote_on_doubtful(self.ITEMS, first), calls

    def test_clear_verdicts_spend_no_extra_calls(self):
        first = {1: self.OK, 2: (False, "persona moderna", ["UNWANTED_HUMAN"], 2), 3: self.OK}
        result, calls = self.run_vote(first, [])
        self.assertEqual(result, first)
        self.assertEqual(calls, [])

    def test_archive_rejected_by_judgment_gets_majority(self):
        first = {1: self.BAD, 2: self.OK, 3: self.OK}
        result, calls = self.run_vote(first, [{1: self.OK}, {1: self.OK}])
        self.assertTrue(result[1][0])
        self.assertEqual(calls, [[1], [1]])

    def test_a_well_scored_photo_called_indirect_gets_a_second_opinion(self):
        """Trabajo 20261229_001806: rechazó una foto de La Moraleja con el motivo «lugar donde residió y falleció»."""
        first = {1: (False, "lugar donde falleció", ["SUBJECT_MISMATCH"], 7), 2: self.OK,
                 3: (False, "otra persona", ["SUBJECT_MISMATCH", "LOW_SCORE"], 3)}
        result, calls = self.run_vote(first, [{1: self.OK}, {1: self.OK}])
        self.assertEqual(([result[1][0], result[3][0]], calls), ([True, False], [[1], [1]]))

    def test_second_opinion_agreeing_skips_third(self):
        flagged = (True, "texto raro", ["WATERMARK_OR_TEXT"], 6)
        result, calls = self.run_vote({1: self.OK, 2: flagged, 3: self.OK}, [{2: flagged}])
        self.assertTrue(result[2][0])
        self.assertEqual(calls, [[2]])

    def test_tie_without_third_opinion_rejects(self):
        flagged = (True, "texto raro", ["WATERMARK_OR_TEXT"], 6)
        no_answer = mock.patch.object(quality_gate, "audit_images_batch", side_effect=[{2: (False, "x", ["WATERMARK_OR_TEXT"], 1)}, None])
        with no_answer:
            result = quality_gate.vote_on_doubtful(self.ITEMS, {1: self.OK, 2: flagged, 3: self.OK})
        self.assertFalse(result[2][0])

    def test_audit_thumbnail_is_sent_as_jpeg(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            part = quality_gate._jpeg_part(make_images(tmp, 1, size=(1080, 1920))[0])
            self.assertEqual(part.inline_data.mime_type, "image/jpeg")
            self.assertLess(len(part.inline_data.data), 1_500_000)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class CreditsAndModelsTests(unittest.TestCase):
    def test_credits_cite_only_images_in_the_video_that_require_it(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            quality_gate.save_manifest(tmp, {"scenes": {
                "1": {"source": "wikimedia_scene", "credit": {"author": "Bernard Gagnon", "license": "CC BY-SA 4.0", "attribution_required": True}},
                "2": {"source": "wikimedia_topic", "credit": {"author": "Uncredited author; unknown", "license": "CC BY 2.0", "attribution_required": True}},
                "3": {"source": "pexels", "credit": {"author": "Ana", "license": "Pexels License", "attribution_required": False}},
                "4": {"source": "pollinations", "credit": {"author": "Pollinations", "license": "Generada por IA", "attribution_required": False}},
                "5": {"source": "openverse", "credit": {"author": "Bernard Gagnon", "license": "CC BY-SA 4.0", "attribution_required": True}},
            }})
            text, uses_ai = quality_gate.media_credits(tmp)
            self.assertEqual(text, "Imágenes: Bernard Gagnon (CC BY-SA 4.0), autor desconocido (CC BY 2.0), vía Wikimedia Commons y Openverse.")
            self.assertTrue(uses_ai)
            text, uses_ai = quality_gate.media_credits(tmp, merged={2, 4})
            self.assertNotIn("CC BY 2.0", text)
            self.assertFalse(uses_ai, "la escena de IA fusionada no sale en el video")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ai_flag_reaches_every_buffer_post(self):
        publisher = BufferPublisher(token="prueba")
        bundle = SimpleNamespace(
            youtube_shorts=SimpleNamespace(title="T", description="D", tags=["historia"], pinned_comment=""),
            instagram_reels=SimpleNamespace(caption="C", hashtags=[], hook_line="G"),
            tiktok=SimpleNamespace(caption="C", hashtags=[], hook="G"),
        )
        sent = []
        with mock.patch.object(publisher, "_execute_create_post", side_effect=lambda v: sent.append(v) or {"status": "success"}), \
                mock.patch.object(publisher, "get_channels", return_value={p: {"id": p} for p in ("youtube", "instagram", "tiktok")}), \
                mock.patch("src.buffer_publisher.upload_video_to_public_host", return_value="https://v.mp4"):
            publisher.publish_all_platforms(Path("v.mp4"), bundle, ai_generated=True)
        flags = [next(iter(v["input"]["metadata"].values()))["isAiGenerated"] for v in sent]
        self.assertEqual(flags, [True, True, True])

    def test_model_discovery_drops_missing_and_adds_new_models(self):
        from src.config import TEXT_MODEL_PATTERN, TTS_MODEL_PATTERN, with_discovered_models
        available = ["gemini-3.8-flash", "gemini-3.9-flash", "gemini-3.9-flash-lite", "gemini-2.5-pro",
                     "gemini-3.9-flash-tts", "gemini-3.1-flash-image", "gemini-flash-lite-latest"]
        text = with_discovered_models(["gemini-3.8-flash", "gemini-3.7-flash"], TEXT_MODEL_PATTERN, available)
        self.assertEqual(text, ["gemini-3.8-flash", "gemini-3.9-flash", "gemini-3.9-flash-lite", "gemini-flash-lite-latest"])
        self.assertEqual(with_discovered_models(["gemini-3.8-flash-tts"], TTS_MODEL_PATTERN, available), ["gemini-3.9-flash-tts"])
        self.assertEqual(with_discovered_models(["a"], TEXT_MODEL_PATTERN, None), ["a"], "sin red se usa la lista configurada")


class InstagramRetryTests(unittest.TestCase):
    def bundle(self):
        return SimpleNamespace(
            instagram_reels=SimpleNamespace(caption="Texto", hashtags=["#historia"], hook_line="Gancho"),
            youtube_shorts=SimpleNamespace(pinned_comment="¿Lo sabías?"),
        )

    def test_paid_plan_error_retries_without_first_comment(self):
        publisher = BufferPublisher(token="prueba")
        calls = []

        def fake_post(variables):
            calls.append(json.loads(json.dumps(variables["input"]["metadata"]["instagram"])))
            if len(calls) == 1:
                return {"status": "error", "message": "First comment requires a paid plan"}
            return {"status": "success", "post_id": "abc"}

        with mock.patch.object(publisher, "_execute_create_post", side_effect=fake_post):
            result = publisher.publish_instagram("canal", "https://video.mp4", self.bundle(), allow_first_comment=True)
        self.assertEqual(result["status"], "success")
        self.assertIn("firstComment", calls[0])
        self.assertNotIn("firstComment", calls[1])

    def test_first_comment_disabled_skips_it_upfront(self):
        publisher = BufferPublisher(token="prueba")
        calls = []
        with mock.patch.object(publisher, "_execute_create_post", side_effect=lambda v: calls.append(v) or {"status": "success"}):
            result = publisher.publish_instagram("canal", "https://video.mp4", self.bundle(), allow_first_comment=False)
        self.assertEqual(result["status"], "success")
        self.assertNotIn("firstComment", calls[0]["input"]["metadata"]["instagram"])

    def test_other_errors_are_not_retried(self):
        publisher = BufferPublisher(token="prueba")
        with mock.patch.object(publisher, "_execute_create_post",
                               return_value={"status": "error", "message": "Invalid video"}) as post:
            result = publisher.publish_instagram("canal", "https://video.mp4", self.bundle(), allow_first_comment=True)
        self.assertEqual(post.call_count, 1)
        self.assertEqual(result["status"], "error")


class PublicationRecordTests(unittest.TestCase):
    def setUp(self):
        self.job = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.job, ignore_errors=True)

    def read(self) -> dict:
        return json.loads((self.job / "publication.json").read_text(encoding="utf-8"))

    def test_retry_on_one_platform_keeps_the_others(self):
        main.save_publication(self.job, ["youtube", "instagram"], {
            "youtube": {"status": "success", "post_id": "yt1"},
            "instagram": {"status": "error", "message": "First comment requires a paid plan"},
        })
        main.save_publication(self.job, ["instagram"], {"instagram": {"status": "success", "post_id": "ig2"}})
        platforms = self.read()["platforms"]
        self.assertEqual(platforms["youtube"]["post_id"], "yt1")
        self.assertEqual(platforms["instagram"], {"status": "success", "post_id": "ig2", "message": None})

    def test_general_failure_reason_is_saved_per_platform(self):
        main.save_publication(self.job, ["tiktok"], {"buffer": {"status": "error", "message": "No fue posible alojar el video"}})
        self.assertEqual(self.read()["platforms"]["tiktok"]["message"], "No fue posible alojar el video")
        main.save_publication(self.job, ["youtube"], {"error": "Fallo al redactar los textos o publicar: sin red"})
        self.assertIn("redactar", self.read()["platforms"]["youtube"]["message"])
        main.save_publication(self.job, ["instagram"], None)
        self.assertEqual(self.read()["platforms"]["instagram"]["status"], "error")

    def test_template_texts_are_recorded(self):
        main.save_publication(self.job, ["youtube"], {"youtube": {"status": "success"}, "copy_source": "plantilla"})
        self.assertEqual(self.read()["copy_source"], "plantilla")

    def test_publish_failure_does_not_mark_job_published(self):
        video = self.job / "x.mp4"
        video.write_bytes(b"mp4")
        (self.job / "script.json").write_text(json.dumps({
            "metadata": {"title": "t", "description": "d", "tags": []}, "narration_full": "n",
            "scenes": [scene(1, 3.0).model_dump()]}), encoding="utf-8")
        report = {"status": "passed", "topic": "t", "video_path": str(video)}
        stamp_master(report, self.job, video)
        (self.job / "quality_report.json").write_text(json.dumps(report))
        with mock.patch.object(main, "publish_social", return_value={"error": "sin red"}) as pub:
            ok = main.publish_job(self.job, ["youtube"], None, None)
            pub.assert_called_once()
        self.assertFalse(ok)
        self.assertEqual(json.loads((self.job / "quality_report.json").read_text())["status"], "passed")

    def test_publish_social_applies_media_credits_and_for_real_job(self):
        video_file = self.job / "master.mp4"
        video_file.write_bytes(b"mp4")
        images_dir = self.job / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        quality_gate.save_manifest(images_dir, {
            "scenes": {
                "1": {
                    "source": "wikipedia_article",
                    "audit": "approved",
                    "credit": {"author": "Bernard Gagnon", "license": "CC BY-SA 4.0", "attribution_required": True},
                },
                "2": {
                    "source": "cloudflare_ai",
                    "audit": "approved",
                    "credit": {"author": "Cloudflare Workers AI", "license": "Generada por IA", "attribution_required": False},
                },
            }
        })
        report = {
            "status": "passed",
            "topic": "Anzoátegui",
            "video_path": str(video_file),
            "merged_scenes": {},
        }
        (self.job / "script.json").write_text(json.dumps({
            "metadata": {"title": "t", "description": "d", "tags": []},
            "narration_full": "Narración completa.",
            "closing_question": "¿Conocías esta historia?",
            "scenes": [scene(1, 3.0, 0.0).model_dump(), scene(2, 3.0, 3.0).model_dump()],
        }), encoding="utf-8")
        stamp_master(report, self.job, video_file)
        (self.job / "quality_report.json").write_text(json.dumps(report), encoding="utf-8")

        fake_bundle = SimpleNamespace(
            youtube_shorts=SimpleNamespace(title="YT Título", description="Desc YT", tags=["historia"], pinned_comment=""),
            instagram_reels=SimpleNamespace(caption="Cap IG", hashtags=["#historia"], hook_line="Gancho IG"),
            tiktok=SimpleNamespace(caption="Cap TK", hashtags=["#historia"], hook="Gancho TK"),
        )
        captured = {}

        def fake_multiplatform(*, video_path, bundle, platforms, create_package, privacy, ai_generated, publish_at, trial):
            captured["bundle"] = bundle
            captured["ai_generated"] = ai_generated
            captured["platforms"] = list(platforms)
            return {p: {"status": "success", "post_id": f"id_{p}"} for p in platforms}

        with mock.patch.object(main, "generate_social_copy", return_value=fake_bundle), \
                mock.patch.object(main, "publish_video_multiplatform", side_effect=fake_multiplatform):
            ok = main.publish_job(self.job, ["youtube", "instagram", "tiktok"], None, None)

        self.assertTrue(ok)
        self.assertTrue(captured["ai_generated"])
        self.assertIn("Bernard Gagnon (CC BY-SA 4.0)", captured["bundle"].youtube_shorts.description)
        self.assertIn("Bernard Gagnon (CC BY-SA 4.0)", captured["bundle"].instagram_reels.caption)
        self.assertIn("Bernard Gagnon (CC BY-SA 4.0)", captured["bundle"].tiktok.caption)
        self.assertEqual(json.loads((self.job / "quality_report.json").read_text(encoding="utf-8"))["status"], "published")
        pub_platforms = self.read()["platforms"]
        for p in ("youtube", "instagram", "tiktok"):
            self.assertEqual(pub_platforms[p]["status"], "success")


class SubtitleAndAlignmentTests(unittest.TestCase):
    def _parse_srt_seconds(self, text: str) -> list[tuple[float, float, str]]:
        import re
        blocks = []
        for m in re.finditer(r"(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})\n(.+)", text):
            h1, m1, s1, ms1, h2, m2, s2, ms2, txt = m.groups()
            t1 = int(h1) * 3600 + int(m1) * 60 + int(s1) + int(ms1) / 1000.0
            t2 = int(h2) * 3600 + int(m2) * 60 + int(s2) + int(ms2) / 1000.0
            blocks.append((t1, t2, txt.strip()))
        return blocks

    def _parse_ass_seconds(self, text: str) -> list[tuple[float, float]]:
        import re
        events = []
        for m in re.finditer(r"Dialogue: \d+,(\d+):(\d{2}):(\d{2}\.\d{2}),(\d+):(\d{2}):(\d{2}\.\d{2}),", text):
            h1, m1, s1, h2, m2, s2 = m.groups()
            t1 = int(h1) * 3600 + int(m1) * 60 + float(s1)
            t2 = int(h2) * 3600 + int(m2) * 60 + float(s2)
            events.append((t1, t2))
        return events

    def test_srt_and_ass_have_zero_overlaps_across_scenes(self):
        from src.audio_processor import align_scenes, generate_ground_truth_subtitles_srt, generate_karaoke_subtitles_ass
        scenes = [
            Scene(scene_id=1, narration_text="En 1823 el almirante navegó por el Caribe.", visual_prompt="p1"),
            Scene(scene_id=2, narration_text="La victoria en la batalla selló la república.", visual_prompt="p2"),
            Scene(scene_id=3, narration_text="¿Fue un error político?", visual_prompt="p3"),
        ]
        # Whisper expande "1823" a 3 palabras habladas ("mil ochocientos veintitres")
        spoken = [
            ("En", 0.0, 0.2), ("mil", 0.22, 0.4), ("ochocientos", 0.42, 0.7), ("veintitres", 0.72, 1.0),
            ("el", 1.02, 1.1), ("almirante", 1.12, 1.4), ("navego", 1.42, 1.7), ("por", 1.72, 1.85),
            ("el", 1.86, 1.95), ("Caribe", 1.96, 2.3),
            ("La", 2.5, 2.65), ("victoria", 2.66, 3.0), ("en", 3.02, 3.12), ("la", 3.13, 3.22),
            ("batalla", 3.24, 3.6), ("sello", 3.62, 3.85), ("la", 3.86, 3.95), ("republica", 3.96, 4.4),
            ("Fue", 4.6, 4.8), ("un", 4.82, 4.95), ("error", 4.96, 5.25), ("politico", 5.26, 5.8),
        ]
        wh_segs = [{"words": [{"word": w, "start": s, "end": e} for w, s, e in spoken]}]
        aligned = align_scenes(scenes, wh_segs, silences=[(2.35, 2.48), (4.45, 4.58)], total_duration=6.0)
        self.assertAlmostEqual(aligned[0].end_time, 2.415, delta=0.25)
        self.assertAlmostEqual(aligned[1].end_time, 4.515, delta=0.25)

        tmp = Path(tempfile.mkdtemp())
        try:
            srt_p = generate_ground_truth_subtitles_srt(aligned, wh_segs, tmp / "sub.srt")
            ass_p = generate_karaoke_subtitles_ass(aligned, wh_segs, tmp / "sub.ass", aspect_ratio="9:16")
            srt_blocks = self._parse_srt_seconds(srt_p.read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(srt_blocks), 3)
            for i in range(len(srt_blocks) - 1):
                self.assertLessEqual(srt_blocks[i][1], srt_blocks[i + 1][0], f"Solapamiento SRT en bloque {i}")
            ass_events = self._parse_ass_seconds(ass_p.read_text(encoding="utf-8"))
            self.assertGreater(len(ass_events), 10)
            for i in range(len(ass_events) - 1):
                self.assertLessEqual(ass_events[i][1], ass_events[i + 1][0] + 0.005, f"Solapamiento ASS en evento {i}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Phase2And3IntegrationTests(unittest.TestCase):
    def test_publish_video_multiplatform_propagates_ai_generated(self):
        from src.multiplatform_publisher import MultiPlatformPublisher, publish_video_multiplatform
        fake_bundle = SimpleNamespace(topic="t")
        with mock.patch.object(MultiPlatformPublisher, "publish_multiplatform", return_value={}) as pub_mock:
            publish_video_multiplatform(Path("v.mp4"), fake_bundle, platforms=["youtube"], create_package=False, ai_generated=True)
        self.assertTrue(pub_mock.call_args.kwargs.get("ai_generated"))

    def test_visual_contract_coerces_archive_terms_str_and_list(self):
        from src.script_generator import VisualContract
        c1 = VisualContract(
            era_setting="1823, Gran Colombia",
            art_style="35mm", color_palette="blue", lighting_atmosphere="dramatic",
            shot_progression_rules="macro",
            archive_search_terms="José Prudencio Padilla, Battle of Lake Maracaibo, Gran Colombia",
        )
        self.assertEqual(c1.archive_search_terms, ["José Prudencio Padilla", "Battle of Lake Maracaibo", "Gran Colombia"])
        c2 = VisualContract(
            era_setting="1986", art_style="35mm", color_palette="gray", lighting_atmosphere="low",
            shot_progression_rules="wide", archive_search_terms=["Chernobyl"],
        )
        self.assertEqual(c2.archive_search_terms, ["Chernobyl"])

    def test_wikipedia_media_extract_filter_and_rank(self):
        from src import wiki_media
        wiki_media._wiki_search_titles.cache_clear()
        wiki_media._wiki_article_file_titles.cache_clear()
        wiki_media._query_imageinfo_batch.cache_clear()

        def fake_get(url, params=None, headers=None, timeout=10):
            resp = mock.MagicMock(status_code=200)
            p = params or {}
            is_es = "es.wikipedia.org" in url
            if p.get("list") == "search":
                resp.json.return_value = {"query": {"search": [{"title": "José Prudencio Padilla"}]}}
            elif p.get("prop") == "images|pageimages":
                prefix = "Archivo:" if is_es else "File:"
                resp.json.return_value = {"query": {"pages": {"1": {
                    "pageimage": "Padilla_portrait.jpg",
                    "images": [
                        {"title": f"{prefix}Padilla_portrait.jpg"},
                        {"title": f"{prefix}Batalla_Maracaibo.jpg"},
                        {"title": f"{prefix}Commons-logo.svg"},
                        {"title": f"{prefix}Small_icon.png"},
                    ],
                }}}}
            elif p.get("prop") == "imageinfo":
                prefix = "Archivo:" if is_es else "File:"
                padilla_url = "https://img/es/padilla.jpg" if is_es else "https://img/en/padilla.jpg"
                resp.json.return_value = {"query": {"pages": {
                    "1": {"title": f"{prefix}Padilla_portrait.jpg", "imageinfo": [{
                        "url": padilla_url, "mime": "image/jpeg", "width": 900, "height": 1100,
                        "descriptionurl": "https://commons/1",
                        "extmetadata": {"LicenseShortName": {"value": "Public domain"}, "Artist": {"value": "Anon"}},
                    }]},
                    "2": {"title": f"{prefix}Batalla_Maracaibo.jpg", "imageinfo": [{
                        "url": "https://img/batalla.jpg", "mime": "image/jpeg", "width": 1200, "height": 800,
                        "descriptionurl": "https://commons/2",
                        "extmetadata": {"LicenseShortName": {"value": "CC BY-SA 4.0"}, "Artist": {"value": "Pintor"}},
                    }]},
                    "3": {"title": f"{prefix}Small_icon.png", "imageinfo": [{
                        "url": "https://img/small.png", "mime": "image/png", "width": 120, "height": 120,
                        "extmetadata": {"LicenseShortName": {"value": "Public domain"}},
                    }]},
                    "4": {"title": f"{prefix}NC_photo.jpg", "imageinfo": [{
                        "url": "https://img/nc.jpg", "mime": "image/jpeg", "width": 1200, "height": 800,
                        "extmetadata": {"LicenseShortName": {"value": "CC BY-NC 4.0"}},
                    }]},
                }}}
            return resp

        with mock.patch("src.wiki_media.requests.get", side_effect=fake_get):
            pool = wiki_media.fetch_wikipedia_article_images(["José Prudencio Padilla"])
        urls = [item["url"] for item in pool]
        self.assertEqual(urls, ["https://img/es/padilla.jpg", "https://img/batalla.jpg"])
        ranked = wiki_media.rank_wiki_images_for_scene(pool, "Batalla del Lago de Maracaibo", ["Batalla Maracaibo"], "naval battle", scene_id=4)
        self.assertEqual(ranked[0]["url"], "https://img/batalla.jpg")

    def test_normalize_horizontal_image_to_vertical_with_blurred_bg(self):
        from src.image_generator import _normalize_image_to_resolution
        tmp = Path(tempfile.mkdtemp())
        try:
            wide = tmp / "wide.png"
            make_images(tmp, 1, size=(1200, 600))[0].replace(wide)
            self.assertTrue(_normalize_image_to_resolution(wide, aspect_ratio="9:16"))
            with Image.open(wide) as im:
                self.assertEqual(im.size, (1080, 1920))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cloudflare_ai_fallback_and_pollinations_402_breaker(self):
        import base64, io
        from src import image_generator as ig
        ig.reset_provider_session_flags()
        tmp = Path(tempfile.mkdtemp())
        try:
            buf = io.BytesIO()
            Image.new("RGB", (64, 64), (40, 80, 120)).save(buf, format="PNG")
            big_bytes = buf.getvalue() + b"\x00" * 6000
            b64 = base64.b64encode(big_bytes).decode("ascii")

            calls = []
            def fake_post(url, headers=None, files=None, json=None, timeout=60):
                calls.append((url, bool(files), json))
                r = mock.MagicMock()
                if "flux-2" in url:
                    r.status_code = 404
                    return r
                r.status_code = 200
                r.headers = {"Content-Type": "application/json"}
                r.json.return_value = {"result": {"image": b64}}
                return r

            with mock.patch.object(ig.settings, "CLOUDFLARE_ACCOUNT_ID", "acc"), \
                    mock.patch.object(ig.settings, "CLOUDFLARE_API_TOKEN", "tok"), \
                    mock.patch("src.image_generator.requests.post", side_effect=fake_post):
                ok = ig._generate_with_cloudflare_ai("frigate sunset", tmp / "cf.png", aspect_ratio="9:16")
            self.assertTrue(ok)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("width", calls[1][2] or {})

            # Pollinations 402 corta llamadas repetidas en la misma sesión
            r402 = mock.MagicMock(status_code=402, content=b"")
            with mock.patch.object(ig.settings, "POLLINATIONS_API_KEY", "sk_test"), \
                    mock.patch("src.image_generator.requests.get", return_value=r402) as get_mock:
                self.assertFalse(ig._generate_with_pollinations_flux("test", tmp / "p1.png"))
                self.assertFalse(ig._generate_with_pollinations_flux("test", tmp / "p2.png"))
            self.assertEqual(get_mock.call_count, 1)
        finally:
            ig.reset_provider_session_flags()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_replace_scene_and_job_context(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            job_dir = tmp / "job1"
            (job_dir / "images").mkdir(parents=True)
            (job_dir / "quality_report.json").write_text(json.dumps({
                "status": "needs_review", "topic": "t", "video_path": str(tmp / "out.mp4"),
                "contact_sheet": str(tmp / "contact.png"),
            }), encoding="utf-8")
            (job_dir / "aligned_scenes.json").write_text(json.dumps({
                "metadata": {"title": "T", "description": "D", "tags": []},
                "narration_full": "Uno. Dos.",
                "scenes": [scene(1, 3.0, 0).model_dump(), scene(2, 3.0, 3).model_dump()],
            }), encoding="utf-8")
            make_images(job_dir / "images", 2, size=(108, 192))
            quality_gate.save_manifest(job_dir / "images", {"aspect_ratio": "9:16", "scenes": {
                "1": {"audit": "rejected"}, "2": {"audit": "approved"},
            }})
            src_img_dir = tmp / "src_img"
            src_img_dir.mkdir(parents=True, exist_ok=True)
            new_img = make_images(src_img_dir, 1, size=(200, 300))[0]
            ok = main.replace_scene_image(job_dir, 1, new_img)
            self.assertTrue(ok)
            updated_manifest = quality_gate.load_manifest(job_dir / "images")
            self.assertEqual(updated_manifest["scenes"]["1"]["audit"], "approved")
            self.assertEqual(updated_manifest["scenes"]["1"]["source"], "manual")
            report = json.loads((job_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "needs_review")
            self.assertTrue(report["pending_render"])
            def render(**kwargs):
                kwargs["output_video_path"].write_bytes(b"rendered")
                return kwargs["output_video_path"]
            with mock.patch.object(main, "_verify_job_voice"), \
                    mock.patch.object(main, "assemble_video", side_effect=render) as asm_mock:
                re_ok = main.reassemble_job(job_dir)
            self.assertTrue(re_ok)
            self.assertEqual(asm_mock.call_count, 1)
            self.assertIn("reassembled_at", json.loads((job_dir / "quality_report.json").read_text(encoding="utf-8")))
            report = json.loads((job_dir / "quality_report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "passed")
            self.assertFalse(report["pending_render"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg no está instalado")
class AssemblyDurationTests(unittest.TestCase):
    def test_video_lasts_as_long_as_the_narration(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            images = make_images(tmp, 3, size=(540, 960))
            audio = tmp / "narracion.mp3"
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=9", str(audio)],
                           check=True, capture_output=True)
            scenes = [scene(1, 3.0, 0), scene(2, 3.0, 3), scene(3, 3.0, 6)]
            out = assemble_video(render_engine="ffmpeg", scenes=scenes, image_paths=images, audio_path=audio, output_video_path=tmp / "v.mp4",
                                 burn_subtitles=False, aspect_ratio="9:16", temp_dir=tmp / "temp",
                                 hook_text="Gancho", closing_question="¿Pregunta?")
            probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                                   check=True, capture_output=True, text=True)
            self.assertAlmostEqual(float(probe.stdout), 9.0, delta=0.25)
            self.assertEqual(list((tmp / "temp").glob("clip_*.mp4")), [], "los clips temporales deben borrarse")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_sound_design_and_karaoke_assembly_full_hd(self):
        from src.audio_processor import generate_karaoke_subtitles_ass
        from src.sound_design import mix_narration_with_sound_design
        from src.video_assembler import choose_look
        from src.script_generator import VisualContract

        self.assertEqual(choose_look(VisualContract(
            era_setting="1823, Gran Colombia", art_style="oil", color_palette="w",
            lighting_atmosphere="d", shot_progression_rules="m",
        )), "painterly_warm")

        tmp = Path(tempfile.mkdtemp())
        try:
            images = make_images(tmp, 2, size=(540, 960))
            audio = tmp / "narracion.mp3"
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=5", str(audio)],
                           check=True, capture_output=True)
            mixed = mix_narration_with_sound_design(audio, tmp / "mixed.m4a", mood="epic_history", quick_open_at=1.15)
            self.assertTrue(mixed.exists())

            scenes = [
                Scene(scene_id=1, narration_text="En 1823 empezó todo.", visual_prompt="p1", start_time=0.0, end_time=2.5, duration=2.5),
                Scene(scene_id=2, narration_text="La victoria final.", visual_prompt="p2", start_time=2.5, end_time=5.0, duration=2.5, location_date_tag="MARACAIBO · 1823"),
            ]
            wh = [{"words": [
                {"word": "En", "start": 0.1, "end": 0.4}, {"word": "1823", "start": 0.45, "end": 1.1},
                {"word": "empezo", "start": 1.15, "end": 1.7}, {"word": "todo", "start": 1.75, "end": 2.3},
                {"word": "La", "start": 2.6, "end": 2.9}, {"word": "victoria", "start": 2.95, "end": 3.8},
                {"word": "final", "start": 3.85, "end": 4.7},
            ]}]
            srt_p = tmp / "sub.srt"
            srt_p.write_text("", encoding="utf-8")
            generate_karaoke_subtitles_ass(scenes, wh, srt_p.with_suffix(".ass"), aspect_ratio="9:16")

            out = assemble_video(
                render_engine="ffmpeg",
                scenes=scenes, image_paths=images, audio_path=audio, subtitles_path=srt_p,
                output_video_path=tmp / "full.mp4", burn_subtitles=True, aspect_ratio="9:16",
                temp_dir=tmp / "temp", look="painterly_warm", hook_text="Gancho inicial",
                closing_question="¿Qué opinas?", music_mood="epic_history",
            )
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(out)],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(probe.stdout.strip(), "1080,1920")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Phase27QualityUpgradeTests(unittest.TestCase):
    def test_raw_sidecar_lifecycle_and_museum_framing(self):
        from src.image_generator import _normalize_image_to_resolution, raw_source_path
        tmp = Path(tempfile.mkdtemp())
        try:
            wide = tmp / "scene_001.png"
            make_images(tmp, 1, size=(1400, 900))[0].replace(wide)
            self.assertTrue(_normalize_image_to_resolution(wide, aspect_ratio="9:16"))
            sidecar = raw_source_path(wide)
            self.assertTrue(sidecar.exists(), "Debe crear *_raw.jpg para imagen horizontal 9:16")
            with Image.open(wide) as im:
                self.assertEqual(im.size, (1080, 1920))
                # Esquinas deben ser obsidiana oscura (sin bandas claras)
                corner = im.getpixel((10, 10))
                self.assertLess(max(corner), 85)

            # Otra imagen en la misma escena: el original guardado es el suyo, no el de la anterior
            vert = tmp / "scene_002.png"
            make_images(tmp, 1, size=(900, 1600))[0].replace(vert)
            shutil.copy2(vert, wide)
            self.assertTrue(_normalize_image_to_resolution(wide, aspect_ratio="9:16"))
            with Image.open(sidecar) as im:
                self.assertEqual(im.size, (900, 1600))
            # Con recorte forzado no hay original que conservar
            self.assertTrue(_normalize_image_to_resolution(wide, aspect_ratio="9:16", force_crop=True))
            self.assertFalse(sidecar.exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_kinetic_ass_strips_dangling_comma_and_limits_words(self):
        from src.audio_processor import generate_ground_truth_subtitles_srt, generate_karaoke_subtitles_ass
        scenes = [
            Scene(scene_id=1, narration_text="En 1784, nació una leyenda inesperada hoy.", visual_prompt="p1",
                  start_time=0.0, end_time=4.0, duration=4.0),
        ]
        wh = [{"words": [
            {"word": "En", "start": 0.1, "end": 0.4}, {"word": "1784", "start": 0.45, "end": 1.0},
            {"word": "nacio", "start": 1.05, "end": 1.5}, {"word": "una", "start": 1.55, "end": 1.8},
            {"word": "leyenda", "start": 1.85, "end": 2.4}, {"word": "inesperada", "start": 2.45, "end": 3.1},
            {"word": "hoy", "start": 3.15, "end": 3.7},
        ]}]
        tmp = Path(tempfile.mkdtemp())
        try:
            srt_p = generate_ground_truth_subtitles_srt(scenes, wh, tmp / "sub.srt")
            ass_p = generate_karaoke_subtitles_ass(scenes, wh, tmp / "sub.ass", aspect_ratio="9:16")
            srt_txt = srt_p.read_text(encoding="utf-8")
            ass_txt = ass_p.read_text(encoding="utf-8")
            self.assertIn("1784,", srt_txt, "SRT Ground-Truth debe conservar la puntuación intacta")
            self.assertNotIn("1784,", ass_txt, "ASS visual no debe dejar comas colgantes")
            self.assertIn("1784", ass_txt)
            shown = [re.sub(r"\{[^}]*\}", "", row.rsplit(",,", 1)[1]).split() for row in ass_txt.splitlines() if row.startswith("Dialogue")]
            self.assertTrue(shown and all(1 <= len(words) <= 4 for words in shown), "pocas palabras a la vez")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_category_tag_for_and_editorial_overlays_render(self):
        from src.script_generator import ScriptOutput, VideoMetadata, VisualContract, category_tag_for
        from src.video_assembler import render_editorial_overlays

        vc_custom = VisualContract(
            era_setting="1823", art_style="35mm", color_palette="gold",
            lighting_atmosphere="dramatic", shot_progression_rules="macro",
            music_mood="epic_history", category_tag="crónica naval",
        )
        self.assertEqual(category_tag_for(vc_custom), "CRÓNICA NAVAL")
        vc_default = VisualContract(
            era_setting="1950", art_style="35mm", color_palette="blue",
            lighting_atmosphere="dramatic", shot_progression_rules="macro",
            music_mood="mystery_intrigue",
        )
        self.assertEqual(category_tag_for(vc_default), "ENIGMA HISTÓRICO")
        script_obj = ScriptOutput(
            metadata=VideoMetadata(title="T", description="D", tags=[]),
            visual_contract=vc_custom, scenes=[scene(1, 5.0)],
        )
        self.assertEqual(category_tag_for(script_obj), "CRÓNICA NAVAL")
        self.assertEqual(category_tag_for(None), "HISTORIA REAL")

        tmp = Path(tempfile.mkdtemp())
        try:
            overlays = render_editorial_overlays(
                tmp, 1080, 1920, total_duration=16.0, is_vertical=True,
                hook_text="LE ARREBATÓ LA CORONA AL PAPA",
                closing_question="¿Genio visionario o tirano sin límites?",
                scene_tags=[(4.2, 8.5, "PARÍS · 1799")],
                category_tag="HISTORIA OCULTA",
            )
            self.assertGreaterEqual(len(overlays), 3)
            for ov in overlays:
                self.assertTrue(ov["path"].exists())
                with Image.open(ov["path"]) as im:
                    self.assertEqual(im.mode, "RGBA")
                    self.assertGreater(im.getchannel("A").getextrema()[1], 180)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg no está instalado")
    def test_panoramic_pan_varied_transitions_and_sfx_cleanup(self):
        from src.image_generator import _normalize_image_to_resolution, raw_source_path
        tmp = Path(tempfile.mkdtemp())
        try:
            gen_dir = tmp / "gen"
            gen_dir.mkdir(parents=True, exist_ok=True)
            img_paths = []
            for idx in range(1, 5):
                p = tmp / f"scene_{idx:03d}.png"
                size = (900, 1600) if idx == 1 else (1400, 900)
                make_images(gen_dir, 1, size=size)[0].replace(p)
                _normalize_image_to_resolution(p, aspect_ratio="9:16")
                img_paths.append(p)
            self.assertTrue(raw_source_path(img_paths[1]).exists())

            audio = tmp / "narr.mp3"
            subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=280:duration=12", str(audio)],
                           check=True, capture_output=True)
            scenes = [
                Scene(scene_id=1, narration_text="Gancho inicial potente.", visual_prompt="p1", start_time=0.0, end_time=3.0, duration=3.0),
                Scene(scene_id=2, narration_text="Desarrollo panorámico.", visual_prompt="p2", start_time=3.0, end_time=6.0, duration=3.0),
                Scene(scene_id=3, narration_text="Giro en la capital.", visual_prompt="p3", start_time=6.0, end_time=9.0, duration=3.0, location_date_tag="PARÍS · 1799"),
                Scene(scene_id=4, narration_text="¿Qué opinas tú?", visual_prompt="p4", start_time=9.0, end_time=12.0, duration=3.0),
            ]
            temp_dir = tmp / "temp"
            out = assemble_video(
                render_engine="ffmpeg",
                scenes=scenes, image_paths=img_paths, audio_path=audio,
                output_video_path=tmp / "pan_out.mp4", burn_subtitles=False,
                aspect_ratio="9:16", temp_dir=temp_dir, look="painterly_warm",
                hook_text="EL DÍA QUE TODO CAMBIÓ", closing_question="¿Héroe o villano?",
                music_mood="epic_history", category_tag="HISTORIA REAL",
            )
            self.assertTrue(out.exists())
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                check=True, capture_output=True, text=True,
            )
            self.assertAlmostEqual(float(probe.stdout), 12.0, delta=0.25)
            self.assertEqual(list(temp_dir.glob("overlay_*.png")), [])
            self.assertEqual(list(temp_dir.glob("graded_raw_*.png")), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Phase28RetentionAndMotionTests(unittest.TestCase):
    def test_scene_script_phase28_fields_and_timeline_nodes(self):
        from src.script_generator import ScriptOutput, VideoMetadata, VisualContract, timeline_nodes_for

        scenes = [
            Scene(
                scene_id=1, narration_text="París 1799 cambia la historia.", visual_prompt="p1",
                start_time=0.0, end_time=4.0, duration=4.0,
                location_date_tag="PARÍS · 1799", highlight_word="historia",
                stat_callout="1799 · GOLPE", narrative_beat="stakes",
            ),
            Scene(
                scene_id=2, narration_text="Mismo año en otro frente.", visual_prompt="p2",
                start_time=4.0, end_time=8.0, duration=4.0,
                location_date_tag="FRANCIA · 1799", highlight_word="frente",
                stat_callout="1799 · FRENTE", narrative_beat="curiosity",
            ),
            Scene(
                scene_id=3, narration_text="En 1804 toma la corona.", visual_prompt="p3",
                start_time=8.0, end_time=12.0, duration=4.0,
                location_date_tag="NOTRE DAME · 1804", highlight_word="corona",
                stat_callout="1804 · CORONACIÓN", narrative_beat="twist",
            ),
        ]
        script = ScriptOutput(
            metadata=VideoMetadata(title="Prueba", description="Desc", tags=["historia"]),
            scenes=scenes,
            cta_keyword="CRONICA",
        )
        self.assertEqual(script.cta_keyword, "CRONICA")
        self.assertEqual(scenes[0].narrative_beat, "stakes")
        nodes = timeline_nodes_for(scenes)
        labels = [str(n.get("label", "")) for n in nodes]
        self.assertEqual(labels, ["1799", "1804"])

    def test_karaoke_ass_regular_bold_hierarchy_and_hero_highlight(self):
        from src.audio_processor import generate_ground_truth_subtitles_srt, generate_karaoke_subtitles_ass

        tmp = Path(tempfile.mkdtemp())
        try:
            scenes = [
                Scene(
                    scene_id=1,
                    narration_text="Toma el poder en París.",
                    visual_prompt="p1",
                    start_time=0.0,
                    end_time=3.5,
                    duration=3.5,
                    highlight_word="poder",
                )
            ]
            segments = [
                {"text": "Toma", "start": 0.1, "end": 0.5, "words": [{"word": "Toma", "start": 0.1, "end": 0.5}]},
                {"text": "el", "start": 0.5, "end": 0.7, "words": [{"word": "el", "start": 0.5, "end": 0.7}]},
                {"text": "poder", "start": 0.7, "end": 1.3, "words": [{"word": "poder", "start": 0.7, "end": 1.3}]},
                {"text": "en", "start": 1.3, "end": 1.5, "words": [{"word": "en", "start": 1.3, "end": 1.5}]},
                {"text": "París.", "start": 1.5, "end": 2.1, "words": [{"word": "París.", "start": 1.5, "end": 2.1}]},
            ]
            srt_path = tmp / "sub.srt"
            ass_path = tmp / "sub.ass"
            generate_ground_truth_subtitles_srt(scenes, segments, srt_path)
            generate_karaoke_subtitles_ass(scenes, segments, ass_path, aspect_ratio="9:16")

            srt_txt = srt_path.read_text(encoding="utf-8")
            ass_txt = ass_path.read_text(encoding="utf-8")
            self.assertNotIn("\\", srt_txt)
            first = re.findall(r"\{\\1c&H(\w+)&\\1a&H(\w+)&\}(\S+)", next(row for row in ass_txt.splitlines() if row.startswith("Dialogue")))
            self.assertEqual([(word, alpha) for _, alpha, word in first], [("Toma", "00"), ("el", "78"), ("poder", "78")], "lo que aún no se ha dicho, atenuado")
            colour = {word: tint for tint, _, word in first}
            self.assertEqual(colour["Toma"], colour["el"])
            self.assertNotEqual(colour["poder"], colour["el"], "la palabra clave, en otro color")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_editorial_overlays_timeline_rail_callout_and_cta_keyword(self):
        from src.video_assembler import render_editorial_overlays

        tmp = Path(tempfile.mkdtemp())
        try:
            overlays = render_editorial_overlays(
                temp_dir=tmp,
                width=1080,
                height=1920,
                total_duration=16.0,
                is_vertical=True,
                hook_text="Gancho de prueba",
                closing_question="¿Genio o tirano?",
                scene_tags=[(4.0, 8.0, "NOTRE DAME · 1804")],
                category_tag="HISTORIA",
                timeline_nodes=[
                    {"start": 0.0, "label": "1799", "full_label": "PARÍS · 1799"},
                    {"start": 4.0, "label": "1804", "full_label": "NOTRE DAME · 1804"},
                    {"start": 8.0, "label": "1805", "full_label": "EUROPA · 1805"},
                ],
                stat_callouts=[(4.0, 8.0, "1804 · CORONACIÓN", "curiosity")],
                cta_keyword="CRONICA",
            )
            names = [Path(ov["path"]).name for ov in overlays]
            self.assertTrue(any(n.startswith("overlay_timeline_") for n in names))
            self.assertTrue(any(n.startswith("overlay_callout_") for n in names))
            self.assertIn("overlay_closing.png", names)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_sound_design_callout_tick_and_mix(self):
        from src.sound_design import SFX_DIR, ensure_default_sound_assets, mix_narration_with_sound_design

        ensure_default_sound_assets()
        tick_path = SFX_DIR / "callout_tick.wav"
        self.assertTrue(tick_path.exists())
        self.assertGreater(tick_path.stat().st_size, 100)

        tmp = Path(tempfile.mkdtemp())
        try:
            wav_in = tmp / "in.wav"
            m4a_out = tmp / "mixed.m4a"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=4.5", str(wav_in)],
                check=True,
                capture_output=True,
            )
            res = mix_narration_with_sound_design(
                narration_path=wav_in,
                output_path=m4a_out,
                mood="epic_history",
                quick_open_at=0.8,
                callout_times=[1.5, 3.0],
            )
            self.assertTrue(res.exists())
            self.assertGreater(res.stat().st_size, 1000)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_ruta_b_html_composition_headless_smoke(self):
        from playwright.sync_api import sync_playwright
        from prototypes.ruta_b_motion.build_comparison import _build_demo_script_and_words
        from prototypes.ruta_b_motion.render_prototype import _find_browser_executable
        from src.audio_processor import _build_non_overlapping_blocks
        from src.script_generator import category_tag_for, timeline_nodes_for

        html_path = ROOT / "prototypes" / "ruta_b_motion" / "composition.html"
        self.assertTrue(html_path.exists())

        tmp = Path(tempfile.mkdtemp())
        try:
            tiny_img = tmp / "tiny.png"
            Image.new("RGB", (120, 80), (40, 50, 65)).save(tiny_img)
            img_uri = tiny_img.resolve().as_uri()
            script, whisper_segments = _build_demo_script_and_words()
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
                        "station_title": f"Estación {sc.scene_id}",
                        "image_src": img_uri,
                    }
                    for sc in script.scenes
                ],
                "subtitle_blocks": _build_non_overlapping_blocks(script.scenes, whisper_segments),
            }

            errors: list[str] = []
            exe = _find_browser_executable()
            with sync_playwright() as pw:
                launch_kwargs = {"headless": True}
                if exe:
                    launch_kwargs["executable_path"] = exe
                browser = pw.chromium.launch(**launch_kwargs)
                try:
                    page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
                    page.goto(html_path.resolve().as_uri(), wait_until="load")
                    page.evaluate("data => window.setTimelineData(data)", payload)

                    page.evaluate("window.renderAt(1.0)")
                    page.evaluate("window.renderAt(6.05)")
                    hero_txt = page.locator(".hero-box").inner_text()

                    page.evaluate("window.renderAt(9.85)")
                    flip_back = page.locator(".flip-face.back .flip-label").inner_text()

                    page.evaluate("window.renderAt(15.30)")
                    closing_opacity = float(page.evaluate("getComputedStyle(document.getElementById('closing-card')).opacity"))
                    cta_txt = page.locator("#closing-cta-text").inner_text()
                finally:
                    browser.close()

            self.assertEqual(errors, [])
            self.assertIn("emperador", hero_txt.lower())
            self.assertIn("IMPERIO", flip_back.upper())
            self.assertGreater(closing_opacity, 0.9)
            self.assertIn("CRONICA", cta_txt)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Phase29DualEngineToggleTests(unittest.TestCase):
    def test_config_normalize_render_engine(self):
        from src.config import normalize_render_engine, settings

        self.assertEqual(normalize_render_engine(None), "ffmpeg")
        self.assertEqual(normalize_render_engine(""), "ffmpeg")
        self.assertEqual(normalize_render_engine("ffmpeg"), "ffmpeg")
        self.assertEqual(normalize_render_engine("cualquier_cosa"), "ffmpeg")
        self.assertEqual(normalize_render_engine("motion_html"), "motion_html")
        self.assertEqual(normalize_render_engine("Ruta_B"), "motion_html")
        self.assertEqual(normalize_render_engine("HTML"), "motion_html")
        self.assertEqual(normalize_render_engine("Estudio"), "estudio")
        self.assertIn(settings.RENDER_ENGINE, ("estudio", "motion_html", "ffmpeg"))

    def test_parser_and_reassemble_job_render_engine_persistence(self):
        from src.script_generator import ScriptOutput, VideoMetadata

        parser = main.build_parser()
        args_default = parser.parse_args([])
        self.assertIsNone(args_default.render_engine)
        args_b = parser.parse_args(["--render-engine", "motion_html"])
        self.assertEqual(args_b.render_engine, "motion_html")

        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "images").mkdir(parents=True)
            (tmp / "audio").mkdir(parents=True)
            (tmp / "subtitles").mkdir(parents=True)
            make_images(tmp / "images", 2, size=(120, 120))
            (tmp / "images" / "image_manifest.json").write_text(json.dumps({
                "aspect_ratio": "9:16",
                "scenes": {
                    "1": {"source": "pexels", "audit": "approved", "reason": "ok"},
                    "2": {"source": "pexels", "audit": "approved", "reason": "ok"},
                },
            }), encoding="utf-8")
            script = ScriptOutput(
                metadata=VideoMetadata(title="Prueba Toggle", description="D", tags=["historia"]),
                scenes=[
                    Scene(scene_id=1, narration_text="Uno.", visual_prompt="p1", duration=2.0),
                    Scene(scene_id=2, narration_text="Dos.", visual_prompt="p2", duration=2.0),
                ],
            )
            (tmp / "script.json").write_text(script.model_dump_json(), encoding="utf-8")
            (tmp / "audio" / "narration.mp3").write_bytes(b"ID3")
            (tmp / "subtitles" / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:01,500\nUno.\n", encoding="utf-8")
            out_vid = tmp / "out.mp4"
            (tmp / "quality_report.json").write_text(json.dumps({
                "topic": "Prueba",
                "video_path": str(out_vid),
                "contact_sheet": str(tmp / "contact.png"),
                "status": "passed",
                "reasons": [],
            }), encoding="utf-8")

            captured_engines: list[str] = []

            def fake_assemble(*_args, **kwargs):
                captured_engines.append(kwargs.get("render_engine"))
                out_vid.write_bytes(b"mp4")
                return out_vid

            with mock.patch("main._verify_job_voice"), mock.patch("main.assemble_video", side_effect=fake_assemble):
                main.reassemble_job(tmp, render_engine="motion_html")
                rep_b = json.loads((tmp / "quality_report.json").read_text(encoding="utf-8"))
                main.reassemble_job(tmp, render_engine="ffmpeg")
                rep_a = json.loads((tmp / "quality_report.json").read_text(encoding="utf-8"))

            self.assertEqual(captured_engines, ["motion_html", "ffmpeg"])
            self.assertEqual(rep_b["render_engine"], "motion_html")
            self.assertEqual(rep_a["render_engine"], "ffmpeg")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_motion_subtitle_loader_json_and_srt_fallback(self):
        from src.audio_processor import generate_karaoke_subtitles_ass
        from src.motion_assembler import _load_subtitle_blocks

        tmp = Path(tempfile.mkdtemp())
        try:
            scenes = [
                Scene(
                    scene_id=1,
                    narration_text="París cambia el rumbo.",
                    visual_prompt="p1",
                    start_time=0.0,
                    end_time=3.0,
                    duration=3.0,
                    highlight_word="rumbo",
                )
            ]
            segments = [
                {"text": "París", "start": 0.1, "end": 0.5, "words": [{"word": "París", "start": 0.1, "end": 0.5}]},
                {"text": "cambia", "start": 0.5, "end": 1.0, "words": [{"word": "cambia", "start": 0.5, "end": 1.0}]},
                {"text": "el", "start": 1.0, "end": 1.2, "words": [{"word": "el", "start": 1.0, "end": 1.2}]},
                {"text": "rumbo.", "start": 1.2, "end": 1.8, "words": [{"word": "rumbo.", "start": 1.2, "end": 1.8}]},
            ]
            ass_path = tmp / "sub.ass"
            srt_path = tmp / "sub.srt"
            generate_karaoke_subtitles_ass(scenes, segments, ass_path, aspect_ratio="9:16")
            sidecar = tmp / "sub.blocks.json"
            self.assertTrue(sidecar.exists())
            blocks_json = _load_subtitle_blocks(srt_path, scenes, burn_subtitles=True)
            self.assertTrue(blocks_json)
            self.assertEqual(blocks_json[0]["highlight_norm"], "rumbo")

            sidecar.unlink()
            srt_path.write_text("1\n00:00:00,100 --> 00:00:02,100\nParís cambia el rumbo.\n", encoding="utf-8")
            blocks_srt = _load_subtitle_blocks(srt_path, scenes, burn_subtitles=True)
            self.assertEqual(len(blocks_srt), 1)
            self.assertEqual(blocks_srt[0]["highlight_norm"], "rumbo")
            self.assertEqual(len(blocks_srt[0]["words"]), 4)
            self.assertEqual(_load_subtitle_blocks(srt_path, scenes, burn_subtitles=False), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_assemble_video_dispatches_motion_html_n_scenes(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            imgs_dir = tmp / "imgs"
            imgs_dir.mkdir()
            imgs = make_images(imgs_dir, 6, size=(240, 160))
            audio = tmp / "aud.wav"
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=240:duration=3.0", str(audio)],
                check=True,
                capture_output=True,
            )
            srt = tmp / "sub.srt"
            srt.write_text("1\n00:00:00,100 --> 00:00:01,400\nSeis actos reales.\n", encoding="utf-8")
            scenes = [
                Scene(
                    scene_id=i,
                    narration_text=f"Acto {i}.",
                    visual_prompt=f"p{i}",
                    start_time=(i - 1) * 0.5,
                    end_time=i * 0.5,
                    duration=0.5,
                    location_date_tag=f"ZONA · {1800 + i}",
                    highlight_word="reales" if i == 1 else None,
                    stat_callout=f"{1800 + i} · HITO" if i in (2, 3) else None,
                    narrative_beat="twist" if i == 3 else "curiosity",
                )
                for i in range(1, 7)
            ]
            tdir = tmp / "temp"
            out = assemble_video(
                scenes=scenes,
                image_paths=imgs,
                audio_path=audio,
                subtitles_path=srt,
                output_video_path=tmp / "motion_6.mp4",
                burn_subtitles=True,
                aspect_ratio="9:16",
                temp_dir=tdir,
                look="painterly_warm",
                hook_text="Gancho de 6 escenas",
                closing_question="¿Avance o coste?",
                music_mood=None,
                category_tag="HISTORIA",
                cta_keyword="CRONICA",
                render_engine="motion_html",
            )
            self.assertTrue(out.exists())
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                check=True,
                capture_output=True,
                text=True,
            )
            self.assertAlmostEqual(float(probe.stdout.strip()), 3.0, delta=0.3)
            self.assertEqual(list(tdir.glob("motion_img_*.jpg")), [])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_app_dual_engine_constants_and_diagnostics(self):
        import app

        self.assertEqual(app.RENDER_ENGINES["Ruta A · FFmpeg"], "ffmpeg")
        self.assertEqual(app.RENDER_ENGINES["Ruta B · Motion"], "motion_html")
        diags = app.run_diagnostics()
        motion_rows = [d for d in diags if "Ruta B" in d[0]]
        self.assertEqual(len(motion_rows), 1)
        self.assertFalse(motion_rows[0][2])


class Phase30PublishReliabilityTests(unittest.TestCase):
    def test_github_cdn_falls_back_to_gh_cli_token_on_401_and_403(self):
        from src import buffer_publisher

        tmp = Path(tempfile.mkdtemp())
        try:
            mp4 = tmp / "clip_test.mp4"
            mp4.write_bytes(b"\x00\x00\x00\x20ftypisom")

            get_calls = []
            put_auths = []

            def fake_get(url, headers=None, params=None, timeout=30):
                auth = (headers or {}).get("Authorization", "")
                get_calls.append(auth)
                if "tok_bad" in auth:
                    return SimpleNamespace(status_code=403, text="forbidden", json=lambda: {})
                return SimpleNamespace(status_code=404, text="", json=lambda: {})

            def fake_put(url, headers=None, json=None, timeout=300):
                put_auths.append((headers or {}).get("Authorization", ""))
                return SimpleNamespace(status_code=201, text="{}")

            def fake_head(url, timeout=20):
                return SimpleNamespace(status_code=200)

            with mock.patch.dict("os.environ", {"GITHUB_CDN_TOKEN": "tok_bad"}), \
                 mock.patch("src.buffer_publisher._get_gh_cli_token", return_value="tok_gh_ok"), \
                 mock.patch("src.buffer_publisher.requests.get", side_effect=fake_get), \
                 mock.patch("src.buffer_publisher.requests.put", side_effect=fake_put), \
                 mock.patch("src.buffer_publisher.requests.head", side_effect=fake_head):
                url = buffer_publisher._upload_to_github_cdn(mp4)

            self.assertIsNotNone(url)
            self.assertTrue(url.startswith("https://raw.githubusercontent.com/"))
            self.assertEqual(get_calls, ["Bearer tok_bad", "Bearer tok_gh_ok"])
            self.assertEqual(put_auths, ["Bearer tok_gh_ok"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_upload_video_logs_litterbox_non_200_and_rejects_html(self):
        from src import buffer_publisher

        tmp = Path(tempfile.mkdtemp())
        try:
            mp4 = tmp / "v.mp4"
            mp4.write_bytes(b"mp4data")

            with mock.patch("src.buffer_publisher._get_upload_ready_video", return_value=mp4), \
                 mock.patch("src.buffer_publisher._upload_to_github_cdn", return_value=None), \
                 mock.patch("src.buffer_publisher.requests.post", return_value=SimpleNamespace(status_code=502, text="bad gateway")):
                with self.assertRaises(RuntimeError):
                    buffer_publisher.upload_video_to_public_host(mp4)

            with mock.patch("src.buffer_publisher._get_upload_ready_video", return_value=mp4), \
                 mock.patch("src.buffer_publisher._upload_to_github_cdn", return_value=None), \
                 mock.patch("src.buffer_publisher.requests.post", return_value=SimpleNamespace(status_code=200, text="https://litter.catbox.moe/x.mp4")), \
                 mock.patch("src.buffer_publisher.requests.head", return_value=SimpleNamespace(status_code=200, headers={"Content-Type": "text/html"})):
                self.assertFalse(buffer_publisher._is_buffer_readable_url("https://litter.catbox.moe/x.mp4"))
                with self.assertRaises(RuntimeError):
                    buffer_publisher.upload_video_to_public_host(mp4)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_buffer_youtube_daily_limit_retries_with_add_to_queue(self):
        from src.social_copywriter import SocialBundle, YouTubeShortsPost, InstagramReelsPost, TikTokPost

        bundle = SocialBundle(
            topic="Prueba",
            youtube_shorts=YouTubeShortsPost(title="T", description="D", tags=["historia"], pinned_comment="P"),
            instagram_reels=InstagramReelsPost(hook_line="H", caption="C", hashtags=["#historia"]),
            tiktok=TikTokPost(hook="H", caption="C", hashtags=["#historia"]),
        )
        pub = BufferPublisher("tok_fake")
        modes_seen = []

        def fake_create(variables):
            modes_seen.append(variables["input"]["mode"])
            if len(modes_seen) == 1:
                return {"status": "error", "message": "You have already scheduled the maximum number of posts YouTube allows in a day (2)."}
            return {"status": "success", "post_id": "yt_q1", "post_status": "queued", "message": "ok"}

        with mock.patch.object(pub, "_execute_create_post", side_effect=fake_create):
            res = pub.publish_youtube("ch_yt", "https://example.com/v.mp4", bundle, share_mode="shareNow")

        self.assertEqual(modes_seen, ["shareNow", "addToQueue"])
        self.assertEqual(res["status"], "success")
        self.assertEqual(res["post_id"], "yt_q1")
        self.assertIn("límite diario", res["message"].lower())

    def test_multiplatform_preserves_buffer_error_and_save_publication_never_writes_null(self):
        from src.multiplatform_publisher import MultiPlatformPublisher
        from src.social_copywriter import SocialBundle, YouTubeShortsPost, InstagramReelsPost, TikTokPost

        bundle = SocialBundle(
            topic="Prueba",
            youtube_shorts=YouTubeShortsPost(title="T", description="D", tags=["historia"], pinned_comment="P"),
            instagram_reels=InstagramReelsPost(hook_line="H", caption="C", hashtags=["#historia"]),
            tiktok=TikTokPost(hook="H", caption="C", hashtags=["#historia"]),
        )
        tmp = Path(tempfile.mkdtemp())
        try:
            mp4 = tmp / "v.mp4"
            mp4.write_bytes(b"mp4")
            pub = MultiPlatformPublisher()
            with mock.patch.object(main.settings, "BUFFER_ACCESS_TOKEN", "btok"), \
                 mock.patch("src.buffer_publisher.BufferPublisher", side_effect=RuntimeError("No fue posible alojar el video (GitHub 401)")):
                res = pub.publish_multiplatform(
                    mp4,
                    bundle,
                    platforms=["youtube", "instagram", "tiktok"],
                    create_package=False,
                )

            self.assertEqual(res["youtube"]["status"], "error")
            self.assertIn("401", res["youtube"]["message"])
            self.assertEqual(res["instagram"]["status"], "error")
            self.assertIn("401", res["instagram"]["message"])
            self.assertEqual(res["tiktok"]["status"], "error")

            main.save_publication(tmp, ["youtube", "instagram", "tiktok"], res)
            saved = json.loads((tmp / "publication.json").read_text(encoding="utf-8"))
            for p in ("youtube", "instagram", "tiktok"):
                self.assertEqual(saved["platforms"][p]["status"], "error")
                self.assertIsNotNone(saved["platforms"][p]["message"])
                self.assertIn("401", saved["platforms"][p]["message"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_app_friendly_error_translations_phase30(self):
        import app

        msg_403 = app.friendly_error("Resource not accessible by personal access token (HTTP 403) github")
        msg_401 = app.friendly_error("GitHub API 401: Bad credentials")
        msg_yt = app.friendly_error("You have already scheduled the maximum number of posts YouTube allows in a day (2).")
        self.assertIn("Contents: Read and write", msg_403)
        self.assertIn("401", msg_401)
        self.assertIn("límite diario de 2 Shorts", msg_yt)


if __name__ == "__main__":
    unittest.main()

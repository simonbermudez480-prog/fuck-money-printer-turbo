"""Regresiones de trabajos reales. No usan servicios externos."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import main
from src import audio_processor as audio
from src import image_generator as images
from src.job_version import stamp_master
from src import publish_queue as queue
from src import quality_gate as qa
from src import script_generator as scripts
from src import sound_design
from src import video_assembler as video
from src import wiki_media


def script_for(*lines):
    return scripts.ScriptOutput(
        metadata=scripts.VideoMetadata(title="Historia", description="Test", tags=[]),
        scenes=[scripts.Scene(scene_id=i, narration_text=text, visual_prompt=f"test {i}",
                              start_time=i-1, end_time=i, duration=1)
                for i, text in enumerate(lines, 1)],
        narration_full=" ".join(lines),
    )


def transcript(text):
    return [{"words": [{"word": word, "start": i * .4, "end": (i + 1) * .4}
                       for i, word in enumerate(text.split())]}]


def setUpModule():
    """Sin red: ni el revisor final, ni la ortografía, ni la búsqueda de más fotos forman parte de estas pruebas."""
    for name in ("main.final_review.review", "main._more_photos", "main._clips", "main.direction.direct", "src.script_generator._fix_spelling"):
        off = patch(name, return_value=0)
        off.start()
        unittest.addModuleCleanup(off.stop)


class NewInstallTests(unittest.TestCase):
    """Recién instalado, «límite de uso o saturación» hacía esperar a quien solo tenía que poner su clave."""

    def failure(self, key, answer=None):
        with patch.multiple(scripts.settings, GEMINI_API_KEY=key, DEEPSEEK_API_KEY=""), patch.object(scripts, "_find_angle", return_value=""),              patch.object(scripts, "research_topic", return_value=scripts.Dossier(topic="El Vasa")) as research,              patch.object(scripts, "_generate_with_gemini_cascade", side_effect=RuntimeError(answer)), self.assertRaises(RuntimeError) as error:
            scripts.generate_script("El Vasa", 1.0)
        return str(error.exception), research.called

    def test_without_a_key_it_says_where_to_get_one_and_does_not_start(self):
        message, researched = self.failure("")
        self.assertIn("Falta la clave de Gemini", message)
        self.assertIn("aistudio.google.com", message)
        self.assertFalse(researched)

    def test_a_wrong_key_is_not_reported_as_a_busy_service(self):
        asked = []

        def ask(model):
            asked.append(model)
            raise RuntimeError("400 INVALID_ARGUMENT. API key not valid. Please pass a valid API key.")
        with patch.object(type(scripts.settings), "get_gemini_model_candidates", return_value=["uno", "dos", "tres"]), self.assertRaises(RuntimeError) as error:
            scripts._cascade(ask, "guion")
        self.assertEqual((str(error.exception), asked), (scripts.KEY_REJECTED, ["uno"]), "no insiste con los demás modelos")
        message, _ = self.failure("mal-copiada", scripts.KEY_REJECTED)
        self.assertIn("no acepta la clave", message)
        message, _ = self.failure("buena", "Último error: 503 UNAVAILABLE")
        self.assertIn("reintenta más tarde", message)


class GenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.script = script_for("Un escritor respetado gano las elecciones con la mayor votacion del pais.")
        self.script_path = self.root / "aligned_scenes.json"
        self.script_path.write_text(self.script.model_dump_json(), encoding="utf-8")
        self.video = self.root / "master.mp4"
        self.report = self.root / "quality_report.json"

    def test_duplicate_closing_is_spoken_once_and_matches_card(self):
        s = script_for("El debate sigue.", "¿Fue un error?", "¿Fue un error?")
        s.closing_question = "¿Otra cosa?"
        scripts._sync_narration_full(s)
        self.assertEqual(s.narration_full, "El debate sigue. ¿Fue un error?")
        self.assertEqual(s.closing_question, "¿Fue un error?")
        self.assertEqual(len(s.scenes), 2)

    def test_unrelated_wikipedia_result_is_not_ground_truth(self):
        with patch.object(wiki_media, "_wiki_search_titles", return_value=("Sima (geofísica)",)), \
                patch.object(wiki_media, "_wiki_extract", return_value="Rocas en el fondo del mar. " * 10):
            self.assertFalse(wiki_media.fetch_wikipedia_context("La historia de Sima Rodríguez"))

    def test_voice_rejects_leaked_direction_missing_ending_and_repetition(self):
        line = self.script.narration_full
        audio.validate_narration(self.script.scenes, transcript(line))
        for spoken in ("Aspectos del director estilo documental neutral diccion clara " + line,
                       "Un escritor respetado gano", line + " " + line, ""):
            with self.subTest(spoken=spoken), self.assertRaises(audio.NarrationError):
                audio.validate_narration(self.script.scenes, transcript(spoken))

    def test_qa_does_not_treat_string_false_as_true(self):
        with patch.object(qa.settings, "GEMINI_API_KEY", "test"), patch.object(qa, "_jpeg_part", return_value=b""), \
                patch.object(qa, "_call_vision", return_value={"verdicts": [{"scene": 1, "approved": "false"}]}):
            self.assertFalse(qa.audit_images_batch([{"idx": 1, "path": self.root}])[1][0])

    def test_historical_contradictions_override_approval(self):
        for title, narration in [("Archivo:Arturo Uslar Pietri El Nacional.jpg", "El dictador Juan Vicente Gómez gobernaba."),
                                 ("File:Presidential Standard of Venezuela (1970-1997).png", "En 1948 ocurrió el golpe.")]:
            with patch.object(qa.settings, "GEMINI_API_KEY", "test"), patch.object(qa, "_jpeg_part", return_value=b""), \
                    patch.object(qa, "_call_vision", return_value={"verdicts": [{"scene": 1, "approved": True}]}):
                item = dict(idx=1, path=self.root, source_kind="archive", source_title=title, narration=narration)
                self.assertFalse(qa.audit_images_batch([item], topic="Romulo Gallegos")[1][0])

    def test_no_double_skip_in_ranked_candidates(self):
        seen = set()
        pool = [dict(url=c, title=c, license="test") for c in "ABC"]
        with patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
            got = [images._fetch_from_wiki_pool(pool, self.root, "9:16", i, seen) for i in range(3)]
        self.assertEqual(got, pool)

    def test_recreation_disclosure_survives_merges_without_altering_script(self):
        s = script_for("Primera escena", "Segunda escena", "Última escena")
        imgs = [self.root / f"scene_{i:03d}.png" for i in (1, 2, 3)]
        qa.save_manifest(self.root, {"scenes": {"1": {"source": "manual"},
                                              "2": {"source": "fal"}, "3": {"source": "cloudflare_ai"}}})
        scenes, paths = video.apply_scene_merges(s.scenes, imgs, {2: 1})
        self.assertEqual(paths, [imgs[0], imgs[2]])
        self.assertFalse(scenes[0].location_date_tag)
        self.assertEqual(video.AI_LABEL, scenes[-1].location_date_tag)
        self.assertIsNone(s.scenes[-1].location_date_tag)

    def test_resume_rejects_different_voice(self):
        from src.job_version import digest
        audio_file = self.root / "a.mp3"
        srt = self.root / "s.srt"
        audio_file.write_bytes(b"voice")
        srt.write_text("test")
        srt.with_suffix(".voice.json").write_text(json.dumps(dict(
            audio_sha256=digest(audio_file), alignment_sha256=digest(self.script_path),
            aspect_ratio="9:16", subtitles={".srt": digest(srt)})))
        args = self.script_path, srt, self.script, audio_file, self.root / "aligned.json", self.root / "copied.srt", "9:16"
        main._copy_alignment(*args)
        self.assertEqual((self.root / "copied.srt").read_text(), "test")
        audio_file.write_bytes(b"new voice")
        with self.assertRaises(ValueError):
            main._copy_alignment(*args)

    def test_unaudited_cache_can_be_rejected_and_repaired(self):
        p = self.root / "scene_001.png"
        Image.effect_noise((256, 256), 64).save(p)
        sig = images._prompt_signature(self.script.scenes[0], "9:16")
        qa.save_manifest(self.root, {"scenes": {"1": {"source": "pexels", "audit": "unaudited", "prompt_sig": sig}}})
        def candidate(dest, index):
            Image.effect_noise((256, 256), 75).save(dest)
            return {"title": "new"}
        with patch.object(images.settings, "ENABLE_IMAGE_QA_GATEKEEPER", True), \
                patch.object(images, "_collect_wiki_pool", return_value=[]), \
                patch.object(images, "_build_source_plan", return_value=[("pexels", candidate)]), \
                patch.object(images, "audit_images_batch", side_effect=[
                    {1: (False, "bad", ["WATERMARK_OR_TEXT"], 1)}, {1: (True, "ok", [], 9)}]):
            images.generate_images_for_scenes(self.script.scenes, self.root, aspect_ratio="9:16", repair=True)
        self.assertEqual(qa.load_manifest(self.root)["scenes"]["1"]["audit"], "approved")

    def test_invalid_render_keeps_last_good_master(self):
        self.video.write_bytes(b"previous")
        def corrupt(**kwargs):
            kwargs["output_video_path"].write_bytes(b"broken")
            return kwargs["output_video_path"]
        with patch("src.motion_assembler.assemble_video_motion", side_effect=corrupt):
            with self.assertRaises(RuntimeError):
                video.assemble_video(self.script.scenes, [self.root / "image.png"], self.root / "audio.wav",
                                     output_video_path=self.video, temp_dir=self.root, render_engine="motion_html")
        self.assertEqual(self.video.read_bytes(), b"previous")

    def test_stale_master_never_reaches_publisher(self):
        self.video.write_bytes(b"previous")
        self.report.write_text(json.dumps(dict(status="needs_review", pending_render=True,
                                               video_path=str(self.video))), encoding="utf-8")
        with patch.object(main, "publish_social", return_value={"youtube": {"status": "success"}}) as pub:
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            pub.assert_not_called()

    def test_unsigned_and_failed_masters_cannot_publish(self):
        self.video.write_bytes(b"previous")
        report = dict(status="passed", video_path=str(self.video))
        with patch.object(main, "publish_social", return_value={"youtube": {"status": "success"}}) as pub:
            self.report.write_text(json.dumps(report))
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            report.update(status="needs_review", reasons=["identidad incorrecta"])
            stamp_master(report, self.root, self.video)
            self.report.write_text(json.dumps(report))
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            pub.assert_not_called()

    def test_only_pending_platforms_are_sent_on_manual_retry(self):
        self.video.write_bytes(b"validated")
        report = dict(status="passed", video_path=str(self.video))
        stamp_master(report, self.root, self.video)
        self.report.write_text(json.dumps(report))
        ok = {"status": "success"}
        with patch.object(main, "publish_social", side_effect=[
                {"youtube": ok, "instagram": {"status": "error"}, "tiktok": {"status": "error"}},
                {"tiktok": ok}, {"instagram": ok}]) as pub:
            platforms = ["youtube", "instagram", "tiktok"]
            self.assertFalse(main.publish_job(self.root, platforms, None, None))
            main.publish_job(self.root, ["tiktok"], None, None)
            self.assertNotEqual(json.loads(self.report.read_text())["status"], "published")
            self.assertTrue(main.publish_job(self.root, platforms, None, None))
            self.assertEqual(pub.call_args.kwargs["platforms"], ["instagram"])
            self.assertEqual(json.loads(self.report.read_text())["status"], "published")

    def test_render_cannot_certify_inputs_changed_during_assembly(self):
        self.video.write_bytes(b"old")
        self.report.write_text(json.dumps(dict(status="needs_review", topic="escritor",
                                               video_path=str(self.video), pending_render=True)))
        def edit(**kwargs):
            self.script_path.write_text(self.script.model_copy(update={"hook_text": "changed"}).model_dump_json())
            self.video.write_bytes(b"new")
            return self.video
        with patch.object(main, "_verify_job_voice"), \
                patch.object(main, "run_quality_gate", return_value=qa.GateResult(passed=True)), \
                patch.object(main, "assemble_video", side_effect=edit):
            with self.assertRaisesRegex(RuntimeError, "cambiaron"):
                main.reassemble_job(self.root)
        self.assertTrue(json.loads(self.report.read_text())["pending_render"])

    def test_legacy_render_rechecks_unverified_voice(self):
        with patch.object(main, "process_audio_and_align", side_effect=audio.NarrationError("directivas")):
            with self.assertRaisesRegex(audio.NarrationError, "directivas"):
                main._verify_job_voice(self.root, self.script, {"topic": "escritor"}, "9:16")

    def test_stamp_detects_changed_media_or_subtitles(self):
        from src.job_version import stamp_master, is_current
        report = {"status": "passed"}
        self.video.write_bytes(b"video")
        stamp_master(report, self.root, self.video)
        self.assertTrue(is_current(report, self.root, self.video))
        self.video.write_bytes(b"other")
        self.assertFalse(is_current(report, self.root, self.video))
        self.video.write_bytes(b"video")
        (self.root / "subtitles").mkdir()
        (self.root / "subtitles" / "subtitles.ass").write_bytes(b"changed")
        self.assertFalse(is_current(report, self.root, self.video))

    def test_bad_voice_retries_once_and_prepare_cannot_publish(self):
        def synth(**kw):
            kw["output_path"].write_bytes(b"style" if kw.get("turns") else b"plain")
            return kw["output_path"]
        def align(**kw):
            if kw["audio_path"].read_bytes() != b"plain":
                raise audio.NarrationError("direcciones")
            kw["srt_output_path"].write_text("test")
            kw["srt_output_path"].with_suffix(".voice.json").write_text("{}")
            return kw["scenes"], kw["srt_output_path"]
        def generate(**kw):
            p = kw["output_dir"] / "scene_001.png"
            Image.effect_noise((150, 250), 60).save(p)
            qa.save_manifest(p.parent, {"scenes": {"1": {"audit": "approved"}}})
            return [p]
        self.script.scenes[0].tone = "grave"  # la segunda toma va sin tonos: primero, que se entienda
        args = main.build_parser().parse_args(["--topic", "escritor", "--skip-video", "--publish-all",
                                               "--output-name", "master", "--output-dir", str(self.root)])
        self.video.write_bytes(b"old")
        cache = self.root / "cache"
        cache.mkdir()
        with patch.object(main, "JOBS_DIR", self.root / "jobs"), patch.object(main, "OUTPUT_DIR", self.root), \
                patch.multiple(main.settings, IMAGES_DIR=cache, SCRIPT_JSON_PATH=cache / "script.json",
                               ALIGNED_SCENES_PATH=cache / "aligned_scenes.json", NARRATION_AUDIO_PATH=cache / "voice.mp3",
                               SUBTITLES_SRT_PATH=cache / "subtitles.srt"), \
                patch.object(main, "generate_script", return_value=self.script), \
                patch.object(main, "synthesize_voice", side_effect=synth) as tts, \
                patch.object(main, "process_audio_and_align", side_effect=align), \
                patch.object(main, "generate_images_for_scenes", side_effect=generate), \
                patch.object(main, "publish_social") as pub:
            self.assertEqual(main.execute_pipeline(args), [])
            self.assertEqual(tts.call_count, 2)
            pub.assert_not_called()
            job = next((self.root / "jobs").iterdir())
            self.assertTrue(json.loads((job / "quality_report.json").read_text(encoding="utf-8"))["pending_render"])
            self.assertEqual(self.video.read_bytes(), b"old")

    def test_queue_only_retries_failed_platforms(self):
        self.report.write_text(json.dumps({"status": "queued"}))
        with patch.object(queue, "QUEUE_DIR", self.root / "queue"), \
                patch.object(queue, "_reaudit_pending", return_value=True), \
                patch.object(queue, "run_quality_gate", return_value=qa.GateResult(passed=True)), \
                patch.object(queue, "assemble_video", return_value=self.video), \
                patch.object(main, "publish_social", return_value={"youtube": {"status": "success"},
                                                                 "tiktok": {"status": "error"}}):
            self.video.write_bytes(b"test")
            entry = queue.enqueue(dict(job_dir=str(self.root), script_path=str(self.script_path),
                                       images_dir=str(self.root), topic="test", video_path=str(self.video),
                                       contact_sheet="contact.png", audio_path="audio.mp3", platforms=["youtube", "tiktok"]))
            counts = queue.process_queue(main.publish_queued, require_approval=False)
            self.assertEqual(counts["published"], 0)
            self.assertEqual(json.loads(entry.read_text(encoding="utf-8"))["platforms"], ["tiktok"])

    def test_clean_keeps_job_and_shared_media(self):
        temp = self.root / "temp"
        temp.mkdir()
        clip = temp / "clip_001.mp4"
        clip.write_bytes(b"test")
        with patch.object(main, "TEMP_DIR", temp), patch.object(main, "JOBS_DIR", self.root), \
                patch.object(main, "execute_single_video_job", return_value=None):
            main.execute_pipeline(main.build_parser().parse_args(["--clean"]))
        self.assertFalse(clip.exists())
        self.assertTrue(self.script_path.exists())

    def test_long_hold_is_split_without_changing_total_time(self):
        s = self.script.scenes[0].model_copy(update={"duration": 29.0})
        shots, _, _ = video._prepare_shot_plan([s], [self.video], None, False, {})
        self.assertLessEqual(max(x[1] for x in shots), 7.5)
        self.assertAlmostEqual(sum(x[1] for x in shots), 29)

    def test_ass_rounding_across_minute(self):
        self.assertEqual(audio._format_timestamp_ass(59.998), "0:01:00.00")

    def test_silent_or_truncated_media_is_not_a_master(self):
        from src.media_validation import inspect_master
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=1080x1920:r=30:d=1",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:d=1", "-c:v", "libx264", "-preset", "ultrafast",
                        "-c:a", "aac", str(self.video)], check=True)
        with self.assertRaises(RuntimeError):
            inspect_master(self.video, "9:16", 1)

    def test_mix_does_not_drop_fractional_last_audio_block(self):
        wav, mixed = self.root / "voice.wav", self.root / "mixed.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                        "sine=frequency=400:sample_rate=48000:duration=4.116", str(wav)], check=True)
        ok, error = sound_design._run_sound_mix(wav, wav, mixed, 4.116, [])
        self.assertTrue(ok, error)
        self.assertAlmostEqual(sound_design._probe_duration(mixed), 4.116, places=3)

    def test_old_map_approval_is_rechecked_on_reassembly(self):
        image = self.root / "scene_001.png"
        Image.effect_noise((240, 240), 70).save(image)
        qa.save_manifest(self.root, {"scenes": {"1": {"source": "wikipedia_article", "audit": "approved",
                                                       "credit": {"title": "Spanish North America.png"}}}})
        scenes = script_for("Las costas de América del Sur.").scenes
        self.assertFalse(qa.run_quality_gate([image], self.root / "sheet.png", scenes=scenes).passed)

    def test_failed_identity_check_requires_review_even_if_mergeable(self):
        paths = [self.root / f"scene_{i:03d}.png" for i in (1, 2)]
        for image in paths:
            Image.effect_noise((240, 240), 70).save(image)
        result = qa.evaluate_gate(paths, {"scenes": {"1": {"audit": "approved"},
                                 "2": {"audit": "rejected", "issues": ["ARCHIVE_CONFLICT"]}}})
        self.assertFalse(result.passed)
        self.assertEqual(result.merges, {2: 1})

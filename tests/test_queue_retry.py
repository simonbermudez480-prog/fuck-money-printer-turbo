"""Regresiones de cola y compresión. Solo archivos temporales y publicadores simulados."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import buffer_publisher as buffer
from src import publish_queue as queue
from src.job_version import is_current
from src.quality_gate import GateResult
from src.script_generator import Scene, ScriptOutput, VideoMetadata


class QueueRetryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = self.root / "quality_report.json"
        self.master = self.root / "master.mp4"
        self.master.write_bytes(b"video")
        script = ScriptOutput(
            metadata=VideoMetadata(title="Historia", description="Test", tags=[]),
            scenes=[Scene(scene_id=1, narration_text="Historia", visual_prompt="test",
                          subject_name="Rómulo Gallegos", start_time=0, end_time=1, duration=1)],
            narration_full="Historia",
        )
        path = self.root / "script.json"
        path.write_text(script.model_dump_json(), encoding="utf-8")
        self.enterContext(patch.object(queue, "QUEUE_DIR", self.root / "queue"))
        self.qa = self.enterContext(patch.object(queue, "audit_images_batch",
                                                 return_value={1: (True, "ok", [], 9)}))
        self.enterContext(patch.object(queue, "run_quality_gate", return_value=GateResult(passed=True)))
        self.render = self.enterContext(patch.object(queue, "assemble_video", return_value=self.master))
        self.path = queue.enqueue(dict(job_dir=str(self.root), script_path=str(path), images_dir=str(self.root),
                                       video_path=str(self.master), contact_sheet=str(self.root / "sheet.png"),
                                       audio_path="audio.wav", platforms=["youtube", "tiktok"], privacy="private",
                                       aspect_ratio="16:9", burn_subtitles=False, render_engine="motion_html"))

    def test_partial_then_missing_then_success(self):
        publish = Mock(side_effect=[{"youtube": {"status": "success"}, "tiktok": {"status": "error"}},
                                    {}, {"tiktok": {"status": "success"}}])
        for _ in range(2):
            self.assertEqual(queue.process_queue(publish, False)["waiting"], 1)
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(saved["platforms"], ["tiktok"])
            self.assertEqual(saved["privacy"], "private")
        self.assertEqual(queue.process_queue(publish, False)["published"], 1)
        self.assertTrue((queue.QUEUE_DIR / "done" / self.path.name).exists())
        self.assertEqual(self.qa.call_args.args[0][0]["subject_name"], "Rómulo Gallegos")
        self.assertEqual(self.render.call_args.kwargs["aspect_ratio"], "16:9")
        self.assertFalse(self.render.call_args.kwargs["burn_subtitles"])
        self.assertEqual(self.render.call_args.kwargs["render_engine"], "motion_html")
        self.assertEqual(publish.call_args.args[0]["platforms"], ["tiktok"])

    def test_interruption_after_saving_partial_success(self):
        def interrupted(*args):
            (self.root / "publication.json").write_text(
                json.dumps({"platforms": {"youtube": {"status": "success"}}}), encoding="utf-8")
            raise RuntimeError("interrumpido")

        self.assertEqual(queue.process_queue(interrupted, False)["waiting"], 1)
        (queue.QUEUE_DIR / "aaa.json").write_text("{", encoding="utf-8")
        publish = Mock(return_value={"tiktok": {"status": "success"}})
        self.assertEqual(queue.process_queue(publish, False), {"published": 1, "needs_review": 0, "waiting": 1})
        self.assertEqual(publish.call_args.args[0]["platforms"], ["tiktok"])

    def test_pending_and_discarded_do_not_render(self):
        publish = Mock()
        for report in ({"pending_render": True}, {"status": "discarded"}):
            self.report.write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(queue.process_queue(publish, False)["needs_review"], 1)
            (queue.QUEUE_DIR / "needs_review" / self.path.name).replace(self.path)
        self.render.assert_not_called()
        publish.assert_not_called()

    def test_edited_inputs_cannot_be_recertified_by_queue(self):
        (self.root / "script.json").write_text("{}", encoding="utf-8")
        publish = Mock()
        self.assertEqual(queue.process_queue(publish, False)["needs_review"], 1)
        self.render.assert_not_called()
        publish.assert_not_called()

    def test_retry_uses_the_same_approved_master(self):
        self.report.write_text('{"status":"queued"}', encoding="utf-8")
        publish = Mock(side_effect=[{"youtube": {"status": "success"}}, {"tiktok": {"status": "success"}}])
        self.assertEqual(queue.process_queue(publish, False)["waiting"], 1)
        self.assertEqual(queue.process_queue(publish, False)["published"], 1)
        self.assertEqual(self.render.call_count, 1)

    def test_report_stamped_before_publish(self):
        self.report.write_text('{"status":"queued","reasons":["old"],"title":"Historia"}', encoding="utf-8")

        def render(**kwargs):
            kwargs["media_report"]["duration"] = 42
            return self.master

        def publish(entry, path):
            report = json.loads(self.report.read_text(encoding="utf-8"))
            self.assertEqual(report["title"], "Historia")
            self.assertIn("master_sha256", report)
            self.assertTrue(is_current(report, self.root, path))
            self.assertEqual(report["media_report"]["duration"], 42)
            self.assertEqual(report["reasons"], [])
            return {p: {"status": "success"} for p in entry["platforms"]}

        self.render.side_effect = render
        self.assertEqual(queue.process_queue(publish, False)["published"], 1)

    def test_the_copy_for_social_networks_keeps_full_hd(self):
        with self.master.open("wb") as f:
            f.truncate(60 * 1024 * 1024)

        def encode(cmd, **kwargs):
            # El primer intento se pasa de peso; el segundo cabe.
            with Path(cmd[-1]).open("wb") as f:
                f.truncate((24 if run.call_count == 1 else 21) * 1024 * 1024)
            return SimpleNamespace(returncode=0)

        for seconds, scaled in ((70.0, False), (158.0, True)):
            with self.subTest(seconds=seconds), patch.object(buffer, "_is_readable_video", return_value=True), \
                    patch.object(buffer, "_video_seconds", return_value=seconds), patch.object(buffer, "_detect_video_encoder", return_value="h264_qsv"), \
                    patch.object(buffer.subprocess, "run", side_effect=encode) as run:
                web = buffer._get_upload_ready_video(self.master)
                self.assertLessEqual(web.stat().st_size, 22 * 1024 * 1024)
                self.assertEqual(run.call_count, 2)
                self.assertEqual("-vf" in run.call_args.args[0], scaled)
                self.assertIn("h264_qsv", run.call_args.args[0])
                web.unlink()

    def test_web_cache_depends_on_master_content(self):
        with self.master.open("wb") as f:
            f.truncate(23 * 1024 * 1024)

        def encode(cmd, **kwargs):
            Path(cmd[-1]).write_bytes(b"web")
            return SimpleNamespace(returncode=0)

        with patch.object(buffer, "_is_readable_video", return_value=True), patch.object(buffer, "_video_seconds", return_value=60.0), \
                patch.object(buffer, "_detect_video_encoder", return_value="libx264"), \
                patch.object(buffer.subprocess, "run", side_effect=encode) as run:
            buffer._get_upload_ready_video(self.master)
            buffer._get_upload_ready_video(self.master)
            self.assertEqual(run.call_count, 1)
            with self.master.open("r+b") as f:
                f.write(b"new")
            buffer._get_upload_ready_video(self.master)
            self.assertEqual(run.call_count, 2)

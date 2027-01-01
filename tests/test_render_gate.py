"""FR-40: una imagen rechazada no se muestra, pero tampoco tira un documental entero. Sin proveedores."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import main
from src import quality_gate as qa
from src.job_version import digest
from src.script_generator import Scene, ScriptOutput, VideoMetadata
from src.video_assembler import apply_scene_merges

TOPIC = "La historia de Teresa de la Parra"


def setUpModule():
    """Sin red: ni el revisor final ni la búsqueda de más fotos forman parte de estas pruebas."""
    for name in ("main.final_review.review", "main._more_photos"):
        off = patch(name, return_value=0)
        off.start()
        unittest.addModuleCleanup(off.stop)


class RenderGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.images = self.root / "images"
        self.images.mkdir()

    def job(self, total=10, rejected=(), subjects=None):
        """Trabajo con el guion alineado, voz sellada y el manifiesto tal como lo deja el auditor."""
        scenes = [Scene(scene_id=i, narration_text=f"Frase {i} sobre Teresa de la Parra.", visual_prompt=f"plano {i}",
                        archive_queries=[f"Teresa de la Parra {i}"], subject_name=(subjects or {}).get(i),
                        start_time=i - 1.0, end_time=float(i), duration=1.0) for i in range(1, total + 1)]
        self.script = ScriptOutput(metadata=VideoMetadata(title="Teresa", description="", tags=[]), scenes=scenes,
                                   narration_full=" ".join(s.narration_text for s in scenes))
        entries, paths = {}, []
        for i in range(1, total + 1):
            paths.append(self.images / f"scene_{i:03d}.png")
            Image.effect_noise((240, 426), 40 + i * 3).save(paths[-1])
            source = "manual" if (subjects or {}).get(i) else "cloudflare_ai"
            entries[str(i)] = dict(source=source, audit="approved", issues=[], impact=5)
            if i in rejected:
                entries[str(i)].update(audit="rejected", issues=["SUBJECT_MISMATCH"])
        qa.save_manifest(self.images, {"topic": TOPIC, "aspect_ratio": "9:16", "scenes": entries})
        return paths

    def gate(self, paths):
        return qa.run_quality_gate(paths, self.root / "sheet.png", scenes=self.script.scenes)

    def test_the_three_rejections_of_the_failed_job_can_be_covered(self):
        gate = self.gate(self.job(22, rejected=(8, 14, 22)))
        self.assertFalse(gate.passed)
        self.assertTrue(gate.renderable)
        self.assertEqual(gate.merges, {8: 7, 14: 13, 22: 21})
        self.assertIn("8, 14, 22", " ".join(gate.reasons))

    def test_opening_and_long_gaps_still_stop_the_render(self):
        for rejected in [(1,), (4, 5, 6), (2, 4, 6)]:
            with self.subTest(rejected=rejected):
                self.assertFalse(self.gate(self.job(10, rejected=rejected)).renderable)

    def test_the_studio_engine_always_renders_and_never_shows_a_rejected_picture(self):
        for rejected in [(1,), (4, 5, 6), (2, 4, 6)]:
            with self.subTest(rejected=rejected):
                gate = qa.evaluate_gate(self.job(10, rejected=rejected), qa.load_manifest(self.images), "all")
                self.assertTrue(gate.passed)
                self.assertTrue(gate.renderable)
                self.assertEqual(gate.failing_scenes, set(rejected))

    def test_unchecked_facts_ask_for_review(self):
        gate = qa.run_quality_gate(self.job(10), self.root / "sheet.png", scenes=self.script.scenes, text_cover="all", unverified=["Sin contrastar."])
        self.assertFalse(gate.passed)
        self.assertTrue(gate.renderable)
        self.assertEqual(gate.reasons, ["Sin contrastar."])

    def test_the_studio_engine_asks_for_review_when_little_is_left(self):
        gate = qa.evaluate_gate(self.job(10, rejected=(1, 2, 3, 4, 5)), qa.load_manifest(self.images), "all")
        self.assertFalse(gate.passed)
        self.assertTrue(gate.renderable)
        self.assertIn("5 de 10", " ".join(gate.reasons))

    def test_a_portrait_never_covers_a_sentence_about_someone_else(self):
        people = {1: "Teresa de la Parra", 5: "Gabriela Mistral", 6: "Lydia Cabrera"}
        paths = self.job(10, rejected=(6,), subjects=people)
        gate = self.gate(paths)
        self.assertEqual(gate.merges, {6: 4})
        scenes, shown = apply_scene_merges(self.script.scenes, paths, gate.merges)
        self.assertEqual(shown[5], paths[3])
        self.assertEqual(len(scenes), 10)
        # El retrato de la protagonista sí puede acompañar una frase sobre ella.
        self.assertEqual(self.gate(self.job(10, rejected=(2,), subjects=people)).merges, {2: 1})

    def test_covered_job_is_rendered_for_review_and_never_marked_as_passed(self):
        paths = self.job(10, rejected=(6,))
        video = self.root / "video.mp4"
        (self.root / "aligned_scenes.json").write_text(self.script.model_dump_json(), encoding="utf-8")
        (self.root / "quality_report.json").write_text(json.dumps(dict(
            topic=TOPIC, video_path=str(video), contact_sheet=str(self.root / "sheet.png"), render_engine="ffmpeg")), encoding="utf-8")

        def render(**kw):
            # Las fusiones se aplican dentro del montaje: el trabajo llega crudo y con el mapa de cobertura.
            self.assertEqual(kw["merges"], {6: 5})
            self.assertEqual(sum(s.duration for s in kw["scenes"]), 10)
            video.write_bytes(b"master")
        # La imagen rechazada nunca se enseña: apply_scene_merges la sustituye por la escena que la cubre.
        scenes, shown = apply_scene_merges(self.script.scenes, paths, {6: 5})
        self.assertNotIn(paths[5], shown)

        with patch.object(main, "_verify_job_voice"), patch.object(main, "assemble_video", side_effect=render):
            self.assertFalse(main.reassemble_job(self.root))
        report = json.loads((self.root / "quality_report.json").read_text("utf-8"))
        self.assertEqual(report["status"], "needs_review")
        self.assertEqual(report["merged_scenes"], {"6": 5})
        self.assertEqual(report["master_sha256"], digest(video))
        with patch.object(main, "publish_social") as publish:
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            publish.assert_not_called()

    def test_manual_override_publishes_but_never_with_a_stale_master(self):
        paths = self.job(10, rejected=(6,))
        video = self.root / "video.mp4"
        (self.root / "aligned_scenes.json").write_text(self.script.model_dump_json(), encoding="utf-8")
        (self.root / "quality_report.json").write_text(json.dumps(dict(
            topic=TOPIC, video_path=str(video), contact_sheet=str(self.root / "sheet.png"), render_engine="ffmpeg")), encoding="utf-8")

        def render(**kw):
            video.write_bytes(b"master")

        with patch.object(main, "_verify_job_voice"), patch.object(main, "assemble_video", side_effect=render):
            self.assertFalse(main.reassemble_job(self.root))
        report = json.loads((self.root / "quality_report.json").read_text("utf-8"))
        self.assertEqual(report["status"], "needs_review")

        results = {"youtube": {"status": "success", "message": "ok"}}
        with patch.object(main, "publish_social", return_value=results) as publish:
            # Sin confirmación expresa sigue bloqueado; con ella publica (confirmación manual en la interfaz).
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            publish.assert_not_called()
            self.assertTrue(main.publish_job(self.root, ["youtube"], None, None, allow_unreviewed=True))
            publish.assert_called_once()
        report = json.loads((self.root / "quality_report.json").read_text("utf-8"))
        self.assertEqual(report["status"], "published")

        # Un máster desactualizado no se publica ni con confirmación: no es el video que se revisó.
        report["status"] = "needs_review"
        report["input_version"] = "0" * 16
        (self.root / "quality_report.json").write_text(json.dumps(report), encoding="utf-8")
        with patch.object(main, "publish_social", return_value=results) as publish:
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None, allow_unreviewed=True))
            publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()

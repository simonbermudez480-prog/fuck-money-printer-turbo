import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

from src import scene_motion as motion
from src.job_version import digest, input_version
from src.script_generator import Scene
from src.video_assembler import _prepare_shot_plan


class SceneMotionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.job = Path(root.name)
        self.image = self.job / "images/scene_001.png"
        self.image.parent.mkdir()
        frame = Image.new("RGB", (540, 960), "white")
        ImageDraw.Draw(frame).ellipse((90, 120, 400, 780), fill="#405254")
        frame.save(self.image)
        self.scene = Scene(scene_id=1, start_time=2, end_time=8, duration=6,
                           narration_text="Navegó por la laguna.", visual_prompt="historic map")
        self.note = self.image.with_suffix(".motion.json")
        self.route = dict(kind="route", sha256=digest(self.image), cue="laguna",
                          points=[[.15, .5], [.5, .48], [.85, .5]])

    def plan(self, words=()):
        return motion.plan_scene(self.scene, self.image, "", words, 2)

    def test_route_requires_matching_file_and_narrative(self):
        version = input_version(self.job)
        self.assertIsNone(self.plan())
        self.note.write_text(json.dumps(self.route))
        self.assertNotEqual(version, input_version(self.job))
        self.assertEqual(self.plan().kind, "route")
        self.scene.narration_text = "Otro viaje"
        self.assertIsNone(self.plan())
        self.scene.narration_text = "La laguna"
        Image.new("RGB", (540, 960), "black").save(self.image)
        self.assertIsNone(self.plan())

    def test_invalid_coordinates_do_not_draw(self):
        for points in ([[0, 0]], [[.5, .5], [1.4, .2]], [[0, 0], [0, 0]]):
            self.note.write_text(json.dumps(dict(self.route, points=points)))
            self.assertIsNone(self.plan())

    def test_ocr_only_highlights_unique_spoken_word_and_uses_local_clock(self):
        self.scene.visual_prompt = "Printed document"
        self.scene.highlight_word = "laguna"
        match = {"text": "LAGUNA", "box": [.25, .3, .57, .35]}
        with patch.object(motion, "_ocr_words", return_value=[match, match]):
            self.assertIsNone(self.plan())
        with patch.object(motion, "_ocr_words", return_value=[match]):
            plan = self.plan([{"text": "laguna.", "start": 6.0}])
            self.assertEqual(plan.kind, "underline")
            self.assertTrue(3 < plan.reveal < 4)
            self.scene.narration_text = "Otro lugar"
            self.assertIsNone(self.plan())

    def test_partial_path_follows_distance_not_vertex_count(self):
        points = [(0, 0), (1, 0), (1, 9)]
        self.assertEqual(motion.trace(points, .5)[-1], (1, 4))
        self.assertEqual(motion.trace(points, 1)[-1], (1, 9))

    def test_coast_follows_printed_line_at_river_mouth(self):
        # Puntos leídos en el mapa original de 914 x 524, no en la animación.
        points = motion._COAST
        for x, y in ((810, 417), (620, 438), (610, 430), (600, 424)):
            a, b = next((a, b) for a, b in zip(points, points[1:]) if a[0] >= x > b[0])
            self.assertAlmostEqual(a[1] + (b[1]-a[1])*(x-a[0])/(b[0]-a[0]), y, delta=2)

    def test_no_highlight_under_subtitles_or_for_empty_ocr(self):
        self.scene.visual_prompt = "Printed document"
        self.scene.highlight_word = "laguna"
        for data in ([None], [{"text": "laguna", "box": [.3, .73, .6, .78]}]):
            with patch.object(motion, "_ocr_words", return_value=data):
                self.assertIsNone(self.plan())

    def test_annotated_shots_do_not_restart_on_quick_cut_or_twist(self):
        self.scene.narrative_beat = "twist"
        self.note.write_text(json.dumps(self.route))
        plans = motion.plan_motion([self.scene], [self.image], None)
        shots, _, _ = _prepare_shot_plan([self.scene], [self.image], None, True, {}, plans=plans)
        self.assertEqual([s[1] for s in shots], [6])

    def test_portrait_and_detail_produce_distinct_motion(self):
        self.scene.visual_prompt = "Vintage photograph"
        self.scene.subject_name = "Santiago Mariño"
        self.scene.shot_type = "dramatic_close_up"
        portrait = self.plan()
        self.assertEqual(portrait.kind, "depth")
        self.scene.subject_name = None
        self.scene.shot_type = "macro_detail"
        detail = self.plan()
        self.assertEqual(detail.kind, "detail")
        a = motion.Plate(self.image, portrait, (540, 960))
        b = motion.Plate(self.image, detail, (540, 960))
        self.assertTrue(ImageChops.difference(a.frame(0), a.frame(5)).getbbox())
        self.assertTrue(ImageChops.difference(a.frame(5), b.frame(5)).getbbox())

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src import video_assembler as video
from src.image_generator import _fit_with_blurred_background
from src.script_generator import Scene


class EditorialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(video.settings, "CHANNEL_WATERMARK", ""))

    def test_dates_never_compete_with_title_stat_or_closing(self):
        for w, h in [(1080, 1920), (1920, 1080)]:
            layers = video.render_editorial_overlays(
                self.root, w, h, 16, h > w, hook_text="Un escritor en la presidencia",
                closing_question="¿Por qué duró nueve meses su gobierno?",
                timeline_nodes=[dict(label="1948", start=0, full_label="CARACAS · 1948"),
                                dict(label="1949", start=6, full_label="MÉXICO · 1949")],
                scene_tags=[(0, 5, "CARACAS · 1948"), (6, 12, "MÉXICO · 1949")],
                stat_callouts=[(6, 12, "9 MESES", "twist")])
            ordered = sorted(layers, key=lambda layer: layer["start"])
            self.assertTrue(any("callout" in layer["path"].name for layer in ordered))
            for a, b in zip(ordered, ordered[1:]):
                self.assertLessEqual(a["end"], b["start"])
            for layer in ordered:
                with Image.open(layer["path"]) as im:
                    self.assertLessEqual(layer["x"] + im.width, w)
                    self.assertLessEqual(layer["y"] + im.height, h)

    def test_no_generic_titles_or_repeated_date(self):
        layers = video.render_editorial_overlays(
            self.root, 1080, 1920, 16, True, hook_text="El día que todo cambió",
            scene_tags=[(5, 11, "CARACAS · 1948")],
            stat_callouts=[(5, 11, "1948", "twist")])
        self.assertEqual(len(layers), 1)

    def test_disclosure_is_not_suppressed_by_a_title(self):
        layers = video.render_editorial_overlays(
            self.root, 1080, 1920, 10, True, hook_text="El exilio de Gallegos",
            scene_tags=[(0, 6, video.AI_LABEL)])
        self.assertTrue(any(x["start"] == 0 and x["end"] == 6 and not x["fade_in"] for x in layers))

    def test_document_title_uses_the_empty_margin_above_the_map(self):
        for document in (True, False):
            layers = video.render_editorial_overlays(
                self.root, 1080, 1920, 10, True, hook_text="La costa de Ojeda",
                scene_tags=[(0, 6, "CARIBE · 1499")], document_opening=document)
            self.assertEqual([x["path"].name for x in layers], ["overlay_hook.png", "overlay_timeline_01.png"], "el lugar y la fecha salen cuando se va el titular")
            self.assertGreater(layers[1]["start"], layers[0]["end"])
            with Image.open(layers[0]["path"]) as frame:
                # Texto opaco, a diferencia de la sombra translúcida.
                ink = frame.getchannel("A").point(lambda a: 255 if a == 255 else 0).getbbox()
                bottom = layers[0]["y"] + ink[3]
                self.assertEqual(bottom < 520, document)

    def test_document_retains_both_margins_without_a_panoramic_crop(self):
        raw = Image.new("RGB", (2000, 900), "white")
        raw.paste("red", (0, 0, 40, 900))
        raw.paste("blue", (1960, 0, 2000, 900))
        frame = _fit_with_blurred_background(raw, 1080, 1920)
        row = [frame.getpixel((x, 900)) for x in range(1080)]
        self.assertIn((255, 0, 0), row)
        self.assertIn((0, 0, 255), row)
        scene = Scene(scene_id=1, duration=5, narration_text="El recorrido.", visual_prompt="Antique map")
        img = self.root / "map.png"
        shots, _, _ = video._prepare_shot_plan(
            [scene], [img], None, True, {str(img): img}, {str(img): self.root / "raw.jpg"})
        self.assertFalse(any(shot[4] for shot in shots))

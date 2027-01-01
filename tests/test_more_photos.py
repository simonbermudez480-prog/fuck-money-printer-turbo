"""Fase 52: más de una foto por escena. Un video típico repetía una foto en cinco planos y dejaba once del propio tema sin usar."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from src import image_generator, more_photos, quality_gate, script_generator as scripts

LONG = "En 1933 el taller de Bailadores movía tres trapiches con agua del río y daba luz."  # 16 palabras: cabe una más


def photo(code, name="Luis Zambrano", **extra):
    return dict(code=code, title=f"File:{code}.jpg", label=f"{name} {code}", article_title=name, url=f"https://upload.wikimedia.org/{code}.jpg", license="CC BY 4.0",
                author=f"Autor {code}", description="", attribution_required=True, width=2000, height=1500, **extra)


def scene(n, text=LONG, **extra):
    return scripts.Scene(scene_id=n, narration_text=text, visual_prompt="a workshop", **extra)


class RoomTests(unittest.TestCase):
    def test_a_photo_every_two_or_three_seconds(self):
        self.assertEqual([more_photos.room(scene(1, " ".join(["palabra"] * n))) for n in (6, 9, 12, 16, 20, 40)], [0, 0, 1, 1, 2, 2])

    def test_what_is_read_in_big_letters_needs_no_more(self):
        for part in ("pregunta 1", "cuenta"):
            self.assertEqual(more_photos.room(scene(1, part=part)), 0, part)
        self.assertGreater(more_photos.room(scene(1, part="veredicto 1")), 0)


class AddPhotosTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shade = 0
        self.scenes = [scene(1), scene(2), scene(3, "Murió en Tovar.")]
        for n in (1, 2, 3):
            self.paint(self.dir / f"scene_{n:03d}.png")
        self.catalog = [photo("A1"), photo("A2"), photo("A3"), photo("A4")]
        self.manifest = {"topic": "Luis Zambrano", "aspect_ratio": "9:16", "scenes": {
            str(n): {"source": "archive_catalog", "audit": "approved", "credit": self.catalog[0] if n == 1 else photo(f"X{n}"), "prompt_sig": "x"} for n in (1, 2, 3)}}
        quality_gate.save_manifest(self.dir, self.manifest)
        self.enterContext(patch.object(more_photos, "_wikimedia_search", return_value=()))
        self.enterContext(patch.object(more_photos, "_collect_wiki_pool", return_value=[]))
        self.enterContext(patch.object(more_photos, "find_duplicates", return_value={}))

    def paint(self, path):
        self.shade += 23
        Image.new("RGB", (400, 700), (self.shade % 255, 90, 120)).save(path)
        Image.new("RGB", (400, 300), (self.shade % 255, 90, 120)).save(path.with_name(f"{path.stem}_raw.jpg"))

    def run_it(self, choices, verdict=lambda item: True, scenes=None):
        def download(meta, path, *_, **__):
            self.paint(path)
            return meta
        picked = more_photos.Choices(choices=[more_photos.Choice(scene=n, codes=codes) for n, codes in choices])
        audit = lambda items, **_: {it["idx"]: (verdict(it), "motivo", [], 7) for it in items}
        with patch.object(more_photos, "_ask", return_value=picked) as self.ask, patch.object(more_photos, "_download_candidate", side_effect=download), \
                patch.object(more_photos, "audit_images_batch", side_effect=audit):
            added = more_photos.add_photos(self.dir, scenes or self.scenes, self.catalog, "9:16", "1930, Venezuela", "Luis Zambrano")
        return added, quality_gate.load_manifest(self.dir)["scenes"]

    def code(self, n):
        """Código con el que se ofrecen las fotos al modelo: F1, F2…"""
        return f"F{n}"

    def test_unused_photos_reach_the_scenes_that_have_room(self):
        added, entries = self.run_it([(1, ["F1"]), (2, ["F2"]), (3, ["F3"])])
        self.assertEqual(added, 2, "la escena 3 dura un suspiro")
        self.assertEqual([m["id"] for m in entries["1"]["more"]], ["1b"])
        self.assertEqual(entries["1"]["more"][0]["credit"]["code"], "A2", "la A1 ya sale en la escena 1")
        self.assertTrue((self.dir / "scene_001b.png").is_file() and (self.dir / "scene_001b_raw.jpg").is_file())
        self.assertNotIn("more", entries["3"])

    def test_a_photo_is_used_once(self):
        _, entries = self.run_it([(1, ["F1"]), (2, ["F1", "F2"])])
        used = [m["credit"]["code"] for n in "12" for m in entries[n].get("more", [])]
        self.assertEqual(sorted(used), sorted(set(used)))

    def test_only_what_the_reviewer_approves_stays(self):
        added, entries = self.run_it([(1, ["F1"]), (2, ["F2"])], verdict=lambda it: "A3" not in str(it.get("source_title")))
        self.assertEqual((added, len(entries["1"]["more"]), "more" in entries["2"]), (1, 1, False))
        self.assertFalse(list(self.dir.glob("scene_002b*")), "lo rechazado no deja archivos")

    def test_without_a_reviewer_nothing_is_added(self):
        with patch.object(more_photos, "_ask", return_value=more_photos.Choices(choices=[more_photos.Choice(scene=1, codes=["F1"])])), \
                patch.object(more_photos, "_download_candidate", side_effect=lambda m, p, *_, **__: self.paint(p) or m), patch.object(more_photos, "audit_images_batch", return_value=None):
            self.assertEqual(more_photos.add_photos(self.dir, self.scenes, self.catalog, "9:16", "", "x"), 0)
        self.assertFalse(list(self.dir.glob("scene_001b*")))

    def test_running_it_twice_does_not_pile_up(self):
        self.run_it([(1, ["F1"])])
        added, entries = self.run_it([(1, ["F1"]), (2, ["F2"])])
        self.assertEqual((added, [m["id"] for m in entries["1"]["more"]]), (1, ["1b"]))

    def test_small_photos_and_the_secret_of_a_riddle_are_not_offered(self):
        self.catalog = [photo("A1"), {**photo("A2"), "width": 500, "height": 400}, photo("B1", "Bailadores"), photo("A3")]
        hidden = [scene(1, hide="Luis Zambrano"), scene(2)]
        self.run_it([], scenes=hidden)
        offered = self.ask.call_args.args[0]
        self.assertEqual([m["code"] for m in offered[1]], ["B1"], "antes de la respuesta, ninguna del protagonista")
        self.assertEqual([m["code"] for m in offered[2]], ["B1", "A3"])

    def test_if_the_model_does_not_answer_the_best_ranked_is_tried(self):
        with patch.object(more_photos, "_ask", side_effect=RuntimeError("saturado")), patch.object(more_photos, "_rank_archive", side_effect=lambda s, c: list(c)), \
                patch.object(more_photos, "_download_candidate", side_effect=lambda m, p, *_, **__: self.paint(p) or m), \
                patch.object(more_photos, "audit_images_batch", side_effect=lambda items, **_: {it["idx"]: (True, "", [], 5) for it in items}):
            self.assertEqual(more_photos.add_photos(self.dir, self.scenes, self.catalog, "9:16", "", "x"), 2)


class AroundTests(unittest.TestCase):
    """Lo que rodea a las fotos añadidas: créditos, caché y cambios de la foto principal."""
    def test_the_added_photos_are_credited(self):
        with tempfile.TemporaryDirectory() as folder:
            quality_gate.save_manifest(Path(folder), {"scenes": {"1": {"source": "archive_catalog", "audit": "approved", "credit": photo("A1"), "more": [
                {"id": "1b", "source": "wikimedia_scene", "audit": "approved", "credit": photo("A2")}]}}})
            text, ai = quality_gate.media_credits(Path(folder))
        self.assertIn("Autor A1", text)
        self.assertIn("Autor A2", text)
        self.assertFalse(ai)

    def test_another_video_does_not_inherit_them(self):
        shared = {"prompt_sig": "x", "audit": "approved", "more": [{"id": "1b"}]}
        self.assertEqual(image_generator._shared_entry(shared), {"prompt_sig": "x", "audit": "approved"})

    def test_changing_the_main_photo_keeps_the_others(self):
        before = {"source": "pexels", "more": [{"id": "1b"}]}
        self.assertEqual(more_photos.keep(before, {"source": "manual"}), {"source": "manual", "more": [{"id": "1b"}]})
        self.assertEqual(more_photos.keep({}, {"source": "manual"}), {"source": "manual"})

    def test_a_new_sentence_drops_the_ones_that_contradict_it(self):
        entry = {"more": [{"id": "1b", "source": "wikimedia_scene", "credit": photo("A2")}, {"id": "1c", "source": "wikimedia_scene", "credit": photo("A3")}]}
        with patch.object(more_photos, "_archive_conflict", side_effect=lambda item, *_: "otra persona" if "A3" in item["source_title"] else ""):
            more_photos.recheck(entry, scene(1), "Luis Zambrano")
        self.assertEqual([m["id"] for m in entry["more"]], ["1b"])


if __name__ == "__main__":
    unittest.main()

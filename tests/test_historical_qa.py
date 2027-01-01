"""Regresiones de la fase 32: ninguna consulta o descarga real."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import image_generator as images, quality_gate as qa, wiki_media as wiki


class HistoricalQATests(unittest.TestCase):
    def audit(self, title="", narration="", subject=None, **overrides):
        item = dict(idx=1, path=Path("."), source_kind="archive", source_title=title,
                    narration=narration, subject_name=subject)
        verdict = dict(scene=1, approved=True, detected_issues=[], relevance=9, identity=9,
                       period=9, quality=8, variety=7, impact=8, reason="bien")
        verdict.update(overrides)
        with patch.object(qa.settings, "GEMINI_API_KEY", "test"), \
             patch.object(qa, "_jpeg_part", return_value=b""), \
             patch.object(qa, "_call_vision", return_value={"verdicts": [verdict]}):
            return qa.audit_images_batch([item], topic="Rómulo Gallegos")[1]

    def test_strict_json_with_valid_control(self):
        self.assertTrue(self.audit()[0])
        for invalid in (dict(approved="true"), dict(approved=1), dict(scene=True),
                        dict(scene=1.2), dict(period=True), dict(identity=5),
                        dict(quality=None), dict(detected_issues=["IDENTITY"])):
            with self.subTest(invalid=invalid):
                self.assertFalse(self.audit(**invalid)[0])

    def test_conflicts_override_otherwise_valid_scores(self):
        for title, line, subject in [
            ("Archivo:Rómulo_Betancourt.jpg", "Fue elegido.", "Rómulo Gallegos"),
            ("File:Portrait of Romulo Betancourt.jpg", "Rómulo Gallegos fue elegido.", None),
            ("File:Arturo Uslar Pietri El Nacional.jpg", "Gobernó Juan Vicente Gómez.", None),
            ("File:Presidential_Standard_of_Venezuela_(1970–1997).png", "Golpe de 1948.", None),
            ("Archivo:Bandera_de_Venezuela_2006.png", "Golpe de 1948.", None),
        ]:
            with self.subTest(title=title):
                self.assertEqual(self.audit(title, line, subject)[2], ["ARCHIVE_CONFLICT"])

    def test_context_and_matching_portraits_survive(self):
        for title in ("File:Palacio de Miraflores.jpg", "File:Presidential Standard (1940-1950).png",
                      "Archivo:Romulo_Gallegos_2018.jpg", "File:Plaza Bolivar Caracas.jpg"):
            with self.subTest(title=title):
                self.assertTrue(self.audit(title, "Rómulo Gallegos gobernó en 1948.")[0])

    def test_map_cannot_swap_north_and_south_america(self):
        title = "Archivo:Spanish North America.png"
        self.assertEqual(self.audit(title, "Recorrió las costas de América del Sur.")[2], ["ARCHIVE_CONFLICT"])
        self.assertTrue(self.audit(title, "Viajó de Norteamérica a Sudamérica.")[0])
        self.assertTrue(self.audit("File:South America.jpg", "Recorrió Sudamérica.")[0])
        self.assertTrue(self.audit("Archivo:Viajes de Alonso de Ojeda.PNG", "Acompañado por Américo Vespucio.")[0])

    def test_names_and_events(self):
        for topic, text, expected in [
            ("La vida de José Gregorio Hernández", "José Gregorio Pérez", False),
            ("La historia de Sima Rodríguez", "Una sima geológica", False),
            ("Rómulo Gallegos: el escritor", "Romulo Betancourt fue escritor", False),
            ("Alonso de Ojeda", "Alonso de Ojeda navegó", True),
            ("La explosión de Chernóbil (1986)", "El desastre de Chernobil", True),
            ("La guerra del Emú en Australia (1932)", "Guerra del Emú", True),
            ("El hombre que vendió un país que no existía (Gregor MacGregor y Poyais, 1822)",
             "Gregor MacGregor inventó Poyais", True),
            ("La guerra del Emú", "La guerra civil española", False),
        ]:
            with self.subTest(topic=topic):
                self.assertEqual(wiki.topic_matches(topic, text), expected)

    def test_pageimage_needs_relevance(self):
        self.assertFalse(wiki.rank_wiki_images_for_scene(
            [{"title": "File:Brasil.jpg", "is_pageimage": True}], "Caracas", [], "", 1))

    def test_archive_and_stock_do_not_skip_candidates(self):
        pool = [dict(url=c, title=c, license="CC0") for c in "ABCD"]
        with patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta), \
             patch.object(images.settings, "PEXELS_API_KEY", "test"), \
             patch.object(images, "_pexels_search", return_value=pool):
            seen = set()
            self.assertEqual(pool, [images._fetch_from_archive(
                lambda q: pool, "test", [("q", 0)], Path("."), index=i, seen_urls=seen) for i in range(4)])
            seen.clear()
            self.assertEqual(pool, [images._fetch_from_pexels(
                "test", "test", Path("."), index=i, seen_urls=seen) for i in range(4)])

    def test_repair_reaches_scene_and_other_sources_in_eight_rounds(self):
        scene = images.Scene(scene_id=1, visual_prompt="test", narration_text="En 1948.")
        names = ["wikipedia_article", "wikimedia_topic", "wikimedia_scene", "openverse", "pexels", "nasa"]
        calls = []

        def fetch(path, index):
            path.write_bytes(b"x" * 11000)
            return {"title": "test"}

        def reject(items, **kwargs):
            calls.append(items[0]["source_kind"])
            return {1: (False, "incorrecta", ["IDENTITY"], 1)}

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(images.settings, "IMAGES_DIR", Path(tmp)), \
             patch.object(images.settings, "ENABLE_IMAGE_QA_GATEKEEPER", True), \
             patch.object(images, "_collect_wiki_pool", return_value=[]), \
             patch.object(images, "_build_source_plan", return_value=[(n, fetch) for n in names]), \
             patch.object(images, "find_duplicates", return_value={}), \
             patch.object(images, "audit_images_batch", side_effect=reject):
            root = Path(tmp)
            fetch(root / "scene_001.png", 0)
            qa.save_manifest(root, {"scenes": {"1": {
                "source": names[0], "audit": "rejected", "prompt_sig": images._prompt_signature(scene, "9:16"),
                "cascade": {"source": names[0], "tries": {names[0]: 1}},
            }}})
            images.generate_images_for_scenes([scene], root, aspect_ratio="9:16", repair=True)
            entry = qa.load_manifest(root)["scenes"]["1"]
            self.assertEqual(len(calls), 8)
            self.assertEqual(set(entry["cascade"]["tries"]), set(names))
            self.assertEqual(entry["audit"], "rejected")

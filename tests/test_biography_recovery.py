"""Regresiones del trabajo 184631, sin llamadas a proveedores."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import image_generator as images, quality_gate as qa
from src.script_generator import Scene


NAME = "Teresa Carreño"
BIRTH = Scene(scene_id=2, subject_name=NAME, narration_text="Nacida en Caracas, Teresa Carreño era pianista.",
              visual_prompt="vintage grand piano", archive_queries=["Teresa Carreño birth", "Caracas 1853",
                                                                    "Teresa Carreño childhood"])
LEGACY = Scene(scene_id=18, narration_text="Su legado trascendió fronteras geográficas.",
               visual_prompt="empty grand opera house balcony", search_keywords="opera house balcony",
               archive_queries=["American classical music history", "Teresa Carreño cultural impact",
                                "historic opera house"])
CHILD = "File:Teresa Carreno, the child pianist LCCN2003664837.jpg"
BUST = "File:Busto de Teresa Carreño.jpg"
VENUE = "File:Ballet Don Quijote en Teatro Teresa Carreño 2.jpg"


class BiographyRecoveryTests(unittest.TestCase):
    def test_namesake_venue_cannot_stand_in_for_a_person(self):
        for title in (VENUE, "Archivo:Escaleras en Teatro Teresa Carreño.jpg",
                      "File:Teresa Carreno Theater.jpg", "File:Teresa Carreño signature.jpg"):
            with self.subTest(title=title):
                entry = dict(audit="approved", source="wikipedia_article", credit={"title": title})
                self.assertTrue(qa.selection_conflicts([BIRTH], {"scenes": {"1": entry}}))
        theatre = BIRTH.model_copy(update=dict(subject_name=None, narration_text="El Teatro Teresa Carreño.",
                                               archive_queries=["Teatro Teresa Carreño"]))
        self.assertTrue(images._rank_archive(theatre, [{"title": "Archivo:Teatro Teresa Carreño.jpg"}]))

    def test_legacy_prefers_a_tribute_to_an_anonymous_opera_house(self):
        candidates = [{"title": "File:Historic Opera House Balcony.jpg"}, {"title": BUST}, {"title": VENUE}]
        self.assertEqual(images._rank_archive(LEGACY, candidates)[0]["title"], BUST)

    def test_category_recovers_rejected_scenes_without_reusing_reserved_or_unlicensed_images(self):
        contract = SimpleNamespace(wikipedia_titles=[NAME], archive_search_terms=[NAME])
        response = Mock()
        titles = ["File:Teresa Carreno child pianist 1859.jpg", "File:Teresa Carreño portrait.jpg",
                  VENUE, CHILD, BUST, "File:Teresa Carreño at the piano.jpg"]
        response.json.return_value = {"query": {"pages": {
            str(i): {"title": title, "imageinfo": [{
                "mime": "image/jpeg", "url": f"photo{i}", "width": 800, "height": 1200,
                "extmetadata": {"LicenseShortName": {"value": "CC BY-NC" if not i else "CC BY"}}}]}
            for i, title in enumerate(titles)}}}
        seen = {"photo5"}
        images._commons_results.cache_clear()
        self.addCleanup(images._commons_results.cache_clear)
        with patch.object(images.requests, "get", return_value=response) as get, \
                patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
            for scene, title in ((BIRTH, CHILD), (LEGACY, BUST)):
                plan = dict(images._build_source_plan(scene, None, "9:16", contract, 1, seen_urls=seen))
                self.assertIn("wikimedia_category", plan)
                self.assertEqual(qa.SOURCE_KINDS["wikimedia_category"], "archive")
                self.assertEqual(plan["wikimedia_category"](Path("unused"), 0)["title"], title)
        self.assertEqual(get.call_args.kwargs["params"]["gcmtitle"], "Category:Teresa Carreño")
        self.assertEqual(get.call_args.kwargs["params"]["gcmtype"], "file")
        self.assertEqual(seen, {"photo5", "photo3", "photo4"})

    def test_no_biography_pool_for_unrelated_scene(self):
        scene = LEGACY.model_copy(update=dict(archive_queries=["New York City"], narration_text="Visitó Nueva York."))
        contract = SimpleNamespace(wikipedia_titles=[NAME], archive_search_terms=[NAME])
        self.assertNotIn("wikimedia_category", dict(images._build_source_plan(scene, None, "9:16", contract, 1)))

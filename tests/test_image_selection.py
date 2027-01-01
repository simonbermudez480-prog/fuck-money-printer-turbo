"""Selección automática con metadatos de archivo reales, sin red."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import main
from src import image_generator as images, publish_queue as queue, quality_gate as qa, wiki_media as wiki
from src.job_version import stamp_master
from src.script_generator import Scene, ScriptOutput, VideoMetadata


KNOT = dict(title="File:Knife-lanyard-knot-ABOK-787-Final.jpg", is_pageimage=True,
            description="Completed en:Diamond knot (or Knife lanyard knot).", url="rope", license="CC BY-SA 2.5")
BLADE = dict(title="File:Diamond Knife Blade Edge.jpg", url="blade", license="CC BY 3.0",
             description="A diamond knife blade used for cutting sections for transmission electron microscopy.")
ILLINOIS = dict(title="File:University of Illinois College of Medicine, Chicago in 1922.png",
                url="illinois", license="CC0")
CHICAGO = dict(title="File:University of Chicago - Plan of Midway Plaisance.jpg",
               url="chicago", license="CC0")


class SelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.scene = Scene(scene_id=1, narration_text="Un destello de diamante corta la materia invisible.",
                           search_keywords="diamond edge scalpel", archive_queries=[
                               "bisturi de diamante", "diamond knife invention", "Humberto Fernandez-Moran laboratory"],
                           visual_prompt="Macro detail of a diamond scalpel edge")
        self.university = Scene(scene_id=2, narration_text="Trabajó en la Universidad de Chicago.",
                                archive_queries=["University of Chicago history"], visual_prompt="Chicago campus")

    def test_knots_never_compete_for_the_blade_or_patent(self):
        for i, text, queries, keywords in [
            (1, self.scene.narration_text, self.scene.archive_queries, self.scene.search_keywords),
            (12, "Su invención, el bisturí de punta de diamante.", ["diamond knife patent"], "award medal"),
        ]:
            with self.subTest(scene=i):
                self.assertEqual(wiki.rank_wiki_images_for_scene(
                    [KNOT, BLADE], text, queries, keywords, i), [BLADE])
        self.assertEqual(wiki.rank_wiki_images_for_scene(
            [KNOT], "Un nudo de diamante.", ["diamond knot"], "lanyard knot", 1), [KNOT])

    def test_specific_title_beats_cover_and_generic_description(self):
        pool = [{"title": "Archivo:Escudo nacional.jpg", "description": "Venezuela, 1947. Elecciones.",
                 "is_pageimage": True}, {"title": "Archivo:Elecciones_presidenciales_Venezuela.jpg"},
                {"title": "File:Sunset.jpg", "description": "Vintage lighting and history"}]
        ranked = wiki.rank_wiki_images_for_scene(pool, "Venezuela, 1947.",
                                                ["Elecciones presidenciales Venezuela 1947"], "vintage lighting", 1)
        self.assertEqual(ranked[0], pool[1])
        self.assertNotIn(pool[2], ranked)

    def test_exact_institution_not_another_university_in_the_same_city(self):
        self.assertEqual(wiki.rank_wiki_images_for_scene(
            [ILLINOIS, CHICAGO], self.university.narration_text, self.university.archive_queries,
            "university library", 1), [CHICAGO])

    def test_location_of_ministry_must_be_supported_by_metadata(self):
        scene = Scene(scene_id=7, narration_text="Asumió como Ministro de Educación.",
                      visual_prompt="Decree", archive_queries=["Ministro de Educación Venezuela 1958",
                                                              "Ministerio de Educación histórico"])
        unknown = {"title": "File:Palacio Pizzurno, Ministerio de Educación de la Nación.jpg"}
        verified = {"title": "Archivo:Ministerio de Educación.jpg", "description": "Caracas, Venezuela"}
        self.assertEqual(images._rank_archive(scene, [unknown, verified]), [verified])
        entries = {"1": {"source": "wikimedia_scene", "credit": unknown, "audit": "approved"}}
        self.assertIn(1, qa.selection_conflicts([scene], {"scenes": entries}))

    def test_control_center_does_not_match_knot_instructions(self):
        knot = dict(KNOT, title="File:Knife-lanyard-knot-ABOK-787-Through-center.jpg",
                    description="Pass the ends up through the center of the knot.")
        self.assertFalse(wiki.rank_wiki_images_for_scene(
            [knot], "La carrera espacial reclamó su talento.", ["NASA Apollo program history"],
            "nasa launch control center", 14))

    def test_shared_word_in_a_caption_can_identify_an_opaque_filename(self):
        file = {"title": "File:DSC00425.jpg", "description": "Ultramicrotome at the laboratory."}
        self.assertEqual(wiki.rank_wiki_images_for_scene(
            [file], "Un instrumento de precisión.", ["ultramicrotome"], "", 1), [file])

    def test_scene_search_precedes_topic_and_skips_bad_results_before_download(self):
        contract = SimpleNamespace(archive_search_terms=["Chicago"])
        seen = set()
        plan = images._build_source_plan(self.university, None, "9:16", contract, 1, seen_urls=seen)
        names = [name for name, _ in plan]
        self.assertLess(names.index("wikimedia_scene"), names.index("wikimedia_topic"))
        for source, search in [("wikimedia_scene", "_wikimedia_search"), ("openverse", "_openverse_search")]:
            with self.subTest(source=source), patch.object(images, search, return_value=[ILLINOIS, CHICAGO]), \
                    patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
                seen.clear()
                self.assertEqual(dict(plan)[source](self.root/"test.png", 0), CHICAGO)
                self.assertEqual(seen, {"chicago"})

    def test_used_blade_falls_through_to_another_source_not_a_knot(self):
        seen = {"blade"}
        scene = self.scene.model_copy(update={"scene_id": 12, "search_keywords": "award medal",
                                             "archive_queries": ["diamond knife patent", "Vovain award"]})
        medal = dict(title="File:Vovain award medal.jpg", url="medal", license="CC0")
        plan = images._build_source_plan(scene, None, "9:16", None, 1, wiki_pool=[KNOT, BLADE], seen_urls=seen)
        def download(meta, path, *args, **kwargs):
            Image.effect_noise((256, 256), 64).save(path)
            return meta
        with patch.object(images, "_wikimedia_search", return_value=[KNOT, BLADE, medal]), \
                patch.object(images, "_download_candidate", side_effect=download):
            state = {"idx": 12, "pos": 0, "tries": {}, "plan": plan}
            source = images._fetch_next_candidate(state, self.root / "scene_012.png")
        self.assertEqual(source, "wikimedia_scene")
        self.assertEqual(state["meta"], medal)
        self.assertEqual(seen, {"blade", "medal"})

    def test_stock_cannot_reintroduce_a_discarded_knot(self):
        seen = set()
        plan = images._build_source_plan(self.scene, None, "9:16", None, 1, seen_urls=seen)
        with patch.object(images.settings, "PEXELS_API_KEY", "test"), \
                patch.object(images, "_pexels_search", return_value=[KNOT, BLADE]), \
                patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
            self.assertEqual(dict(plan)["pexels"](self.root / "test.png", 0), BLADE)
        self.assertEqual(seen, {"blade"})

    def test_portrait_query_uses_requested_subject_not_just_camera_keywords(self):
        scene = Scene(scene_id=1, subject_name="Rómulo Gallegos", narration_text="Fue elegido presidente.",
                      visual_prompt="Author", search_keywords="man at a desk")
        correct = dict(title="Archivo:Romulo Gallegos.jpg")
        pool = [dict(title="File:Man at desk.jpg"), correct]
        self.assertEqual(images._rank_archive(scene, pool), [correct])

    def test_metaphor_is_not_archive_evidence_even_with_perfect_scores(self):
        result = dict(scene=1, approved=True, detected_issues=[], relevance=10, identity=10, period=10,
                      quality=10, variety=10, reason="Representación visual metafórica adecuada para cortes.")
        with patch.object(qa.settings, "GEMINI_API_KEY", "test"), patch.object(qa, "_jpeg_part", return_value=b""), \
                patch.object(qa, "_call_vision", return_value={"verdicts": [result]}):
            item = dict(idx=1, path=self.root, narration=self.scene.narration_text,
                        source_kind="archive", source_title="File:ABOK-787.jpg")
            self.assertFalse(qa.audit_images_batch([item])[1][0])

    def old_approval(self):
        folder = self.root / "images"
        folder.mkdir()
        dest = folder / "scene_001.png"
        Image.effect_noise((256, 256), 75).save(dest)
        entry = dict(prompt_sig=images._prompt_signature(self.scene, "9:16"), source="wikipedia_article",
                     audit="approved", credit=KNOT, reason="Imagen técnica", impact=9)
        qa.save_manifest(folder, {"scenes": {"1": entry}})
        return dest

    def test_repair_replaces_approved_knot_without_reusing_shared_cache(self):
        dest = self.old_approval()
        def download(meta, path, *args, **kwargs):
            Image.effect_noise((256, 256), 64).save(path)
            return meta
        with patch.object(images.settings, "IMAGES_DIR", dest.parent), \
                patch.object(images.settings, "ENABLE_IMAGE_QA_GATEKEEPER", True), \
                patch.object(images, "_collect_wiki_pool", return_value=[KNOT, BLADE]), \
                patch.object(images, "_wikimedia_search", return_value=()), \
                patch.object(images, "_openverse_search", return_value=()), \
                patch.object(images, "_pexels_search", return_value=()), \
                patch.object(images, "_generate_with_cloudflare_ai", return_value=False), \
                patch.object(images, "_generate_with_pollinations_flux", return_value=False), \
                patch.object(images, "_download_candidate", side_effect=download), \
                patch.object(images, "audit_images_batch", return_value={1: (True, "Cuchilla", [], 8)}):
            images.generate_images_for_scenes([self.scene], dest.parent, aspect_ratio="9:16", repair=True)
        updated = qa.load_manifest(dest.parent)["scenes"]["1"]
        self.assertEqual(updated["credit"], BLADE)
        self.assertEqual(updated["audit"], "approved")

    def test_repair_preserves_manual_and_matching_images_without_downloading(self):
        dest = self.old_approval()
        manifest = qa.load_manifest(dest.parent)
        manifest["scenes"]["1"].update(source="manual", prompt_sig="manual")
        second = dest.parent / "scene_002.png"
        Image.effect_noise((256, 256), 65).save(second)
        manifest["scenes"]["2"] = dict(source="wikimedia_scene", credit=CHICAGO, audit="approved",
                                      prompt_sig=images._prompt_signature(self.university, "9:16"))
        qa.save_manifest(dest.parent, manifest)
        with patch.object(images, "_collect_wiki_pool", side_effect=AssertionError("Descarga innecesaria")):
            images.generate_images_for_scenes([self.scene, self.university], dest.parent, aspect_ratio="9:16",
                                              repair=True)
        self.assertEqual(qa.load_manifest(dest.parent)["scenes"], manifest["scenes"])

    def test_reassembly_rejects_cached_conflict_even_without_vision(self):
        dest = self.old_approval()
        gate = qa.run_quality_gate([dest], self.root/"sheet.png", scenes=[self.scene])
        self.assertFalse(gate.passed)
        self.assertEqual(gate.failing_scenes, {1})

    def test_previously_signed_video_cannot_bypass_new_image_checks(self):
        self.old_approval()
        script = ScriptOutput(scenes=[self.scene], narration_full=self.scene.narration_text,
                              metadata=VideoMetadata(title="Ciencia", description="", tags=[]))
        (self.root/"aligned_scenes.json").write_text(script.model_dump_json(), encoding="utf8")
        video = self.root/"master.mp4"
        video.write_bytes(b"master")
        report = dict(status="passed", video_path=str(video))
        stamp_master(report, self.root, video)
        (self.root/"quality_report.json").write_text(json.dumps(report), encoding="utf8")
        with patch.object(main, "publish_social", return_value={"youtube": {"status": "success"}}) as send:
            self.assertFalse(main.publish_job(self.root, ["youtube"], None, None))
            send.assert_not_called()
        entry = dict(job_dir=str(self.root), script_path=str(self.root/"aligned_scenes.json"),
                     images_dir=str(self.root/"images"), video_path=str(video), platforms=["youtube"],
                     approved_master=report["master_sha256"], input_version=report["input_version"])
        with patch.object(main, "publish_social", side_effect=AssertionError("No publicar")):
            result = queue._process_entry(self.root/"job.json", entry, main.publish_queued, False)
        self.assertEqual(result, "needs_review")

"""Regresiones del trabajo 115455. No se accede a proveedores reales."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import main
from src import image_generator as images, quality_gate as qa, wiki_media as wiki
from src.script_generator import Scene, ScriptOutput, VideoMetadata


def scene(text, queries, keywords="", subject=None, prompt="detail"):
    return Scene(scene_id=1, narration_text=text, archive_queries=queries,
                 search_keywords=keywords, subject_name=subject, visual_prompt=prompt)


NAME = "Humberto Fernández-Morán"
PORTRAIT = scene("Su creador fue un genio.", [NAME, "Venezuelan scientist portrait"],
                 "scientist intense gaze", NAME)
MOON = scene("Analizó muestras lunares.", ["Apollo moon rock samples", "lunar dust analysis",
                                          "NASA microscope samples"], "lunar rock microscope macro")
SNOW = dict(title="File:LT-SEM snow crystal magnification series-3.jpg",
            description="Scanning electron microscope. Most samples of snow crystals are observed by researchers.")
ROCK = dict(title="File:Apollo 11 lunar sample.jpg", description="Moon rock samples collected during Apollo 11")
GROUP = dict(title="Archivo:Eduardo Gonzalez Huerta.jpg",
             description="El Profesor Eduardo González junto al Doctor Humberto Fernández Morán.")
CHICAGO = scene("La Universidad de Chicago lo recibió.", ["University of Chicago 1960s",
                "Humberto Fernandez-Moran Chicago", "university hallway vintage"], "university brick corridor", NAME)


class DocumentarySelectionTests(unittest.TestCase):
    def test_unrelated_approved_images_cannot_survive_cache_or_reassembly(self):
        for sc, source, credit in [
            (PORTRAIT, "pexels", {"title": "A man and woman in a modern lab"}),
            (PORTRAIT, "cloudflare_ai", {}),
            (PORTRAIT, "wikimedia_scene", {"title": "Escuela básica Dr Humberto Fernandez Moran.jpg"}),
            (CHICAGO, "pexels", {"title": "Wide university hallway with red brick arches"}),
            (MOON, "wikipedia_article", SNOW),
            (scene("Avances en nanotecnología.", ["nanotechnology research", "electron microscope lab",
                                                   "modern microchips"]), "wikipedia_article",
             {"title": "File:FLY EYE.jpg", "description": "A house fly eye surface by using Scanning Electron Microscope"}),
            (scene("Lentes superconductores.", ["superconducting lenses", "electron optics"],
                   "superconducting lens lab"), "pexels", {"title": "Telescope fitted with a camera in a modern lab"}),
            (scene("Reconocer su legado.", ["Humberto Fernandez-Moran monument", "venezuelan science history"],
                   "bronze bust monument sunset"), "wikimedia_scene", {"title": "File:Margarita Island Sunset.jpg"}),
            (scene("Partió al exilio.", ["passport vintage document"], prompt="official passport with immigration seals"),
             "cloudflare_ai", {}),
        ]:
            with self.subTest(source=source, title=credit.get("title")):
                entry = dict(source=source, audit="approved", credit=credit, impact=10)
                self.assertIn(1, qa.selection_conflicts([sc], {"scenes": {"1": entry}}))

    def test_named_portrait_from_caption_not_school_or_generic_profession(self):
        pool = [dict(title="File:Escuela Humberto Fernandez Moran.jpg"),
                dict(title="Venezuelan scientist portrait.jpg"), GROUP]
        self.assertEqual(images._rank_archive(PORTRAIT, pool), [GROUP])

    def test_no_mixing_searches_or_incidental_caption_terms(self):
        self.assertEqual(images._rank_archive(MOON, [SNOW, ROCK]), [ROCK])
        other = scene("Investigaba los tejidos.", ["liquid helium microscope", "cryomicroscopy"])
        self.assertEqual(images._rank_archive(other, [dict(title="File:First scanning electron microscope.jpg")]), [])

    def test_object_is_not_its_inventor_or_an_institution_named_after_him(self):
        sc = scene("Un bisturí de diamante.", ["bisturí de diamante", "diamond knife", NAME], "diamond blade")
        blade = {"title": "File:Diamond Knife Blade Edge.jpg"}
        school = {"title": "File:Unidad Educativa Doctor Humberto Fernandez Moran.jpg",
                  "description": "Minutes of Zulia State in 2024 Presidential Elections"}
        sharpener = {"title": "File:Knife sharpener.jpg", "description": "A knife guide and a diamond stone."}
        self.assertEqual(images._rank_archive(sc, [school, sharpener, blade])[0], blade)
        self.assertFalse(images._rank_archive(sc, [school, sharpener]))

    def test_unrelated_high_impact_image_never_overrides_opening_narration(self):
        paths = [Path("knife.png"), Path("snow.png")]
        entries = {"1": dict(audit="approved", source="wikimedia_scene", impact=6),
                   "2": dict(audit="approved", source="wikimedia_scene", credit=SNOW, impact=10)}
        self.assertIsNone(qa.choose_opening_image(paths, {"scenes": entries}, {}))
        self.assertIsNone(qa.choose_opening_image(paths, {"scenes": entries}, {}, opening=MOON))
        entries["2"]["credit"] = ROCK
        self.assertEqual(qa.choose_opening_image(paths, {"scenes": entries}, {}, opening=MOON), paths[1])

    def test_scene_with_no_verified_identity_requires_review_not_silent_merge(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp)/f"scene_{i:03}.png" for i in (1, 2)]
            for path in paths:
                Image.effect_noise((256, 256), 70).save(path)
            qa.save_manifest(Path(tmp), {"scenes": {"1": dict(source="manual", audit="approved"),
                "2": dict(source="procedural", audit="no_source")}})
            gate = qa.run_quality_gate(paths, Path(tmp)/"sheet.png", scenes=[MOON, PORTRAIT])
            self.assertFalse(gate.passed)

    def test_specific_archive_context_and_real_objects_remain_eligible(self):
        for sc, meta in [
            (CHICAGO, {"title": "File:University of Chicago quad.jpg"}),
            (scene("El IVNIC nació.", ["IVNIC laboratorio", "Humberto Fernandez-Moran lab"]), GROUP),
            (scene("Murió en Estocolmo.", ["Stockholm 1999 winter", "Estocolmo street view"]),
             {"title": "File:Snowy stockholm street.jpg", "description": "Stockholm, Sweden"}),
            (scene("Un bisturí de diamante.", ["bisturí de diamante", "diamond knife"]),
             {"title": "File:Diamond Knife Blade Edge.jpg"}),
            (scene("La batalla naval.", ["Batalla de Maracaibo"]), {"title": "Archivo:Batalla_Maracaibo.jpg"}),
            (scene("La misión Apolo.", ["NASA Apollo engineering"]), {"title": "File:Apollo Mission Control - NASA.jpg"}),
        ]:
            with self.subTest(title=meta["title"]):
                self.assertEqual(images._rank_archive(sc, [meta]), [meta])

    def test_no_fake_portrait_even_when_all_archive_sources_fail(self):
        plan = dict(images._build_source_plan(PORTRAIT, None, "9:16", None, 1))
        self.assertTrue(plan)
        self.assertEqual({qa.SOURCE_KINDS[name] for name in plan}, {"archive"})

    def test_strips_date_qualifier_before_resorting_to_generic_campus(self):
        queries = images._scene_archive_queries("", CHICAGO.search_keywords, None, CHICAGO.archive_queries)
        self.assertIn("University of Chicago", queries[:3])

    def test_country_alone_or_a_different_date_cannot_verify_an_event(self):
        for query, title in [("Venezuela history", "Margarita Island, Venezuela.jpg"),
                             ("Caracas 1958", "Caracas 2018.jpg")]:
            with self.subTest(title=title):
                self.assertFalse(images._rank_archive(scene("Se fue al exilio.", [query]), [{"title": title}]))

    def test_nasa_queries_the_actual_mission_and_keeps_the_catalog_record(self):
        def record(title, identifier):
            return {"data": [{"nasa_id": identifier, "title": title, "center": "JSC",
                              "description": "Moon rock samples collected on Apollo 11."}],
                    "links": [{"href": f"https://images-assets.nasa.gov/image/{identifier}~medium.jpg",
                               "render": "image"}]}
        response = Mock(status_code=200)
        response.json.return_value = {"collection": {"items": [record("Apollo 11 lunar samples", "S69")]}}
        plan = dict(images._build_source_plan(MOON, None, "9:16", None, 1))
        self.assertIn("nasa", plan)
        with patch.object(images.requests, "get", return_value=response) as get, \
                patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
            meta = plan["nasa"](Path("unused.png"), 0)
        self.assertEqual(get.call_args_list[0].kwargs["params"]["q"], "Apollo moon rock samples")
        self.assertEqual(meta["title"], "Apollo 11 lunar samples")
        self.assertIn("S69", meta["page_url"])
        self.assertTrue(meta["author"] and meta["license"])

    def test_person_in_caption_does_not_override_explicit_other_portrait(self):
        sc = scene("Gobernó Rómulo Gallegos.", ["Rómulo Gallegos"], subject="Rómulo Gallegos")
        wrong = dict(title="File:Portrait of Romulo Betancourt.jpg",
                     description="Successor of Romulo Gallegos.")
        self.assertEqual(images._rank_archive(sc, [wrong]), [])

    def test_award_name_is_not_two_unrelated_people_or_an_unrelated_medal(self):
        sc = scene("Recibió el premio John Scott.", ["John Scott Award", "John Scott medal 1967"],
                   subject=NAME)
        wrong = [{"title": "File:John Morehead Scott, Andrews Raider Awarded Medal.jpg"},
                 {"title": "File:President John Kennedy congratulates a medal recipient.jpg"}]
        self.assertFalse(images._rank_archive(sc, wrong))

    def test_scene_signature_tracks_changed_archive_target(self):
        revised = MOON.model_copy(update={"archive_queries": ["Apollo 11 landing"]})
        self.assertNotEqual(images._prompt_signature(MOON, "9:16"), images._prompt_signature(revised, "9:16"))

    def test_incidental_institution_cannot_identify_a_different_scientist(self):
        sc = scene("Fundó un instituto.", ["IVIC Caracas", "Instituto Venezolano de Investigaciones Cientificas"])
        person = dict(title="File:Nelson Peña, Reactor Nuclear IVIC.jpg",
                      description="Nelson Peña en el Instituto Venezolano de Investigaciones Científicas.")
        self.assertFalse(images._rank_archive(sc, [person, dict(person, title="File:Ing. Nelson Peña en el IVIC.jpg")]))

    def test_same_wikimedia_file_from_two_sites_is_reserved_only_once(self):
        seen = set()
        url = "https://upload.wikimedia.org/wikipedia/commons/9/99/Eduardo_Gonzalez_Huerta.jpg"
        self.assertTrue(images._claim_url(url + "?utm_source=es.wikipedia.org", seen, None))
        self.assertFalse(images._claim_url(url + "?utm_source=commons.wikimedia.org", seen, None))
        thumb = url.replace("/commons/", "/commons/thumb/") + "/1280px-Eduardo_Gonzalez_Huerta.jpg"
        self.assertFalse(images._claim_url(thumb, seen, None))

    def test_prefer_mission_catalog_before_generic_commons_and_keep_credit(self):
        names = list(dict(images._build_source_plan(MOON, None, "9:16", None, 1)))
        self.assertLess(names.index("nasa"), names.index("wikimedia_scene"))
        with tempfile.TemporaryDirectory() as tmp:
            qa.save_manifest(Path(tmp), {"scenes": {"1": dict(source="nasa", credit=dict(
                author="NASA/JSC", license="NASA Media Usage Guidelines", attribution_required=True))}})
            text, _ = qa.media_credits(Path(tmp))
            self.assertIn("NASA/JSC", text)
            self.assertNotIn("Wikimedia", text)

    def test_anonymous_archive_plate_is_a_valid_context_but_not_a_new_face(self):
        sc = scene("El exilio cambió su carrera científica.", ["electron microscope vintage"],
                   "microscope eyepiece close", NAME)
        diagram = dict(title="File:Electron Microscope.png", description="A diagram of an electron microscope.")
        portrait = dict(title="File:Man at electron microscope.jpg")
        self.assertEqual(images._rank_archive(sc, [portrait, diagram]), [diagram])

    def test_documented_city_and_year_can_establish_the_setting(self):
        sc = scene("Cambió el panorama político.", ["Caracas 1958"], subject=NAME)
        city = dict(title="File:Los Flores de Catia en Caracas - Venezuela 1958.jpg")
        journal = dict(title="File:Boletín del Lar Gallego de Caracas 1958.jpg")
        self.assertEqual(images._rank_archive(sc, [journal, city]), [city])

    def test_named_image_in_caption_requires_positive_link_not_merely_a_mention(self):
        sc = scene("Gobernó Rómulo Gallegos.", ["Rómulo Gallegos"], subject="Rómulo Gallegos")
        wrong = dict(title="File:Romulo Betancourt.jpg", description="Successor of Romulo Gallegos.")
        self.assertFalse(images._rank_archive(sc, [wrong]))

    def test_secondary_instrument_cannot_replace_the_primary_topic_in_wiki_pool(self):
        sc = scene("Avances en nanotecnología.", ["nanotechnology research", "electron microscope lab",
                                                 "modern microchips"], "microchip circuitry macro")
        old = dict(title="File:First scanning electron microscope 1937.jpg")
        self.assertFalse(images._rank_archive(sc, [old]))

    def test_research_building_is_not_a_micrograph(self):
        sc = scene("Avances en nanotecnología.", ["nanotechnology research"], "microchip circuitry macro")
        building = dict(title="File:Georgia Tech Nanotechnology Research Building.jpg")
        self.assertFalse(images._rank_archive(sc, [building]))
        campus = dict(title="File:University of Chicago main building.jpg")
        self.assertEqual(images._rank_archive(CHICAGO, [campus]), [campus])

    def test_mission_and_specimen_beat_a_rock_in_an_unrelated_setting(self):
        sample = dict(title="Apollo 11 lunar sample", description="A moon rock brought to Earth by Apollo 11.")
        generic = dict(title="Moon rock in JPM", description="A moon rock brought to Earth by Apollo 11.")
        self.assertEqual(images._rank_archive(MOON, [generic, sample])[0], sample)

    def test_lead_of_exact_scene_article_is_not_lost_to_opaque_filename(self):
        sc = scene("Cambió las lentes.", ["superconducting lenses", "electron optics"])
        name = "File:Magnetic lens.jpg"
        meta = dict(title=name, description="Magnetic lens", license="CC BY", url="lens")
        response = Mock(status_code=200)
        response.json.return_value = {"query": {"pages": {
            "1": {"title": "Electron optics", "pageimage": "Magnetic_lens.jpg"},
            "2": {"title": "Other page", "pageimage": "Other.jpg"}}}}
        with patch.object(wiki.requests, "get", return_value=response), \
                patch.object(wiki, "_query_imageinfo_batch", return_value=[meta]):
            items = wiki.scene_article_leads(sc.archive_queries, 1080)
        self.assertEqual([m["title"] for m in images._rank_archive(sc, items)], [name])
        self.assertFalse(images._rank_archive(MOON, items))
        self.assertFalse(images._rank_archive(PORTRAIT, items))

    def test_unreviewed_or_rejected_documentary_candidate_cannot_be_silently_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp)/f"scene_{i:03}.png" for i in (1, 2)]
            for path in paths:
                Image.effect_noise((256, 256), 70).save(path)
            for audit in ["unaudited", "rejected"]:
                qa.save_manifest(Path(tmp), {"scenes": {"1": dict(source="manual", audit="approved"),
                    "2": dict(source="wikipedia_article", credit=ROCK, audit=audit)}})
                with self.subTest(audit=audit):
                    self.assertFalse(qa.run_quality_gate(paths, Path(tmp)/"sheet.png", scenes=[PORTRAIT, MOON]).passed)

    def test_mission_specific_source_beats_generic_space_program(self):
        sc = scene("Comenzó la carrera espacial.", ["NASA Apollo program 1960s", "space program technology"])
        wrong = dict(title="File:Soviet space program junk, Museum of Jurassic Technology.jpg")
        right = dict(title="File:NASA Apollo 11 Lunar Lander.jpg")
        self.assertEqual(images._rank_archive(sc, [wrong, right]), [right])

    def test_commons_busy_is_not_cached_as_no_results(self):
        busy = Mock(status_code=200)
        busy.json.return_value = {"error": {"code": "cirrussearch-too-busy-error"}}
        ok = Mock(status_code=200)
        ok.json.return_value = {"query": {"pages": {"1": {"title": "File:Moon rock.jpg", "imageinfo": [{
            "width": 1200, "height": 800, "url": "photo", "mime": "image/jpeg",
            "extmetadata": {"LicenseShortName": {"value": "Public domain"}}}]}}}}
        clock = Mock(return_value=1000.0)
        with patch.object(images.requests, "get", side_effect=[busy, busy, ok]) as get, patch.object(images.time, "sleep"), \
                patch.object(images.time, "monotonic", clock), patch.object(images, "_commons_rest_until", 0.0):
            self.assertEqual(images._wikimedia_search("test-moon-busy", 1080), ())
            # Mientras descansa no se insiste: la escena siguiente pasa a otra fuente sin esperar.
            self.assertEqual(images._wikimedia_search("test-moon-other", 1080), ())
            self.assertEqual(get.call_count, 2)
            clock.return_value += images._COMMONS_REST_S + 1
            self.assertTrue(images._wikimedia_search("test-moon-busy", 1080))

    def test_vision_must_confirm_direct_evidence_not_just_high_scores(self):
        item = dict(idx=1, path=Path("."), **qa.image_context(MOON, "wikimedia_scene", ROCK))
        verdict = dict(scene=1, approved=True, relevance=10, identity=10, period=10,
                       quality=10, variety=10, detected_issues=[], reason="Imagen de apoyo.")
        with patch.object(qa.settings, "GEMINI_API_KEY", "test"), patch.object(qa, "_jpeg_part", return_value=b""), \
                patch.object(qa, "_call_vision", return_value={"verdicts": [verdict]}):
            for match in (None, "atmosphere", "unknown", "direct"):
                verdict["match"] = match
                with self.subTest(match=match):
                    self.assertEqual(qa.audit_images_batch([item])[1][0], match == "direct")

    def test_rejected_first_frame_never_overwrites_master(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / "images"
            folder.mkdir()
            video = root / "previous.mp4"
            video.write_bytes(b"previous")
            (root / "quality_report.json").write_text(json.dumps({"video_path": str(video), "render_engine": "ffmpeg",
                "contact_sheet": str(root / "sheet.png")}), encoding="utf8")
            script = ScriptOutput(metadata=VideoMetadata(title="Ciencia", description="", tags=[]), scenes=[MOON])
            (root / "aligned_scenes.json").write_text(script.model_dump_json(), encoding="utf8")
            Image.effect_noise((256, 256), 70).save(folder / "scene_001.png")
            qa.save_manifest(folder, {"scenes": {"1": dict(source="wikipedia_article", credit=SNOW,
                                                           audit="rejected", issues=["SUBJECT_MISMATCH"])}})
            with patch.object(main, "_verify_job_voice"), patch.object(main, "assemble_video") as render:
                self.assertFalse(main.reassemble_job(root))
                render.assert_not_called()

"""Fase 51: tipos de video. Cada uno tiene su estructura y sus trampas; los datos se comprueban igual en todos."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src import formats, image_generator, quality_gate, research, script_generator as scripts, script_review as review, social_copywriter as social
from src.research import Dossier

ZAMBRANO = """Luis Zambrano (Bailadores, 1901-1990) fue un inventor venezolano. Construyó un motor de veinte piezas sin haber estudiado.
La Universidad de Los Andes le dio un doctorado honorífico en 1984. Fabricó turbinas para dar luz a los pueblos de Mérida.
Tenía un taller en Tovar. Solo cursó hasta tercer grado. """ + "El taller de Tovar movía turbinas con agua. " * 40
CATATUMBO = """El relámpago del Catatumbo es un fenómeno meteorológico de Venezuela. Aparece hasta 260 noches al año sobre el lago de Maracaibo.
Un poema de Lope de Vega, La Dragontea, cuenta que delató a Francis Drake en 1595; es un cuento, no un hecho documentado.
Alcanza doscientas descargas por minuto. """ + "El lago de Maracaibo recibe al río Catatumbo. " * 40


def photo(code, article, label="", item=None):
    return dict(code=code, title=f"File:{code}.jpg", label=label or article, article_title=article, url=f"https://x/{code}", license="CC0", author="A", description="",
                **({"item": item} if item else {}))


RIDDLE = Dossier("Luis Zambrano", "Luis Zambrano (inventor)", "es", ZAMBRANO, [photo("A1", "Luis Zambrano (inventor)"), photo("A2", "Luis Zambrano (inventor)"),
                 photo("B1", "Tovar (Mérida)"), photo("B2", "Bailadores")], format="quien")
MYTH = Dossier("El relámpago del Catatumbo", "Relámpago del Catatumbo", "es", CATATUMBO, [photo("A1", "Relámpago del Catatumbo")], format="mito")


def script(*lines, hook="", title="Prueba", closing=None):
    """Cada línea es (parte, frase)."""
    made = scripts.ScriptOutput(metadata=scripts.VideoMetadata(title=title, description="", tags=[]), hook_text=hook, closing_question=closing,
                                scenes=[scripts.Scene(scene_id=n, narration_text=text, visual_prompt="x", part=part) for n, (part, text) in enumerate(lines, 1)])
    return scripts._sync_narration_full(made)


def riddle(**changes):
    lines = {"pista 1": "Construí un motor de veinte piezas sin haber estudiado.", "pista 2": "Solo cursé hasta tercer grado.", "pista 3": "Fabriqué turbinas para dar luz a los pueblos.",
             "pista 4": "Una universidad me hizo doctor en 1984.", "pista 5": "Tenía un taller en Tovar.", "cuenta": "¿Ya sabes quién soy? Tres. Dos. Uno.", "respuesta": "Soy Luis Zambrano.",
             "final": "Me llamaban inventor en Mérida. ¿Con qué pista lo supiste?", **changes}
    return script(*lines.items(), hook="Un motor sin estudios", title="¿Quién soy? El inventor sin estudios #Shorts")


class RiddleTests(unittest.TestCase):
    fmt = formats.FORMATS["quien"]

    def test_a_good_riddle_passes(self):
        self.assertEqual(self.fmt.problems(riddle(), RIDDLE), [])

    def test_the_answer_never_comes_early(self):
        for part, text in (("pista 3", "Los Zambrano fabricamos turbinas."), ("pista 1", "Luis Zambrano construyó un motor.")):
            with self.subTest(text):
                self.assertIn(part.split()[1], " ".join(self.fmt.problems(riddle(**{part: text}), RIDDLE)))
        early = riddle()
        early.hook_text = "El motor de Zambrano"
        early.scenes[1].location_date_tag = "TALLER ZAMBRANO · 1950"
        text = " ".join(self.fmt.problems(early, RIDDLE))
        self.assertIn("titular", text)
        self.assertIn("rótulo", text)

    def test_a_first_name_alone_gives_nothing_away(self):
        self.assertEqual(self.fmt.problems(riddle(**{"pista 5": "Tenía un taller junto al río San Luis."}), RIDDLE), [])

    def test_missing_or_shuffled_clues_are_sent_back(self):
        lines = [("pista 1", "Construí un motor de veinte piezas."), ("pista 3", "Fabriqué turbinas con agua."), ("pista 2", "Solo cursé hasta tercer grado."), ("final", "Tenía un taller.")]
        text = " ".join(self.fmt.problems(script(*lines), RIDDLE))
        self.assertIn("respuesta", text)
        self.assertIn("pistas", text)

    def test_the_pause_to_think_is_always_the_same(self):
        s = riddle(cuenta="Piénsalo un momento antes de seguir.")
        self.fmt.settle(s, RIDDLE)
        self.assertEqual([x.narration_text for x in s.scenes if x.part == "cuenta"], ["¿Ya sabes quién soy? Tres. Dos. Uno."])
        without = script(*[(p, t) for p, t in (("pista 1", "Construí un motor."), ("respuesta", "Soy Luis Zambrano."), ("final", "Tenía un taller."))])
        self.fmt.settle(without, RIDDLE)
        self.assertEqual([x.part for x in without.scenes], ["pista 1", "cuenta", "respuesta", "final"])

    def test_scenes_before_the_answer_keep_the_secret(self):
        s = riddle()
        s.scenes[0].archive_file, s.scenes[1].archive_file, s.scenes[6].archive_file = "A1", "B1", "A2"
        s.scenes[0].subject_name = "Luis Zambrano"
        self.fmt.settle(s, RIDDLE)
        self.assertEqual([x.hide for x in s.scenes], ["Luis Zambrano"] * 6 + [None] * 2)
        self.assertEqual([x.archive_file for x in s.scenes[:2]] + [s.scenes[6].archive_file], [None, "B1", "A2"])
        self.assertIsNone(s.scenes[0].subject_name)

    def test_the_answer_has_a_face(self):
        s = riddle()
        self.fmt.settle(s, RIDDLE)
        self.assertEqual(s.scenes[6].archive_file, "A1")

    def test_something_that_is_not_a_person_asks_what_am_i(self):
        self.assertIn("¿Qué soy?", self.fmt.rules(Dossier("x", "Relámpago del Catatumbo", "es", CATATUMBO, format="quien"), 184, 12))
        self.assertIn("¿Quién soy?", self.fmt.rules(RIDDLE, 184, 12))
        for lead, person in (("La batalla de Carabobo (24 de junio de 1821) fue decisiva.", False), ("El Vasa (1628) es un navío sueco.", False), ("Yulimar Rojas (Caracas, 21 de octubre de 1995) es una atleta.", True)):
            self.assertEqual(self.fmt.person(Dossier("x", "x", "es", lead, format="quien")), person, lead)

    def test_a_woman_speaks_with_a_womans_voice(self):
        carreno = Dossier("Teresa Carreño", "Teresa Carreño", "es", "Teresa Carreño (Caracas, 1853-1917) fue una pianista venezolana.", format="quien")
        self.assertNotEqual(self.fmt.voice(carreno), self.fmt.voice(RIDDLE))
        gallegos = Dossier("Rómulo Gallegos", "Rómulo Gallegos", "es", "Rómulo Gallegos (Caracas, 1884-1969) fue un novelista venezolano. Doña Bárbara es la novela más leída del país.", format="quien")
        self.assertEqual(self.fmt.voice(gallegos), self.fmt.voice(RIDDLE))


class SecretImageTests(unittest.TestCase):
    def scene(self, **extra):
        return scripts.Scene(scene_id=1, narration_text="Construí un motor.", visual_prompt="an engine", hide="Luis Zambrano", **extra)

    def test_a_photo_that_names_the_answer_is_rejected(self):
        for credit, bad in ((dict(title="File:Luis Zambrano en su taller.jpg"), True), (dict(title="File:x.jpg", description="Retrato del inventor Zambrano"), True),
                            (dict(title="File:Tovar.jpg", description="Plaza de Tovar"), False)):
            item = quality_gate.image_context(self.scene(archive_queries=["Tovar"], search_keywords="Tovar"), "wikimedia_scene", credit)
            with self.subTest(credit):
                self.assertEqual("respuesta" in quality_gate._archive_conflict(item), bad)

    def test_the_reviewer_knows_what_must_not_be_seen(self):
        item = {**quality_gate.image_context(self.scene(), "cloudflare_ai", {}), "idx": 1}
        self.assertIn("Luis Zambrano", quality_gate._build_batch_prompt([item], ""))

    def test_the_reserve_never_offers_the_face(self):
        catalog = [photo("A1", "Luis Zambrano (inventor)"), photo("B1", "Tovar")]
        self.assertEqual(image_generator._catalog_for(self.scene(), catalog), [catalog[1]])
        self.assertEqual(image_generator._catalog_for(scripts.Scene(scene_id=1, narration_text="Soy Luis Zambrano.", visual_prompt="x"), catalog), catalog)

    def test_each_place_of_the_ranking_uses_its_own_photos(self):
        catalog = [photo("A1", "Arepera", item=5), photo("A2", "Harina PAN", item=4)]
        scene = scripts.Scene(scene_id=1, narration_text="Número 4: la harina.", visual_prompt="x", part="puesto 4")
        self.assertEqual(image_generator._catalog_for(scene, catalog), [catalog[1]])


def myth(**changes):
    lines = {"inicio": "Una de estas tres cosas es mentira.", "pregunta 1": "¿Aparece hasta 260 noches al año?", "veredicto 1": "Verdad. Hasta 260 noches sobre el lago.", "prueba 1": "Nace donde el río llega al lago de Maracaibo.",
             "pregunta 2": "¿Delató al pirata Francis Drake?", "veredicto 2": "Mito. Lo cuenta un poema de Lope de Vega.", "prueba 2": "La Dragontea es literatura, no historia.",
             "pregunta 3": "¿Alcanza doscientas descargas por minuto?", "veredicto 3": "Verdad. Doscientas descargas por minuto.", "final": "Sigue ahí cada noche. ¿Cuál te creíste?", **changes}
    return script(*lines.items(), hook="Dos verdades y un mito")


class MythTests(unittest.TestCase):
    fmt = formats.FORMATS["mito"]

    def test_a_good_one_passes(self):
        self.assertEqual(self.fmt.problems(myth(), MYTH), [])

    def test_every_question_needs_its_verdict(self):
        for changes, words in (({"veredicto 2": "Lo cuenta un poema de Lope de Vega."}, "«Mito.» o «Verdad.»"), ({"pregunta 1": "Aparece hasta 260 noches al año."}, "pregunta"),
                               ({"veredicto 2": "Verdad. Lo cuenta un poema."}, "al menos un mito")):
            with self.subTest(words):
                self.assertIn(words, " ".join(self.fmt.problems(myth(**changes), MYTH)))

    def test_the_verdict_must_be_the_agreed_one(self):
        plan = formats.Claims(hook="x", claims=[formats.Claim(question="¿Delató al pirata Francis Drake?", verdict=v, proof="x", quote="x") for v in ("verdad", "mito", "mito")])
        self.assertIn("veredicto 3", " ".join(self.fmt.problems(myth(), Dossier("x", "Relámpago del Catatumbo", "es", CATATUMBO, format="mito", plan=plan))))

    def test_a_claim_without_a_real_quote_is_not_used(self):
        claims = [formats.Claim(question="¿A?", verdict="verdad", proof="x", quote="Aparece hasta 260 noches al año sobre el lago"),
                  formats.Claim(question="¿B?", verdict="mito", proof="x", quote="cuenta que delató a Francis Drake en 1595; es un cuento"),
                  formats.Claim(question="¿C?", verdict="verdad", proof="x", quote="los marineros lo adoraban como a un dios")]
        self.assertEqual([c.question for c in formats._quoted(claims, CATATUMBO)], ["¿A?", "¿B?"])

    def test_the_question_is_not_checked_but_its_verdict_is(self):
        s = myth()
        checks = [scripts.Check(scene=n, quote="", nature="hecho", problem="no figura", misleads=True) for n in range(1, len(s.scenes) + 1)]
        doubted = {d.scene for d in scripts._doubts_from(checks, s, CATATUMBO, self.fmt)}
        self.assertNotIn(1, doubted)
        self.assertNotIn(2, doubted)
        self.assertIn(3, doubted)
        self.assertIn(6, doubted)


ARTICLES = {"Arepera": "La arepera eléctrica fue inventada en Venezuela en 1975.", "Harina PAN": "La harina PAN se vendió por primera vez en 1960.", "Diente roto": "El diente roto es un cuento de Pedro Emilio Coll."}


def ranked(*lines):
    return script(("inicio", "El número uno se usa cada mañana."), *lines, ("final", "Todo empezó en una cocina. ¿Cuál faltó?"), hook="Inventos de aquí")


class ThinkingTimeTests(unittest.TestCase):
    """Entre la pregunta y el veredicto hace falta un momento para contestar."""
    def test_the_pause_goes_after_each_question_and_nothing_is_lost(self):
        import tempfile
        from pathlib import Path
        from pydub import AudioSegment
        from pydub.generators import Sine
        from src.voice_repair import add_pauses
        scenes = myth().scenes
        after = formats.FORMATS["mito"].pauses(scenes)
        self.assertEqual([scenes[n].part for n in after], ["pregunta 1", "pregunta 2", "pregunta 3"])
        take, clock = AudioSegment.empty(), 0.0
        for scene in scenes:
            take += Sine(300).to_audio_segment(1000, volume=-18) + AudioSegment.silent(400, frame_rate=44100)
            clock += 1.4
            scene.end_time = clock - 0.2
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "narration.mp3"
            take.export(path, format="mp3").close()
            add_pauses(path, scenes, after, 900)
            longer = AudioSegment.from_file(path)
        self.assertAlmostEqual(len(longer), len(take) + 3 * 900, delta=120)
        question = round(scenes[1].end_time * 1000)
        self.assertLess(longer[question:question + 800].dBFS, -60)
        self.assertEqual(formats.FORMATS["historia"].pauses(scenes), [])


class GraphicSceneTests(unittest.TestCase):
    """La cuenta atrás y el veredicto llevan rótulo: buscarles foto trajo una molécula de metano para hablar del ozono."""
    def test_only_the_scenes_with_their_own_graphics_skip_the_search(self):
        s = myth()
        s.scenes[5].archive_file = "File:Drake.jpg"
        self.assertEqual([x.part for x in s.scenes if image_generator._tells_itself(x)], ["veredicto 1", "veredicto 3"])
        self.assertEqual([x.part for x in riddle().scenes if image_generator._tells_itself(x)], ["cuenta"])

    def test_a_rejected_image_does_not_take_the_photo_from_another_scene(self):
        same = lambda paths: {max(paths): min(paths)} if len(paths) > 1 else {}
        with patch.object(quality_gate, "is_procedural_placeholder", return_value=False), patch.object(quality_gate, "find_duplicates", side_effect=same):
            verdict = lambda first: quality_gate.evaluate_gate(["a", "a"], {"scenes": {"1": {"audit": first}, "2": {"audit": "approved"}}}, text_cover="all").failing_scenes
            self.assertEqual(verdict("rejected"), {1})
            self.assertEqual(verdict("approved"), {2})

    def test_the_gate_does_not_miss_a_photo_there(self):
        with patch.object(quality_gate, "is_procedural_placeholder", side_effect=lambda p: p == "b"), patch.object(quality_gate, "find_duplicates", return_value={}):
            manifest = {"scenes": {"1": {"audit": "approved"}, "2": {"audit": "graphic"}, "3": {"audit": "approved"}}}
            result = quality_gate.evaluate_gate(["a", "b", "c"], manifest, text_cover="all")
        self.assertEqual((result.passed, result.failing_scenes), (True, set()))


class GraphicFileTests(unittest.TestCase):
    def test_charts_and_molecules_are_not_photos(self):
        from src.wiki_media import usable_images
        page = lambda title, text="": {"title": title, "imageinfo": [{"mime": "image/jpeg", "width": 2000, "height": 1500, "url": "https://x/a.jpg", "extmetadata": {
            "LicenseShortName": {"value": "CC0"}, "ImageDescription": {"value": text}}}]}
        kept = usable_images([page("File:TOR.Seasonal.Global.CLIM.jpeg"), page("File:Metano-3D.png", "Modelo tridimensional de la molécula de metano."), page("File:Chart of the Caribbean, 1750.jpg"),
                              page("File:Climbers in 1920.jpg"), page("File:Fotografía de Zambrano.jpg")])
        self.assertEqual([k["title"] for k in kept], ["File:Chart of the Caribbean, 1750.jpg", "File:Climbers in 1920.jpg", "File:Fotografía de Zambrano.jpg"])


class RankingTests(unittest.TestCase):
    fmt = formats.FORMATS["ranking"]

    def test_it_opens_with_a_promise_about_number_one(self):
        flat = script(("inicio", "Cinco inventos venezolanos cambiaron la cocina."), ("puesto 2", "Número 2: la arepera eléctrica."), ("puesto 1", "Número 1: la harina PAN."))
        self.assertIn("número uno sin decir cuál es", " ".join(self.fmt.problems(flat, self.dossier())))

    def dossier(self):
        found = [Dossier(t, t, "es", x, [photo("A1", t)]) for t, x in list(ARTICLES.items())[:2]]
        return research.combine("2 inventos venezolanos", found, "ranking")

    def test_the_number_in_the_topic_is_respected(self):
        for topic, count in (("5 inventos venezolanos", 5), ("Las tres batallas de Bolívar", 3), ("Top 10 de ríos", 7), ("inventos venezolanos", 5), ("2 inventos", 3)):
            self.assertEqual(self.fmt.count(topic), count, topic)

    def test_each_place_keeps_its_article_and_its_photos(self):
        d = self.dossier()
        self.assertIn("=== PUESTO 2: Arepera ===", d.text)
        self.assertLess(d.text.index("Arepera"), d.text.index("Harina PAN"), "de atrás hacia delante, como se cuenta")
        self.assertEqual([(e["code"], e["item"], e["article_title"]) for e in d.catalog], [("A1", 2, "Arepera"), ("A2", 1, "Harina PAN")])
        self.assertEqual(d.sources, ["Arepera", "Harina PAN"])

    def test_a_good_countdown_passes(self):
        s = ranked(("puesto 2", "Número 2: la arepera eléctrica."), ("puesto 2", "Se inventó en 1975."), ("puesto 1", "Número 1: la harina PAN."), ("puesto 1", "Se vende desde 1960."))
        self.assertEqual(self.fmt.problems(s, self.dossier()), [])

    def test_number_one_is_neither_named_nor_shown_at_the_start(self):
        """La primera cuenta atrás abría con la botella del número 1."""
        d = self.dossier()
        early = script(("inicio", "El número uno es una harina de maíz."), ("puesto 2", "Número 2: la arepera eléctrica."), ("puesto 1", "Número 1: la harina PAN."))
        self.assertIn("no pueden decir cuál es", " ".join(self.fmt.problems(early, d)))
        self.fmt.settle(early, d)
        self.assertEqual([s.hide for s in early.scenes], ["Harina PAN", None, None])
        bottle = quality_gate.image_context(early.scenes[0], "wikipedia_article", dict(title="File:Harina PAN 1kg.jpg"))
        self.assertIn("antes de tiempo", quality_gate._archive_conflict(bottle))
        self.assertEqual(image_generator._catalog_for(early.scenes[0], d.catalog), [])

    def test_places_go_down_and_say_their_name(self):
        d = self.dossier()
        backwards = ranked(("puesto 1", "Número 1: la harina PAN."), ("puesto 2", "Número 2: la arepera eléctrica."))
        self.assertIn("cuenta atrás", " ".join(self.fmt.problems(backwards, d)))
        nameless = ranked(("puesto 2", "Número 2: un invento de cocina."), ("puesto 1", "Número 1: la harina PAN."))
        self.assertIn("Arepera", " ".join(self.fmt.problems(nameless, d)))

    def test_a_photo_of_another_place_is_dropped(self):
        d, s = self.dossier(), ranked(("puesto 2", "Número 2: la arepera eléctrica."), ("puesto 1", "Número 1: la harina PAN."))
        s.scenes[1].archive_file, s.scenes[2].archive_file = "A2", "A2"
        self.fmt.settle(s, d)
        self.assertEqual([s.scenes[1].archive_file, s.scenes[2].archive_file], [None, "A2"])

    def test_a_place_keeps_its_photo_when_the_sentence_names_the_inventor(self):
        """«Número 2: Harina P.A.N. La patentó Luis Caballero Mejías» rechazaba la foto del paquete."""
        scene = scripts.Scene(scene_id=1, narration_text="Número 1: la harina PAN. La patentó Luis Caballero Mejías.", visual_prompt="x", subject_name="Luis Caballero Mejías", part="puesto 1")
        credit = self.dossier().catalog[1]
        self.assertEqual(quality_gate._archive_conflict(quality_gate.image_context(scene, "archive_catalog", credit)), "")
        self.assertNotEqual(quality_gate._archive_conflict(quality_gate.image_context(scene, "archive_catalog", {**credit, "item": None})), "")

    def test_the_same_articles_are_read_again_after_an_edit(self):
        s = ranked(("puesto 2", "Número 2: la arepera eléctrica."))
        s.format, s.sources, s.topic = "ranking", ["Arepera", "Harina PAN"], "2 inventos venezolanos"
        with patch.object(formats.research, "gather", return_value=[Dossier(t, t, "es", x, []) for t, x in list(ARTICLES.items())[:2]]) as read:
            d = formats.dossier_of(s)
        read.assert_called_once_with(["Arepera", "Harina PAN"])
        with patch.object(formats.research, "gather", return_value=[Dossier("Arepera", "Arepera", "es", "x", [])]):
            self.assertEqual(formats.dossier_of(s).text, "", "si falta un artículo, no se contrasta con los puestos cambiados")
        self.assertEqual((d.format, d.topic), ("ranking", "2 inventos venezolanos"))

    def test_without_enough_articles_it_says_so(self):
        ask = lambda *_, **__: formats.Candidates(articles=["Fantasma", "Otro fantasma"])
        with patch.object(formats.research, "gather", return_value=[]), self.assertRaisesRegex(RuntimeError, "más concreto"):
            self.fmt.prepare("5 inventos marcianos", 1.15, ask)

    def test_what_does_not_belong_is_left_out(self):
        found = [Dossier(t, t, "es", x, [photo("A1", t)]) for t, x in ARTICLES.items()]
        found += [Dossier(t, t, "es", x, [photo("A1", t)]) for t, x in (("Vacuna", "Jacinto Convit hizo una vacuna contra la lepra."), )]
        order = formats.Places(hook="x", places=[formats.Place(article=t, fact="x", quote="x") for t in ("Harina PAN", "Arepera", "Vacuna", "Inventado")])
        answers = iter([formats.Candidates(articles=list(ARTICLES)), order])
        with patch.object(formats.research, "gather", return_value=found):
            d = self.fmt.prepare("3 inventos venezolanos", 1.15, lambda *_, **__: next(answers))
        self.assertEqual(d.sources, ["Harina PAN", "Arepera", "Vacuna"])


class SharedTests(unittest.TestCase):
    def test_the_usual_story_does_not_change(self):
        old = Dossier("La historia de Luis Zambrano", "Luis Zambrano (inventor)", "es", ZAMBRANO, [])
        prompt = scripts._build_system_prompt(1.15, 184, 12, "9:16", old)
        self.assertIn("la contradicción que sostiene la historia", prompt)
        self.assertNotIn("'part'", prompt)
        self.assertEqual(old.format, "historia")

    def test_each_type_writes_with_its_own_rules(self):
        for dossier, words in ((RIDDLE, "primera persona"), (MYTH, "«Mito.» o «Verdad.»")):
            prompt = scripts._build_system_prompt(1.15, 184, 12, "9:16", dossier)
            self.assertIn(words, prompt)
            self.assertIn("se quitó la vida", prompt)
            self.assertIn("'archive_queries'", prompt, "las reglas de las imágenes son comunes")
            self.assertNotIn("la contradicción que sostiene la historia", prompt)

    def test_story_rules_do_not_send_back_a_good_riddle(self):
        self.assertEqual([p for p in review.script_problems(riddle(), len(riddle().narration_full.split()), RIDDLE)
                          if "engancha" in p or "muletilla" in p or "cualquier otro" in p], [])

    def test_music_and_colour_come_from_the_type(self):
        for key in ("quien", "mito", "ranking"):
            s = script(("inicio", "Hola."))
            s.visual_contract = scripts.VisualContract(era_setting="x", art_style="x", color_palette="x", lighting_atmosphere="x", shot_progression_rules="x")
            formats.FORMATS[key].dress(s)
            self.assertEqual((s.format, s.visual_contract.music_mood), (key, formats.FORMATS[key].mood))
        self.assertEqual(len({f.mood for f in formats.FORMATS.values()}), 4)

    def test_the_post_never_gives_the_answer_away(self):
        prompt = social._build_social_prompt("Luis Zambrano", "Construí un motor.", 60, note=formats.FORMATS["quien"].social_note("Luis Zambrano"))
        self.assertIn("No reveles la respuesta", prompt)
        bundle = social._generate_deterministic_social_fallback("Luis Zambrano", "Construí un motor.", secret="Luis Zambrano")
        self.assertNotIn("Zambrano", bundle.model_dump_json().replace('"topic":"Luis Zambrano"', "").replace("LuisZambrano", "Zambrano"))

    def test_a_leak_is_rewritten_once_and_then_replaced(self):
        """El texto de Instagram de la primera cuenta atrás contaba cuál era el número 1."""
        s = ranked(("puesto 2", "Número 2: la arepera eléctrica."), ("puesto 1", "Número 1: la harina PAN."))
        s.sources, kind = ["Arepera", "Harina P.A.N."], formats.FORMATS["ranking"]
        secret = kind.secret(s)
        self.assertEqual((secret, formats.FORMATS["quien"].secret(script(("respuesta", "Soy X.")).model_copy(update={"reference_title": "Luis Zambrano (inventor)"}))), ("Harina P.A.N.", "Luis Zambrano"))
        clean = social._generate_deterministic_social_fallback("2 inventos venezolanos", "x")
        leak = clean.model_copy(update={"tiktok": clean.tiktok.model_copy(update={"caption": "La harina PAN, número uno."})})
        for answers, expected in (([leak, clean], clean), ([leak, leak], clean)):
            with patch.object(social, "_generate_with_gemini_cascade", side_effect=answers) as ask, patch.object(social.settings, "GEMINI_API_KEY", "x"):
                got = social.generate_social_copy("2 inventos venezolanos", "x", provider="gemini", note=kind.social_note(secret), secret=secret)
            self.assertEqual(got.tiktok.caption, expected.tiktok.caption)
            self.assertIn("intento anterior", ask.call_args.kwargs["note"])

    def test_parts_survive_the_cleaning_of_the_script(self):
        s = scripts._polish(riddle())
        self.assertEqual([x.part for x in s.scenes][-3:], ["cuenta", "respuesta", "final"])


if __name__ == "__main__":
    unittest.main()

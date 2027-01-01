"""FR-41: el borrador se revisa y se corrige antes de grabarlo. Frases reales del trabajo 20261222_005919."""
import json
import time
import unittest
from unittest.mock import patch

from src import script_generator as scripts, script_review as review
from src.research import Dossier

REFERENCE = """Teresa de la Parra (París, 5 de octubre de 1889-Madrid, 23 de abril de 1936) fue una escritora venezolana.
En 1924 publicó Ifigenia y ganó un concurso literario en París. Mantuvo una estrecha amistad con Gabriela Mistral.
En 1989 sus restos fueron trasladados al Panteón Nacional de Venezuela, en Caracas. """ + "La hacienda Tazón. " * 90


def image(code, title, article="Teresa de la Parra", label=""):
    return dict(code=code, title=f"File:{title}.jpg", label=label or title, article_title=article, url=f"https://x/{code}",
                license="CC0", author="A", description="")


CATALOG = [image("A1", "Teresa de la Parra"), image("A2", "Escultura de Teresa de la Parra"),
           image("B1", "Gabriela Mistral 1922", "Gabriela Mistral"), image("B2", "Panteón Nacional de Caracas", "Panteón Nacional de Venezuela")]
DOSSIER = Dossier("La historia de Teresa de la Parra", "Teresa de la Parra", "es", REFERENCE, CATALOG)


def script(*lines, files=(), closing=None, keyword=None):
    return scripts.ScriptOutput(
        metadata=scripts.VideoMetadata(title="Teresa", description="", tags=[]), closing_question=closing, cta_keyword=keyword,
        narration_full=" ".join(lines),
        scenes=[scripts.Scene(scene_id=i, narration_text=line, visual_prompt="test", archive_file=dict(files).get(i))
                for i, line in enumerate(lines, 1)])


def setUpModule():
    """Sin red: el espectador tiene sus propias pruebas."""
    off = patch("src.viewer.watch", return_value=None)
    off.start()
    unittest.addModuleCleanup(off.stop)


class PolishTests(unittest.TestCase):
    def test_misspelled_year_is_spoken_and_subtitled_as_a_year(self):
        for text, expected in [
            ("En mil novecientos veicuatro, una pluma rompió el silencio.", "En 1924, una pluma rompió el silencio."),
            ("El veintitrés de abril de mil novecientos treinta y seis, su luz se apagó.", "El veintitrés de abril de 1936, su luz se apagó."),
            ("Nacida en mil ochocientos cincuenta y tres.", "Nacida en 1853."),
            ("Regresó en dos mil cuatro.", "Regresó en 2004."),
        ]:
            with self.subTest(text=text):
                self.assertEqual(review.years_to_digits(text), expected)

    def test_ordinary_quantities_are_not_years(self):
        for text in ["Vendió seis mil copias.", "Dos mil personas y mil razones.", "Mil veces lo intentó.", "Tenía treinta y seis años."]:
            self.assertEqual(review.years_to_digits(text), text)

    def test_call_to_comment_and_repeated_question_never_reach_the_voice(self):
        s = script("Su pluma demostró que la literatura podía ser un acto de rebeldía.",
                   "¿Fue Ifigenia el grito de libertad más audaz de la literatura hispanoamericana?",
                   "Comenta CRONICA para recibir la historia completa. ¿Fue Ifigenia el grito de libertad más audaz?",
                   closing="¿Fue Ifigenia el grito de libertad más audaz?", keyword="CRONICA")
        for _ in range(2):
            scripts._polish(s)
            self.assertEqual([x.narration_text for x in s.scenes],
                             ["Su pluma demostró que la literatura podía ser un acto de rebeldía.",
                              "¿Fue Ifigenia el grito de libertad más audaz?"])

    def test_different_questions_and_facts_about_comments_survive(self):
        s = script("¿Quién era Teresa de la Parra?", "Comenta el fallo en 1925.", "Escribe Ifigenia en París.",
                   "¿Fue justa la crítica?", closing="¿Fue justa la crítica?", keyword="CRONICA")
        scripts._polish(s)
        self.assertEqual(len(s.scenes), 4)


class ProblemTests(unittest.TestCase):
    def problems(self, *lines, words=None, files=(), dossier=DOSSIER):
        s = script(*lines, files=files)
        return " ".join(review.script_problems(s, words or len(s.narration_full.split()), dossier))

    def test_short_draft_says_how_many_words_are_missing(self):
        text = self.problems("Teresa de la Parra publicó Ifigenia en París en 1924.", words=30)
        self.assertIn("10 palabras de 30", text)
        self.assertIn("Faltan 20", text)

    def test_facts_missing_from_the_reference_are_pointed_out(self):
        text = self.problems("Teresa de la Parra recibió el premio John Scott en Estocolmo en 1967.", "En 1924 publicó Ifigenia.")
        self.assertIn("1967", text)
        self.assertIn("John Scott", text)
        self.assertNotIn("1924", text)
        without_reference = self.problems("Recibió el premio John Scott en 1967.", dossier=Dossier("Otro tema"))
        self.assertEqual(without_reference, "")

    def test_a_day_without_its_year_is_pointed_out(self):
        """Felipe Pirela: tras hablar de 1971, «el 2 de julio cantó en Caguas» dejaba el crimen de 1972 en el año equivocado."""
        dossier = Dossier("Felipe Pirela", "Felipe Pirela", "es", "Debutó el 2 de julio de 1960. Fue asesinado el domingo 2 de julio de 1972. Se casó el 18 de septiembre. " + "Maracaibo. " * 90, [])
        found = lambda *lines: [p for p in review.script_problems(script(*lines), 60, dossier) if "sin año" in p]
        self.assertEqual(found("Volvió a cantar con Billo en 1971.", "El 2 de julio cantó en Caguas."),
                         ["Escena 2: «2 de julio» va sin año y lo último que se dijo es 1971. Di el año: 1960 o 1972."])
        self.assertEqual(found("Debutó en 1960.", "Fue el 2 de julio, con la orquesta.", "El 2 de julio de 1972 lo mataron.", "Se casó el 18 de septiembre."), [])

    def test_interchangeable_sentences_are_listed(self):
        text = self.problems(
            "En 1924 publicó Ifigenia en París.", "Aunque vivió en el extranjero, su memoria conservaba el calor familiar.",
            "Su pluma se convirtió en pionera indiscutible de la literatura feminista en el continente.",
            "Cada página cuestionaba los límites impuestos a la libertad intelectual de las mujeres.",
            "Mantuvo amistad con Gabriela Mistral.", files=[(1, "A1"), (5, "B1")])
        self.assertIn("Escenas 2, 3, 4", text)

    def test_repeated_idea_is_reported(self):
        text = self.problems("En 1924 publicó Ifigenia en París con enorme éxito.", "Ifigenia se publicó en París en 1924 con enorme éxito.")
        self.assertIn("repite", text)

    def test_picture_of_someone_the_sentence_does_not_name(self):
        self.assertIn("Gabriela Mistral", self.problems("En 1924 publicó Ifigenia en París.", files=[(1, "File:Gabriela Mistral 1922.jpg")]))
        self.assertEqual(self.problems("En París trató a Gabriela Mistral desde 1924.", files=[(1, "File:Gabriela Mistral 1922.jpg")]), "")

    def test_ignoring_the_available_archive_is_a_problem(self):
        lines = [f"En 1924 Teresa de la Parra viajó a París, dato {n} de Ifigenia." for n in "abcdefgh"]
        self.assertIn("archivo", self.problems(*lines))


class QuoteTests(unittest.TestCase):
    """El verificador tiene que demostrar lo que dice con una cita que exista."""
    TEXT = ("Entre las curiosidades se encuentra un cuento sobre el intento de Francis Drake en 1595 para saquear Maracaibo. "
            "Ocurre entre abril y noviembre, hasta 260 veces al año. José Prudencio Padilla venció en la batalla naval del Lago en 1823.")

    def doubts(self, line, quote, nature="hecho", problem=""):
        found = scripts._doubts_from([scripts.Check(scene=1, quote=quote, nature=nature, problem=problem)], script(line), self.TEXT)
        return " ".join(d.truth for d in found)

    def test_a_supported_fact_passes(self):
        self.assertEqual(self.doubts("Se repite 260 veces al año.", "Ocurre entre abril y noviembre, hasta 260 veces al año"), "")

    def test_a_nuance_is_not_an_error(self):
        """Trabajo 20261228_234423: siete frases reescritas por matices dejaron el guion en datos sueltos."""
        check = dict(scene=1, quote="Ocurre entre abril y noviembre, hasta 260 veces al año", nature="hecho", problem="omite los meses")
        for misleads, expected in ((True, 1), (False, 0)):
            found = scripts._doubts_from([scripts.Check(**check, misleads=misleads)], script("Se repite 260 veces al año."), self.TEXT)
            self.assertEqual(len(found), expected)

    def test_a_legend_told_as_a_fact_is_caught_even_if_the_model_misses_it(self):
        quote = "un cuento sobre el intento de Francis Drake en 1595 para saquear Maracaibo"
        self.assertIn("leyenda", self.doubts("Los rayos delataron a Francis Drake.", quote, "leyenda"))
        self.assertEqual(self.doubts("Cuentan que los rayos delataron a Francis Drake.", quote, "leyenda"), "")

    def test_an_invented_quote_proves_nothing(self):
        self.assertIn("no figura", self.doubts("Bolívar lo dibujó en su diario.", "Bolívar dibujó el relámpago en su diario personal"))

    def test_a_year_missing_from_the_article_is_always_a_doubt(self):
        self.assertIn("ese año", self.doubts("Se repite 260 veces al año desde 1960.", "hasta 260 veces al año"))

    def test_the_closing_question_is_not_a_claim(self):
        self.assertEqual(self.doubts("¿Puede un rayo decidir una guerra?", ""), "")


class FactTests(unittest.TestCase):
    """Trabajo 20261227_035451: una leyenda de piratas iba a grabarse como un hecho."""
    LINES = ["Un rayo delató a los piratas.", "Brilla sobre el lago de Maracaibo.", "Ocurre de abril a noviembre.", "Dura hasta 10 horas.",
             "Alcanza 90 descargas por minuto.", "La NASA habló de una nueva capital.", "Lope de Vega lo citó en 1597.", "Sirvió de faro."]

    def correct(self, checks, rewrites, lines=LINES):
        s = script(*lines)
        with patch.object(scripts, "_check_facts", side_effect=checks[1:]), patch.object(scripts, "_rewrite_lines", side_effect=rewrites) as fix:
            return s, scripts._correct_facts(s, DOSSIER, checks[0]), fix

    def test_only_the_marked_sentence_is_rewritten(self):
        doubt = scripts.Doubt(scene=1, said="delató a los piratas", truth="es un cuento")
        s, pending, fix = self.correct([[doubt], []], [{1: "Cuentan que un rayo delató a Francis Drake."}])
        self.assertEqual(pending, [])
        self.assertEqual([x.narration_text for x in s.scenes], ["Cuentan que un rayo delató a Francis Drake.", *self.LINES[1:]])
        self.assertIn("Cuentan que", s.narration_full)

    def test_what_cannot_be_supported_is_never_spoken(self):
        doubt = scripts.Doubt(scene=1, said="delató a los piratas", truth="es un cuento")
        s, pending, fix = self.correct([[doubt], [doubt], [doubt]], [{1: "Un rayo venció a los piratas."}, {1: "Un rayo hundió a los piratas."}])
        self.assertEqual((pending, fix.call_count), ([], 2))
        self.assertNotIn("piratas", s.narration_full)
        self.assertEqual(len(s.scenes), len(self.LINES) - 1)

    def test_a_short_script_asks_for_review_instead_of_disappearing(self):
        doubt = scripts.Doubt(scene=1, said="delató", truth="es un cuento")
        _, pending, _ = self.correct([[doubt], [doubt], [doubt]], [{1: "Un rayo venció."}, {1: "Un rayo hundió."}], self.LINES[:4])
        self.assertIn("no lo respalda", pending[0])

    def test_an_unchecked_script_says_so(self):
        self.assertEqual(self.correct([None], [])[1], [scripts.UNCHECKED])

    def test_labels_of_the_old_sentence_do_not_survive(self):
        s = script("Ganó 500 batallas en un año.")
        s.scenes[0].stat_callout, s.scenes[0].highlight_word = "500 batallas", "batallas"
        scripts._replace_line(s.scenes[0], "Ganó la batalla de 1823.")
        self.assertEqual((s.scenes[0].stat_callout, s.scenes[0].highlight_word), (None, None))


class PaceTests(unittest.TestCase):
    """Lo que hace que alguien deje el video: apertura plana, cronología y muletillas."""
    BODY = ["Tres editoriales de París rechazaron el libro.", "Ganó el concurso con otro nombre.", "Gabriela Mistral guardó sus cartas.",
            "Los médicos de Suiza le prohibieron escribir.", "Escribió 40 páginas más en la cama."]

    def problems(self, *lines):
        return " ".join(review._pace_problems(script(*lines), DOSSIER))

    def test_a_suicide_is_never_the_hook_nor_explained(self):
        """El guion de Rafael Rangel abría con el método. Las redes retiran esos videos y pueden hacer daño."""
        for prompt in (scripts._angle_prompt(DOSSIER, 8), scripts._build_system_prompt(1.15, 184, 12, "9:16", DOSSIER)):
            self.assertIn("se quitó la vida", prompt)

    def test_the_doubt_stays_open_and_the_end_leads_back_to_the_start(self):
        """El de José Gregorio Hernández contaba el accidente entero en 18 segundos y dedicaba un minuto a sus estudios."""
        angle, writer = scripts._angle_prompt(DOSSIER, 8), scripts._build_system_prompt(1.15, 184, 12, "9:16", DOSSIER)
        self.assertIn("'question'", angle)
        self.assertIn("último tercio", angle)
        self.assertIn("'hooks'", writer)
        self.assertIn("se repite solo", writer)

    def test_flat_openings_are_sent_back(self):
        for flat in ["En 1889 nació en París una escritora.", "El 5 de octubre de 1889 llegó al mundo.", "Nació en París.", "Hoy te cuento la historia de una mujer.",
                     "Teresa de la Parra fue una escritora venezolana que vivió en París y publicó dos novelas muy importantes."]:
            with self.subTest(flat=flat):
                self.assertIn("no engancha", self.problems(flat, *self.BODY))
        for strong in ["Firmó con un nombre falso y ganó el premio.", "Duró nueve días como ministro.", "A los 16 años ya estudiaba medicina en plena guerra."]:
            with self.subTest(strong=strong):
                self.assertNotIn("no engancha", self.problems(strong, *self.BODY))

    def test_tics_empty_praise_and_chronology_are_named(self):
        text = self.problems("Firmó con un nombre falso y ganó el premio.", "Pero nadie lo supo.", "Por eso calló.", "Pero volvió.", "Por eso escribió.",
                             "Además, era una autora brillante.")
        self.assertIn("muletilla", text)
        self.assertIn("«brillante»", text)
        self.assertIn("Escenas 6: se suman", text)
        dated = self.problems("Firmó con un nombre falso.", "En 1924 publicó Ifigenia.", "En 1926 viajó a Cuba.", "En 1929 volvió.", "En 1936 murió.", "Quedó un baúl.")
        self.assertIn("cronología", dated)

    def test_a_good_draft_has_nothing_to_fix(self):
        self.assertEqual(self.problems("Firmó con un nombre falso y ganó el premio.", *self.BODY), "")

    def test_the_short_opening_wins_over_a_padded_one(self):
        s = script("Firmó con un nombre falso y ganó el premio de París tras años de esfuerzo, sacrificio y muchas dudas.", "Nadie lo supo.")
        s.openings = ["Firmó con un nombre falso y ganó el premio"]
        scripts._polish(s)
        self.assertEqual(s.scenes[0].narration_text, "Firmó con un nombre falso y ganó el premio.")


class CascadeTests(unittest.TestCase):
    """Los modelos nuevos van primero, de dos en dos, y nunca bloquean la producción."""
    BUSY, NEVER = "503 UNAVAILABLE", 5.0

    def setUp(self):
        self.enterContext(patch.object(scripts, "_fix_spelling", return_value={}))  # sin red
        self.asked = []
        self.enterContext(patch.multiple(scripts, RETRY_S=0.05, WRITER_SLOW_S=0.3, WRITER_PATIENCE_S=0.8, WRITER_BUDGET_S=30))
        self.enterContext(patch.object(scripts, "_SLOW_WRITERS", set()))
        self.enterContext(patch.object(scripts, "_WAITED", {"seconds": 0.0}))
        self.enterContext(patch.object(scripts, "mark_model_unhealthy"))
        self.enterContext(patch.object(type(scripts.settings), "get_gemini_model_candidates", lambda s: ["rapido", "nuevo1", "nuevo2", "nuevo3"]))
        self.enterContext(patch.object(type(scripts.settings), "GEMINI_WRITER_MODELS", ("nuevo1", "nuevo2", "nuevo3")))

    def cascade(self, answers, **options):
        """Encarga una tarea. 'answers': por modelo, (segundos, error) en orden; el último se repite. Devuelve quién contestó."""
        self.asked = []

        def ask(model):
            self.asked.append(model)
            queue = answers.get(model, [(0, None)])
            seconds, error = queue.pop(0) if len(queue) > 1 else queue[0]
            time.sleep(seconds)
            if error:
                raise RuntimeError(error)
            return model
        return scripts._cascade(ask, "guion", **options)

    def test_two_models_work_at_once_and_the_first_answer_wins(self):
        """Trabajo 20261228_234423: esperar 200 s a uno, y luego 200 s a otro, alargó el guion a 14 minutos."""
        self.assertEqual(self.cascade({"nuevo1": [(self.NEVER, None)], "nuevo2": [(0.1, None)]}), "nuevo2")
        self.assertEqual(sorted(self.asked), ["nuevo1", "nuevo2"], "el tercero guarda su cuota diaria")

    def test_a_rejection_gives_its_place_to_the_next_one(self):
        self.assertEqual(self.cascade({"nuevo1": [(0, self.BUSY)], "nuevo2": [(self.NEVER, None)], "nuevo3": [(0.1, None)]}), "nuevo3")

    def test_a_quick_rejection_deserves_a_second_try(self):
        busy = [(0, self.BUSY)]
        self.assertEqual(self.cascade({"nuevo1": [(0, self.BUSY), (0, None)], "nuevo2": busy, "nuevo3": busy}), "nuevo1")

    def test_a_fast_one_writes_only_when_every_new_model_is_down(self):
        down = {m: [(0, self.BUSY)] for m in ("nuevo1", "nuevo2", "nuevo3")}
        self.assertEqual(self.cascade(down), "rapido")
        self.assertEqual((sorted(self.asked[:-1]), self.asked[-1]), (sorted([*down, *down]), "rapido"))
        self.assertNotEqual(self.cascade({}), "rapido", "un rechazo de segundos no descarta a nadie para el resto del guion")

    def test_a_fast_one_waits_while_a_new_model_is_still_writing(self):
        busy = [(0, self.BUSY)]
        self.assertEqual(self.cascade({"nuevo1": busy, "nuevo2": [(0.5, None)], "nuevo3": busy}), "nuevo2")
        self.assertNotIn("rapido", self.asked)

    def test_patience_runs_out_and_whoever_wasted_it_goes_last(self):
        never = [(self.NEVER, None)]
        self.assertEqual(self.cascade({"nuevo1": never, "nuevo2": never, "nuevo3": never}), "rapido")
        self.cascade({"nuevo3": [(0.05, None)]})
        self.assertEqual(self.asked[0], "nuevo3")

    def test_a_model_without_daily_quota_is_not_asked_twice(self):
        self.cascade({"nuevo1": [(0, "429 RESOURCE_EXHAUSTED GenerateRequestsPerDayPerProjectPerModel")],
                      "nuevo2": [(0, self.BUSY), (0.1, None)], "nuevo3": [(0, self.BUSY)]})
        self.assertEqual(self.asked.count("nuevo1"), 1)

    def test_waiting_has_a_limit_for_the_whole_script(self):
        scripts._WAITED["seconds"] = scripts.WRITER_BUDGET_S
        self.assertEqual((self.cascade({}), self.asked), ("rapido", ["rapido"]))

    def test_checking_facts_does_not_spend_the_new_models(self):
        self.assertEqual((self.cascade({}, quick=True), self.asked), ("rapido", ["rapido"]))
        self.assertIn(self.cascade({"rapido": [(0, self.BUSY)]}, quick=True), ("nuevo1", "nuevo2"), "pero no se queda sin comprobar")

    def test_a_quick_task_insists_on_the_best_fast_model(self):
        """El verificador antiguo objetó que «la NASA» no es «la Administración Nacional de la Aeronáutica y del Espacio»."""
        with patch.object(type(scripts.settings), "get_gemini_model_candidates", lambda s: ["rapido", "antiguo"]):
            self.assertEqual(self.cascade({"rapido": [(0, self.BUSY), (0, None)]}, quick=True), "rapido")
        self.assertEqual(self.asked, ["rapido", "rapido"])

    def write(self, new_models_work):
        """Un guion completo: 'nuevo1' escribe el borrador, con un defecto, y después solo contesta si 'new_models_work'."""
        flawed = script("Teresa de la Parra desafió las convenciones de su época con valentía.", "En 1967 ganó un premio.")
        clean = script("Teresa de la Parra publicó Ifigenia en París en 1924.", "En 1989 su cuerpo llegó al Panteón Nacional de Venezuela.",
                       files=[(1, "A1"), (2, "B2")])
        written = []

        def generate(model_name, revision, **_):
            if model_name != "rapido" and (model_name != "nuevo1" or revision and not new_models_work):
                raise RuntimeError(self.BUSY)
            written.append(model_name)
            draft = clean if revision else flawed
            draft.written_by = model_name
            return draft
        scripts._WAITED["seconds"] = 9999.0  # de un guion anterior
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY=""), \
                patch.object(scripts, "research_topic", return_value=DOSSIER), \
                patch.object(scripts, "_find_angle", return_value=""), patch.object(scripts, "_check_facts", return_value=[]), \
                patch.object(scripts, "_generate_with_gemini", side_effect=generate):
            return scripts.generate_script(DOSSIER.topic, 1, target_words=20), written

    def test_a_fast_model_never_rewrites_what_a_new_one_wrote(self):
        """Trabajo 20261227_215027: el borrador del modelo bueno se cambió por uno del ligero, con menos objeciones y peor historia."""
        result, written = self.write(new_models_work=False)
        self.assertEqual((result.written_by, written), ("nuevo1", ["nuevo1"]))
        self.assertEqual(self.cascade({}), "rapido", "si no pudieron corregirlo, el resto del guion ya no los espera")

    def test_a_new_model_does_correct_its_own_draft(self):
        result, written = self.write(new_models_work=True)
        self.assertEqual(written, ["nuevo1", "nuevo1"])
        self.assertIn("1924", result.narration_full)


class CatalogTests(unittest.TestCase):
    def test_codes_become_files_and_are_used_once(self):
        s = script("Uno", "Dos", "Tres", "Cuatro", files=[(1, "A1"), (2, "b1"), (3, "A1"), (4, "Z9")])
        scripts._assign_catalog(s, DOSSIER)
        self.assertEqual([x.archive_file for x in s.scenes], ["File:Teresa de la Parra.jpg", "File:Gabriela Mistral 1922.jpg", None, None])
        # Se guarda lo asignado y la reserva del protagonista, con sus créditos.
        self.assertEqual([e["code"] for e in s.archive_catalog], ["A1", "A2", "B1"])
        self.assertEqual(scripts.ScriptOutput.model_validate_json(s.model_dump_json()).archive_catalog, s.archive_catalog)

    def test_model_sees_reference_and_catalog_but_is_not_asked_for_internal_fields(self):
        prompt = scripts._build_system_prompt(1, 100, 8, "9:16", DOSSIER)
        self.assertIn("En 1989 sus restos fueron trasladados", prompt)
        self.assertIn("B1 · Gabriela Mistral 1922", prompt)
        self.assertIn("archive_file", json.dumps(scripts.ScriptDraft.model_json_schema()))
        self.assertNotIn("archive_catalog", json.dumps(scripts.ScriptDraft.model_json_schema()))


class RevisionTests(unittest.TestCase):
    GOOD = ["Teresa de la Parra publicó Ifigenia en París en 1924.", "En 1989 su cuerpo llegó al Panteón Nacional de Venezuela."]

    def setUp(self):
        self.enterContext(patch.object(scripts, "_fix_spelling", return_value={}))  # sin red
        self.enterContext(patch.object(scripts, "_find_angle", return_value=""))
        self.facts = self.enterContext(patch.object(scripts, "_check_facts", return_value=[]))

    def generate(self, *drafts, dossier=DOSSIER, words=20):
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY=""), \
                patch.object(scripts, "research_topic", return_value=dossier), \
                patch.object(scripts, "_generate_with_gemini_cascade", side_effect=drafts) as gen:
            return scripts.generate_script("La historia de Teresa de la Parra", 1, target_words=words), gen

    def test_second_attempt_corrects_the_draft_instead_of_starting_over(self):
        bad = script("Teresa de la Parra desafió las convenciones de su época con valentía.", "En 1967 ganó un premio.")
        fixed = script(*self.GOOD, files=[(1, "A1"), (2, "B2")])
        result, gen = self.generate(bad, fixed)
        self.assertIs(result, fixed)
        self.assertIsNone(gen.call_args_list[0].kwargs["revision"])
        draft, problems = gen.call_args_list[1].kwargs["revision"]
        self.assertIs(draft, bad)
        self.assertIn("1967", " ".join(problems))
        self.assertIn("1967", scripts._revision_prompt(draft, problems))

    def test_tones_and_sounds_are_not_chosen_by_the_writer(self):
        """Si rellenara uno, la dirección (src/direction.py) creería que ya están elegidos y no haría nada."""
        good = script(*self.GOOD, files=[(1, "A1"), (2, "B2")])
        good.scenes[0].tone, good.scenes[1].sound = "dramático", "trompetas"
        result, _ = self.generate(good)
        self.assertEqual([(s.tone, s.sound) for s in result.scenes], [(None, None), (None, None)])

    def test_a_worse_correction_does_not_replace_the_draft(self):
        first = script(*self.GOOD)
        worse = script("Teresa de la Parra brilló.", "En 1967 ganó el premio John Scott.")
        result, gen = self.generate(first, worse, worse, words=40)
        self.assertIs(result, first)
        self.assertEqual(gen.call_count, 3)
        self.assertTrue(result.review_notes)

    def test_a_false_fact_weighs_more_than_any_style_problem(self):
        false = script(*self.GOOD, files=[(1, "A1"), (2, "B2")])
        true = script("Teresa de la Parra publicó Ifigenia en París en 1924.", files=[(1, "A1")])
        self.facts.side_effect = [[scripts.Doubt(scene=1, said="publicó", truth="no figura")], [], []]
        result, gen = self.generate(false, true, true, words=20)
        self.assertIs(result, true)
        self.assertIn("no lo respalda", " ".join(gen.call_args_list[1].kwargs["revision"][1]))

    def test_a_story_that_never_names_its_subject_is_fixed_not_thrown_away(self):
        """Trabajo 20261227_034616: tres guiones correctos descartados porque decían «rayo» y no «relámpago»."""
        dossier = Dossier("El relámpago del Catatumbo, la tormenta que no se apaga", "Relámpago del Catatumbo", "es", REFERENCE, CATALOG)
        nameless = [script("Un rayo arruinó el ataque de unos piratas.", "Brilla 260 noches al año sobre un lago.", "Nadie lo apaga.") for _ in range(3)]
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY=""), \
                patch.object(scripts, "research_topic", return_value=dossier), \
                patch.object(scripts, "_generate_with_gemini_cascade", side_effect=nameless) as gen:
            result = scripts.generate_script(dossier.topic, 1, target_words=20)
        self.assertEqual(result.scenes[1].narration_text, "Es el relámpago del Catatumbo. Brilla 260 noches al año sobre un lago.")
        self.assertLessEqual(gen.call_count, 3)
        scripts.validate_topic(dossier.topic, result)

    def test_corrected_topic_travels_with_the_script(self):
        dossier = Dossier("La historia de Teresa de la Parra", "Teresa de la Parra", "es", REFERENCE, CATALOG)
        good = script(*self.GOOD, files=[(1, "A1"), (2, "B2")])
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY=""), \
                patch.object(scripts, "research_topic", return_value=dossier), \
                patch.object(scripts, "_generate_with_gemini_cascade", return_value=good):
            self.assertEqual(scripts.generate_script("la historia de Teresa de la Para", 1, target_words=20).topic, dossier.topic)


if __name__ == "__main__":
    unittest.main()

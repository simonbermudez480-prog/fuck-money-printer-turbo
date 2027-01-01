"""FR-78: alguien que no conoce la historia lee el borrador antes de grabarlo. Frases del video de José Gregorio Hernández, publicado el 31-dic."""
import unittest
from unittest.mock import patch

from src import script_generator as scripts, script_review as review, viewer
from src.research import Dossier

TEXT = """José Gregorio Hernández (Isnotú, 26 de octubre de 1864-Caracas, 29 de junio de 1919) fue un médico venezolano.
Murió atropellado por un automóvil en La Pastora. Se formó con Isidor Strauss. Ingresó en la Cartuja de Farneta en 1908. """ + "Caracas y su gente. " * 90
DOSSIER = Dossier("José Gregorio Hernández", "José Gregorio Hernández", "es", TEXT, [])
DRAFT = ("Murió atropellado por un automóvil atendiendo a una enferma.", "Era José Gregorio Hernández, médico de Caracas.",
         "La caída le rompió el cráneo contra la acera.", "En la universidad dominó siete idiomas y aprendió a coser.",
         "También se formó en bacteriología con Isidor Strauss.", "En 1908 dejó todo e ingresó en la Cartuja de Farneta.",
         "Volvió enfermo a los nueve meses.", "Caracas llevó su féretro en hombros. ¿Pesó más la ciencia o su devoción?")
VIEW = viewer.View(question="¿Por qué murió un médico tan querido?", answered=3, best=1, loops=True, marks=[
    viewer.Mark(scene=4, feels="sobra", why="solo suma méritos"), viewer.Mark(scene=5, feels="sobra", why="otro profesor más"),
    viewer.Mark(scene=7, feels="aburre", why="no se sabe qué está en juego"), viewer.Mark(scene=1, feels="sigue", why="")])


def script(*lines, **more):
    lines = lines or DRAFT
    return scripts.ScriptOutput(
        metadata=scripts.VideoMetadata(title="JG", description="", tags=[]), narration_full=" ".join(lines), topic="José Gregorio Hernández",
        scenes=[scripts.Scene(scene_id=i, narration_text=line, visual_prompt="x") for i, line in enumerate(lines, 1)], **more)


class NoteTests(unittest.TestCase):
    def notes(self, now=None, **change):
        return viewer.notes(VIEW.model_copy(update={"answered": 8, **change}), script(), now or script())

    def test_each_place_where_people_leave_becomes_an_instruction(self):
        text = "\n".join(self.notes())
        for expected in ("Escena 4", "solo suma méritos", "Escena 7", "«¿Por qué murió un médico tan querido?»"):
            self.assertIn(expected, text)
        self.assertNotIn("Escena 1:", text)

    def test_a_question_answered_too_soon_is_pointed_out(self):
        self.assertIn("último tercio", " ".join(self.notes(answered=3)))
        for scene in (7, 99):
            self.assertNotIn("último tercio", " ".join(self.notes(answered=scene)))

    def test_what_is_gone_or_rewritten_is_not_asked_again(self):
        fixed = script(*DRAFT[:3], "Un ministro le pidió que no se fuera.", DRAFT[5], DRAFT[7])
        self.assertEqual(self.notes(now=fixed), [])

    def test_filler_told_with_other_words_is_still_filler(self):
        """El guionista alargó «Quiso estudiar derecho…» en lugar de quitarlo, y el resumen decía que ya no estaba."""
        padded = script(*DRAFT[:3], "Allí aprendió a coser su ropa y llegó a dominar siete idiomas en la universidad.", *DRAFT[5:])
        self.assertIn("dominar siete idiomas", " ".join(self.notes(now=padded)))
        self.assertEqual([c.line for c in viewer.summary(VIEW, script(), padded).left], [padded.scenes[3].narration_text, DRAFT[6]], "se señala la frase tal como se va a oír")

    def test_a_needed_sentence_is_improved_once_and_then_left_alone(self):
        """«aburre» es una frase que hace falta: si el guionista la conserva al corregir, tendrá sus motivos."""
        only = [m for m in VIEW.marks if m.feels == "aburre"]
        self.assertIn("Escena 7", " ".join(self.notes(marks=only)))
        self.assertEqual(self.notes(marks=only, now=script(*DRAFT[:2], *DRAFT[3:])), [])

    def test_a_better_opening_and_a_loose_ending_are_named(self):
        s = script(openings=["Murió atropellado.", "Curaba sin cobrar y lo mató un automóvil."], hooks=["El médico atropellado", "El médico que no cobraba"])
        text = " ".join(viewer.notes(VIEW.model_copy(update={"best": 2, "loops": False, "answered": 8}), s, s))
        for expected in ("«Curaba sin cobrar y lo mató un automóvil.»", "«El médico que no cobraba»", "se repite"):
            self.assertIn(expected, text)
        self.assertNotIn("Abre con", " ".join(self.notes(best=3)), "este borrador no tiene una tercera apertura")

    def test_marks_outside_the_script_are_ignored(self):
        wild = [viewer.Mark(scene=0, feels="sobra", why="x"), viewer.Mark(scene=40, feels="sobra", why="x")]
        self.assertEqual(self.notes(marks=wild), [])


class TrimTests(unittest.TestCase):
    def left(self, least, *lines, loose=()):
        """`loose`: las escenas que no se entienden en cada comprobación, contadas sobre lo que queda."""
        s, answers = script(*lines), iter(loose)
        self.gone = viewer.trim(VIEW, script(), s, least, lambda *_, **__: viewer.Loose(scenes=next(answers, [])))
        self.assertEqual(self.gone, len(lines or DRAFT) - len(s.scenes))
        return [x.narration_text for x in s.scenes]

    def test_a_sentence_left_without_its_subject_brings_back_the_one_before(self):
        """Sin «El papa Francisco autorizó su canonización», el video acababa con «León XIV la presidió en la Plaza de San Pedro»."""
        self.assertEqual(self.left(40, loose=[[4]]), [*DRAFT[:3], *DRAFT[4:]], "vuelve solo la anterior")
        self.assertEqual(self.left(40, loose=[[4], [4]]), list(DRAFT), "y si esa tampoco se entiende sola, la que la explicaba")
        self.assertEqual(self.left(40, loose=[[1, 2, 99]]), [*DRAFT[:3], *DRAFT[5:]], "antes de esas no se quitó nada")

    def test_nothing_is_removed_if_nobody_can_check_it(self):
        s = script()
        def busy(*_, **__):
            raise RuntimeError("503")
        self.assertEqual(viewer.trim(VIEW, script(), s, 40, busy), 0)
        self.assertEqual([x.narration_text for x in s.scenes], list(DRAFT))

    def test_what_nobody_would_miss_is_not_recorded(self):
        self.assertEqual(self.left(40), [*DRAFT[:3], *DRAFT[5:]])

    def test_it_stops_before_the_video_is_too_short(self):
        count = len(" ".join(DRAFT).split())
        self.assertEqual(self.left(count - 9), [*DRAFT[:4], *DRAFT[5:]], "cabe quitar una, y cae la más corta")
        self.assertEqual(self.left(count), list(DRAFT))

    def test_what_the_next_sentence_leans_on_stays(self):
        """Sin «Al graduarse volvió a Isnotú», «Allí descubrió…» no se sabe dónde es."""
        for leaning in ("Allí conoció a un monje.", "Pero nadie lo escuchó.", "Eso le costó el puesto."):
            lines = (*DRAFT[:5], leaning, *DRAFT[6:])
            self.assertEqual(self.left(0, *lines), list(lines), leaning)
        lines = (*DRAFT[:4], "Un profesor le regaló su microscopio.", "Allí conoció a un monje.", *DRAFT[6:])
        self.assertEqual(self.left(0, *lines), [*DRAFT[:3], *lines[4:]], "la anterior sí se puede quitar")

    def test_what_prepares_a_later_scene_goes_last(self):
        """«Trajo equipos al Hospital Vargas» es corta y parece relleno, pero sin ella no se entiende «el hospital que él equipó»."""
        lines = (*DRAFT[:3], "Llevó equipos al Hospital Vargas.", "Su maestro Calisto González lo recomendó al presidente Rojas Paúl.", *DRAFT[5:7], "Murió en el Hospital Vargas. ¿Pesó más la ciencia?")
        s = script(*lines)
        viewer.trim(VIEW, script(*lines), s, len(" ".join(lines).split()) - 10, lambda *_, **__: viewer.Loose(scenes=[]))
        self.assertEqual([x.narration_text for x in s.scenes], [*lines[:4], *lines[5:]])

    def test_the_start_the_end_and_the_useful_ones_stay(self):
        marks = [viewer.Mark(scene=n, feels="sobra", why="x") for n in range(1, len(DRAFT) + 1)]
        s = script()
        viewer.trim(VIEW.model_copy(update={"marks": marks}), script(), s, 0, lambda *_, **__: viewer.Loose(scenes=[]))
        self.assertEqual(len(s.scenes), viewer.MIN_SCENES)
        self.assertEqual((s.scenes[0].narration_text, s.scenes[-1].narration_text), (DRAFT[0], DRAFT[-1]))


class WatchTests(unittest.TestCase):
    def test_it_reads_the_whole_draft_without_seeing_the_article(self):
        asked = []
        got = viewer.watch(script(openings=["Uno.", "Dos."], hooks=["Titular uno", "Titular dos"]), lambda *order, **_: asked.append(order) or VIEW)
        self.assertIs(got, VIEW)
        _, prompt, schema = asked[0]
        self.assertIn("4. En la universidad dominó siete idiomas", prompt)
        self.assertIn("«Dos.» · titular «Titular dos»", prompt)
        self.assertNotIn("Isnotú", prompt)
        self.assertIs(schema, viewer.View)

    def test_without_an_answer_the_script_goes_on(self):
        def fails(error):
            def ask(*_, **__):
                raise error
            return ask
        self.assertIsNone(viewer.watch(script(), fails(RuntimeError("503"))))
        with self.assertRaises(ConnectionError):
            viewer.watch(script(), fails(ConnectionError("sin red")))


class ScriptTests(unittest.TestCase):
    """Dentro de la escritura del guion: una corrección más, no un guion nuevo."""
    CLEAN = (*DRAFT[:3], "Un ministro le rogó que no dejara Caracas.", DRAFT[5], DRAFT[7])

    def setUp(self):
        self.enterContext(patch.object(scripts, "_fix_spelling", return_value={}))
        self.enterContext(patch.object(scripts, "_find_angle", return_value=""))
        self.enterContext(patch.object(scripts, "_correct_facts", return_value=[]))
        self.enterContext(patch.object(scripts, "_ask", return_value=viewer.Loose(scenes=[])))  # lo que queda se entiende
        self.facts = self.enterContext(patch.object(scripts, "_check_facts", return_value=[]))
        self.least = []
        self.enterContext(patch.object(scripts, "script_problems", side_effect=lambda s, words, d, least=None: self.least.append(least) or []))
        self.watch = self.enterContext(patch.object(viewer, "watch", side_effect=[VIEW, None, None, None]))  # la segunda lectura no contesta

    def generate(self, *drafts, on=True, **options):
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY="", ENABLE_TEST_VIEWER=on), \
                patch.object(scripts, "research_topic", return_value=DOSSIER), \
                patch.object(scripts, "_generate_with_gemini_cascade", side_effect=[script(*lines) for lines in drafts]) as gen:
            return scripts.generate_script(DOSSIER.topic, 1, target_words=70, **options), gen

    def test_the_writer_corrects_with_the_viewers_notes(self):
        result, gen = self.generate(DRAFT, self.CLEAN)
        self.assertEqual(tuple(s.narration_text for s in result.scenes), self.CLEAN)
        self.assertIn("Escena 4", " ".join(gen.call_args_list[1].kwargs["revision"][1]))
        self.assertEqual((self.watch.call_count, gen.call_count), (2, 2), "una lectura del borrador y otra, rápida, del definitivo")
        self.assertEqual([c.kwargs.get("again", False) for c in self.watch.call_args_list], [False, True])

    def test_filler_added_while_correcting_is_found_too(self):
        """El guionista quitó lo señalado y metió dos profesores nuevos. Nadie los habría visto."""
        padded = (*self.CLEAN[:4], "Calisto González lo recomendó al presidente Rojas Paúl.", *self.CLEAN[4:])
        second = viewer.View(question="x", answered=6, best=1, loops=True, marks=[viewer.Mark(scene=5, feels="sobra", why="otro nombre"), viewer.Mark(scene=3, feels="aburre", why="sin tensión")])
        self.watch.side_effect = [VIEW, second]
        result, _ = self.generate(DRAFT, padded, keep_doubts=True)
        self.assertEqual([(c.line, c.why) for c in result.viewer.left], [(padded[4], "otro nombre")], "quien lo revisa lo ve señalado")
        self.watch.side_effect = [VIEW, second]
        result, _ = self.generate(DRAFT, padded)
        self.assertEqual((tuple(s.narration_text for s in result.scenes), result.viewer.left), (self.CLEAN, []), "si nadie lo revisa, no se graba")

    def test_what_changed_and_what_stayed_is_remembered(self):
        kept = (*DRAFT[:4], *DRAFT[5:])
        result, _ = self.generate(DRAFT, kept, keep_doubts=True)
        self.assertEqual([c.line for c in result.viewer.cut], [DRAFT[4]])
        self.assertEqual([c.line for c in result.viewer.left], [DRAFT[3], DRAFT[6]])
        self.assertEqual(scripts.ScriptOutput.model_validate_json(result.model_dump_json()).viewer, result.viewer)

    def test_what_the_writer_does_not_remove_is_removed_before_recording(self):
        result, _ = self.generate(DRAFT, DRAFT)
        self.assertEqual([s.narration_text for s in result.scenes], [*DRAFT[:4], *DRAFT[5:]], "56 palabras es lo mínimo")
        self.assertEqual(([c.line for c in result.viewer.cut], [s.scene_id for s in result.scenes]), ([DRAFT[4]], [1, 2, 3, 4, 5, 6, 7]))

    def test_with_someone_reviewing_nothing_is_removed(self):
        result, _ = self.generate(DRAFT, DRAFT, keep_doubts=True)
        self.assertEqual((len(result.scenes), len(result.viewer.left)), (len(DRAFT), 3))

    def test_a_shorter_video_is_better_than_a_padded_one(self):
        self.generate(DRAFT, self.CLEAN)
        self.assertEqual(set(self.least), {56})

    def test_a_false_fact_still_weighs_more(self):
        wrong = [scripts.Doubt(scene=1, said="x", truth="no figura")]
        self.facts.side_effect = [[], wrong, wrong]
        result, _ = self.generate(DRAFT, self.CLEAN, self.CLEAN, keep_doubts=True)
        self.assertEqual(len(result.scenes), len(DRAFT))

    def test_it_does_not_insist_only_because_of_the_viewer(self):
        """Cada corrección gasta cupo del modelo que mejor escribe: lo que siga marcado se le enseña a quien revisa."""
        result, gen = self.generate(DRAFT, DRAFT, DRAFT, keep_doubts=True)
        self.assertEqual((gen.call_count, len(result.viewer.left)), (2, 3))

    def test_without_viewer_everything_works_as_before(self):
        self.watch.side_effect = None
        self.watch.return_value = None
        result, gen = self.generate(DRAFT)
        self.assertEqual((gen.call_count, result.viewer, self.least), (1, None, [None]))
        self.watch.reset_mock()
        self.generate(DRAFT, on=False)
        self.watch.assert_not_called()


class LengthTests(unittest.TestCase):
    def test_the_minimum_can_be_lowered(self):
        short = script(*DRAFT[:5])
        count = len(short.narration_full.split())
        found = [[p for p in review.script_problems(short, round(count / .8), DOSSIER, **k) if p.startswith("Extensión")] for k in ({}, {"least": count - 1})]
        self.assertEqual([bool(f) for f in found], [True, False])


if __name__ == "__main__":
    unittest.main()

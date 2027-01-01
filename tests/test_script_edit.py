"""Fase 50: el usuario decide sobre el guion, antes de grabarlo o con el video ya hecho. Frases del trabajo 20261229_122056."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from src import config, script_generator as scripts
from src.research import Dossier

VARGAS = """José María Vargas (La Guaira, 10 de marzo de 1786-Nueva York, 13 de julio de 1854) fue el primer presidente civil de Venezuela.
El 9 de julio de 1835 lo enviaron al exilio en Saint Thomas. El 20 de agosto de 1835 Vargas volvió a sus funciones. En 1827 reorganizó la Universidad de Caracas.
Inauguró las disecciones de cadáveres. Renunció el 24 de abril de 1836. """ + "La Universidad de Caracas. " * 60
DOSSIER = Dossier("José María Vargas", "José María Vargas", "es", VARGAS, [])
LINES = ("Exiliaron al presidente y semanas después fueron a buscarlo.", "Era José María Vargas, primer presidente civil venezolano.",
         "En 1827 reorganizó la Universidad de Caracas.", "Allí inauguró las disecciones de cadáveres.", "En 1836 renunció a la presidencia.",
         "Dicen que nunca quiso el poder.", "Murió en Nueva York en 1854. ¿Cómo recordar a un sabio sin poder?")
FALSE_ALARM = scripts.Doubt(scene=1, said=LINES[0], truth="ya había renunciado. Cita: El 9 de julio de 1835 lo enviaron al exilio")


def script(*lines):
    made = scripts.ScriptOutput(
        metadata=scripts.VideoMetadata(title="Vargas", description="", tags=[]), topic="José María Vargas",
        scenes=[scripts.Scene(scene_id=i, narration_text=line, visual_prompt="x") for i, line in enumerate(lines or LINES, 1)])
    return scripts._sync_narration_full(made)


def setUpModule():
    """Sin red: ni el revisor final, ni la ortografía, ni la búsqueda de más fotos forman parte de estas pruebas."""
    for name in ("main.final_review.review", "main._more_photos", "main._clips", "main.direction.direct", "src.script_generator._fix_spelling"):
        off = patch(name, return_value=0)
        off.start()
        unittest.addModuleCleanup(off.stop)


class RemarkTests(unittest.TestCase):
    """El verificador rechazó una frase cierta y el guion perdió su mejor arranque sin que nadie lo supiera."""
    def correct(self, rewrites, later, **options):
        s = script()
        with patch.object(scripts, "_rewrite_lines", side_effect=rewrites), patch.object(scripts, "_check_facts", side_effect=later):
            left = scripts._correct_facts(s, DOSSIER, [FALSE_ALARM], **options)
        return s, left

    def test_a_changed_line_remembers_what_it_said_and_why(self):
        s, left = self.correct([{1: "Una rebelión lo exilió en 1835."}], [[]])
        self.assertEqual(left, [])
        self.assertEqual([(r.line, r.before, r.why, r.open) for r in s.remarks], [("Una rebelión lo exilió en 1835.", LINES[0], FALSE_ALARM.truth, False)])

    def test_with_someone_reviewing_nothing_is_deleted(self):
        still = scripts.Doubt(scene=1, said="x", truth="no figura")
        s, left = self.correct([{1: "Volvió enseguida."}, {1: ""}], [[still], [still]], keep=True)
        self.assertEqual((len(s.scenes), s.scenes[0].narration_text), (len(LINES), "Volvió enseguida."))
        self.assertEqual([(r.before, r.why, r.open) for r in s.remarks], [(LINES[0], "no figura", True)])
        self.assertEqual(len(left), 1)

    def test_without_anyone_reviewing_it_is_never_spoken(self):
        still = scripts.Doubt(scene=1, said="x", truth="no figura")
        s, _ = self.correct([{1: "Volvió enseguida."}, {1: "Volvió pronto."}], [[still], [still]])
        self.assertEqual((len(s.scenes), s.remarks), (len(LINES) - 1, []))


class HeadlineTests(unittest.TestCase):
    """«El dictador que volvió del exilio»: el titular de Pérez Jiménez era engañoso y nadie lo revisaba."""
    WRONG = scripts.Doubt(scene=scripts.HEADLINE, said="El dictador que volvió", truth="murió en España")

    def test_a_misleading_headline_is_rewritten(self):
        s = script()
        s.hook_text = "El dictador que volvió"
        with patch.object(scripts, "_rewrite_lines", return_value={0: "El dictador elegido en ausencia."}), patch.object(scripts, "_check_facts", return_value=[]):
            self.assertEqual(scripts._correct_facts(s, DOSSIER, [self.WRONG]), [])
        self.assertEqual((s.hook_text, len(s.scenes)), ("El dictador elegido en ausencia", len(LINES)))

    def test_only_a_clear_no_counts(self):
        """El modelo de reserva contestó «el titular es correcto» en el hueco de los problemas."""
        s = script()
        s.hook_text = "Cinco inventos nacidos en Venezuela"
        for misleads, expected in ((False, []), (True, [scripts.HEADLINE])):
            answer = scripts.FactCheck(checks=[], headline_misleads=misleads, headline="El titular es correcto.")
            with patch.object(scripts.settings, "GEMINI_API_KEY", "clave"), patch.object(scripts, "_cascade", return_value=answer), patch.object(scripts, "_doubts_from", return_value=[]):
                self.assertEqual([d.scene for d in scripts._check_facts(s, DOSSIER)], expected)

    def test_if_it_still_fails_it_asks_for_review_and_no_scene_is_lost(self):
        s = script()
        s.hook_text = "El dictador que volvió"
        with patch.object(scripts, "_rewrite_lines", return_value={}), patch.object(scripts, "_check_facts", return_value=[self.WRONG]):
            left = scripts._correct_facts(s, DOSSIER, [self.WRONG])
        self.assertIn("titular", left[0])
        self.assertEqual((len(s.scenes), s.remarks), (len(LINES), []))


class EditTests(unittest.TestCase):
    def test_edited_lines_replace_the_old_ones(self):
        s = script()
        s.scenes[2].stat_callout = "1827"
        self.assertEqual(scripts.apply_edits(s, {"3": "  Reorganizó la\nUniversidad de Caracas. ", "4": LINES[3]}), ["Reorganizó la Universidad de Caracas."])
        self.assertIsNone(s.scenes[2].stat_callout)
        self.assertIn("Reorganizó la Universidad de Caracas.", s.narration_full)

    def test_an_empty_line_removes_the_scene(self):
        s = script()
        scripts.apply_edits(s, {"4": ""})
        self.assertEqual([x.scene_id for x in s.scenes], list(range(1, len(LINES))))
        self.assertNotIn("disecciones", s.narration_full)

    def test_the_question_can_be_changed_or_removed(self):
        for text, question in (("Murió en Nueva York en 1854.", None), ("Murió en 1854. ¿Fue un sabio o un político?", "¿Fue un sabio o un político?")):
            s = script()
            scripts.apply_edits(s, {str(len(LINES)): text})
            self.assertEqual((s.scenes[-1].narration_text, s.closing_question), (text, question))

    def test_a_script_cannot_be_emptied(self):
        with self.assertRaisesRegex(ValueError, "escenas"):
            scripts.apply_edits(script(), {str(n): "" for n in range(1, 6)})

    def test_only_what_the_user_wrote_is_checked_again(self):
        s = script()
        s.unverified = ["Escena 1: «Exiliaron al presidente y semanas después fueron a buscarlo.» no lo respalda la referencia (x)."]
        edited = scripts.apply_edits(s, {"1": "Lo exiliaron en 1840."})
        doubts = [scripts.Doubt(scene=1, said="1840", truth="ese año no figura"), scripts.Doubt(scene=2, said="x", truth="y")]
        with patch.object(scripts, "dossier_of", return_value=DOSSIER), patch.object(scripts, "_check_facts", return_value=doubts):
            scripts.recheck(s, edited)
        self.assertEqual(len(s.unverified), 1)
        self.assertIn("1840", s.unverified[0])

    def test_one_sentence_does_not_wait_minutes_for_a_busy_service(self):
        """El 30-12, con Google saturado, regrabar una frase esperó cuatro minutos a que alguien la comprobara."""
        s = script()
        edited = scripts.apply_edits(s, {"1": "Lo exiliaron en 1835."})
        with patch.object(scripts, "dossier_of", return_value=DOSSIER), patch.object(scripts.settings, "GEMINI_API_KEY", "x"), patch.object(scripts, "_cascade", side_effect=RuntimeError("saturado")) as ask:
            scripts.recheck(s, edited)
        self.assertTrue(ask.call_args.kwargs["optional"])
        self.assertIn("no se pudo comprobar", s.unverified[0])

    def test_an_unanswered_check_is_told(self):
        s = script()
        edited = scripts.apply_edits(s, {"1": "Lo exiliaron en 1835."})
        with patch.object(scripts, "dossier_of", return_value=DOSSIER), patch.object(scripts, "_check_facts", return_value=None):
            scripts.recheck(s, edited)
        self.assertIn("Escena 1", s.unverified[0])


class HealthTests(unittest.TestCase):
    """El 29-12 dos rechazos de 3 s apartaron a 3.5 Flash-Lite y las cinco comprobaciones las hizo 2.5 Flash-Lite, que se equivoca más."""
    def test_a_moment_of_saturation_does_not_mark_a_model_for_the_whole_script(self):
        config.reset_model_health()
        self.addCleanup(config.reset_model_health)
        with patch.object(config.time, "monotonic", return_value=1000.0) as clock:
            for _ in range(2):
                config.mark_model_unhealthy("a")
            self.assertEqual(config._apply_model_health(["a", "b"]), ["b", "a"])
            clock.return_value += config.TRANSIENT_DEMOTE_S + 1
            self.assertEqual(config._apply_model_health(["a", "b"]), ["a", "b"])


class ReviewStopTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(main, "_more_photos", return_value=0))
        self.enterContext(patch.object(scripts, "_fix_spelling", return_value={}))  # sin red
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, value in (("JOBS_DIR", self.jobs), ("OUTPUT_DIR", self.jobs / "output"), ("is_studio_available", lambda: (True, ""))):
            self.enterContext(patch.object(main, name, value))

    def args(self, *extra):
        return main.build_parser().parse_args(["--aspect-ratio", "9:16", "--duration-minutes", "1.15", "--render-engine", "estudio", "--no-social-pack", *extra])

    def test_it_stops_with_the_script_written(self):
        with patch.object(main, "generate_script", return_value=script()) as write, patch.object(main, "synthesize_voice") as voice:
            self.assertIsNone(main.execute_single_video_job("José María Vargas", self.args("--review-script"), 1, 1))
        voice.assert_not_called()
        self.assertTrue(write.call_args.kwargs["keep_doubts"])
        job, = [d for d in self.jobs.iterdir() if (d / "script.json").is_file()]
        self.assertFalse((job / "quality_report.json").exists())

    def test_it_goes_on_in_the_same_folder_with_the_changes(self):
        job = self.jobs / "vargas_9x16_20261229_122056"
        for name in ("audio", "subtitles", "images", "temp"):  # un intento anterior pudo dejarlas
            (job / name).mkdir(parents=True)
        (job / "request.json").write_text(json.dumps({"topic": "José María Vargas", "minutes": 1.15, "aspect_ratio": "9:16"}), encoding="utf-8")
        main.save_script_to_disk(script(), target_path=job / "script.json")
        (job / "revision.json").write_text(json.dumps({"lines": {"6": "", "1": "Lo exiliaron y volvió en semanas."}}), encoding="utf-8")
        with patch.object(main, "generate_script") as write, patch.object(main, "recheck") as again, \
                patch.object(main, "synthesize_voice", side_effect=RuntimeError("sin cuota de voz")), \
                patch.object(main, "generate_images_for_scenes", return_value=[]), self.assertRaisesRegex(RuntimeError, "cuota de voz"):
            main.continue_job(job, self.args())
        write.assert_not_called()
        self.assertEqual(again.call_args.args[1], ["Lo exiliaron y volvió en semanas."])
        saved = json.loads((job / "script.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["scenes"][0]["narration_text"], len(saved["scenes"])), ("Lo exiliaron y volvió en semanas.", len(LINES) - 1))
        self.assertFalse((job / "revision.json").exists(), "los cambios ya están en el guion: no se aplican dos veces")
        self.assertEqual([d.name for d in self.jobs.iterdir() if d.is_dir() and d.name != "output"], [job.name])


class RewriteTests(unittest.TestCase):
    """Cambiar una frase de un video hecho sin volver a grabar el resto."""
    def setUp(self):
        self.enterContext(patch.object(scripts, "_fix_spelling", return_value={}))  # sin red
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("audio", "subtitles", "images"):
            (self.job / name).mkdir()
        (self.job / "audio/narration.mp3").write_bytes(b"toma original")
        (self.job / "subtitles/subtitles.srt").write_text("antes", encoding="utf-8")
        s = script()
        main.save_script_to_disk(s, target_path=self.job / "script.json")
        for n, scene in enumerate(s.scenes):
            scene.start_time, scene.end_time, scene.duration = n * 4.0, n * 4.0 + 4, 4.0
        main.save_script_to_disk(s, target_path=self.job / "aligned_scenes.json")
        self.report = self.job / "quality_report.json"
        self.report.write_text(json.dumps({"topic": "Vargas", "status": "passed", "video_path": str(self.job / "v.mp4"),
                                           "voice_report": {"voice": {"provider": "gemini", "voice": "Puck"}, "repairs": []}}), encoding="utf-8")
        self.sig = main._prompt_signature(s.scenes[2], "9:16")
        main.save_manifest(self.job / "images", {"aspect_ratio": "9:16", "scenes": {"3": {"prompt_sig": self.sig, "audit": "approved"}}})

    def rewrite(self, n, text, repair=None, tone=None, again=False):
        def align(audio, scenes, target, *_):
            for k, scene in enumerate(scenes):
                scene.start_time, scene.end_time, scene.duration = k * 5.0, k * 5.0 + 5, 5.0
            target.write_text("después", encoding="utf-8")
            return scenes, target, []

        def record(audio, scenes, passages, _):
            self.passages = passages
            audio.write_bytes(b"toma nueva")
        with patch.object(main, "repair_narration", side_effect=repair or record), patch.object(main, "_align_or_repair", side_effect=align), \
                patch.object(main, "recheck", side_effect=lambda s, edited: s.unverified.append("Escena 3: mírala")), \
                patch.object(main, "_stamp_alignment", side_effect=lambda *a, **extra: extra), \
                patch.object(main, "run_quality_gate", side_effect=lambda *a, **k: SimpleNamespace(reasons=list(k["unverified"]), failing_scenes=set(), merges={}, passed=False)):
            return main.rewrite_scene(self.job, n, text, tone, again)

    def state(self):
        return {p.relative_to(self.job).as_posix(): p.read_bytes() for p in self.job.rglob("*") if p.is_file()}

    def test_only_that_passage_is_recorded_again(self):
        self.assertTrue(self.rewrite(3, "En 1827 la universidad de Caracas cambió para siempre."))
        self.assertEqual([(p.first, p.last, p.start, p.end) for p in self.passages], [(2, 2, (8.0, 8.0), (12.0, 12.0))])
        self.assertEqual((self.job / "audio/narration.mp3").read_bytes(), b"toma nueva")
        self.assertEqual((self.job / "subtitles/subtitles.srt").read_text(encoding="utf-8"), "después")
        aligned = json.loads((self.job / "aligned_scenes.json").read_text(encoding="utf-8"))
        self.assertEqual((aligned["scenes"][2]["narration_text"], aligned["scenes"][2]["start_time"]), ("En 1827 la universidad de Caracas cambió para siempre.", 10.0))
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual((report["pending_render"], report["reasons"], report["voice_report"]["repairs"]), (True, ["Escena 3: mírala"], [[3, 3]]))

    def test_the_photo_chosen_for_the_scene_stays(self):
        self.rewrite(3, "En 1827 la universidad de Caracas cambió para siempre.")
        entry = main.load_manifest(self.job / "images")["scenes"]["3"]
        self.assertEqual(entry["audit"], "approved")
        self.assertNotEqual(entry["prompt_sig"], self.sig)

    def test_a_word_said_wrong_is_recorded_again_as_it_was(self):
        """El revisor avisa: «Puede que la voz diga agua y no lago». La frase está bien; lo que falla es la toma."""
        self.rewrite(3, LINES[2], again=True)
        self.assertEqual([p.first for p in self.passages], [2])
        self.assertEqual(json.loads((self.job / "aligned_scenes.json").read_text(encoding="utf-8"))["scenes"][2]["narration_text"], LINES[2])

    def test_the_same_sentence_can_be_said_in_another_tone(self):
        self.passages = []
        self.assertTrue(self.rewrite(3, LINES[2], tone=""))
        self.assertEqual(self.passages, [], "ya se decía sin tono")
        self.rewrite(3, LINES[2], tone="grave")
        self.assertEqual([p.first for p in self.passages], [2])
        saved = json.loads((self.job / "aligned_scenes.json").read_text(encoding="utf-8"))["scenes"]
        self.assertEqual([s["tone"] for s in saved[1:4]], [None, "grave", None])
        self.rewrite(3, "En 1827 la universidad de Caracas cambió para siempre.")
        self.assertEqual(json.loads((self.job / "aligned_scenes.json").read_text(encoding="utf-8"))["scenes"][2]["tone"], "grave", "cambiar la frase no cambia el tono")
        with self.assertRaisesRegex(ValueError, "tono"):
            self.rewrite(3, LINES[2], tone="gritando")

    def test_the_last_scene_goes_to_the_end_of_the_take(self):
        self.rewrite(len(LINES), "Murió en Nueva York en 1854.")
        self.assertIsNone(self.passages[0].end)

    def test_a_failed_recording_leaves_everything_as_it_was(self):
        before = self.state()
        with self.assertRaises(RuntimeError):
            self.rewrite(3, "Otra frase distinta sobre la universidad.", repair=RuntimeError("sin cuota"))
        self.assertEqual(self.state(), before)

    def test_what_cannot_be_recorded_is_explained(self):
        for text in ("", LINES[1]):
            with self.subTest(text), self.assertRaisesRegex(ValueError, "vacía ni repetir"):
                self.rewrite(3, text)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        report["voice_report"] = {}
        self.report.write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "voz"):
            self.rewrite(3, "Otra frase distinta.")


if __name__ == "__main__":
    unittest.main()

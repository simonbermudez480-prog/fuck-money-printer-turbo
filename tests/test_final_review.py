"""Fase 52: el revisor final y la ortografía, con los fallos que llegaron a videos publicados."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from src import final_review as final, script_generator as scripts, spelling

LINES = ["Se apoyaba en la Direccion de Seguridad Nacional.", "Los presos politicos estaban en sus sedes.", "Pasó a la historia.", "Esta es su firma."]


def script(lines=LINES, **extra):
    made = scripts.ScriptOutput(metadata=scripts.VideoMetadata(title="Pérez Jiménez", description="", tags=[]), hook_text="El dictador",
                                scenes=[scripts.Scene(scene_id=n, narration_text=t, visual_prompt="x") for n, t in enumerate(lines, 1)], **extra)
    return scripts._sync_narration_full(made)


def answer(*pairs):
    return lambda *_, **__: spelling.Typos(typos=[spelling.Typo(written=w, right=r) for w, r in pairs])


class SpellingTests(unittest.TestCase):
    def test_only_words_that_are_really_there(self):
        """Mirando el video, el modelo leyó «Elexdictador» y «rios»: ninguna estaba escrita así."""
        found = spelling.typos(LINES, answer(("Direccion", "Dirección"), ("Elexdictador", "El exdictador"), ("rios", "ríos"), ("firma", "firma")))
        self.assertEqual(found, {"Direccion": "Dirección"})

    def test_a_missing_accent_is_fixed_everywhere_and_the_voice_text_stays_canonical(self):
        s = script(remarks=[scripts.Remark(line=LINES[1], before="", why="x")], closing_question="¿Y los politicos?")
        with patch.object(scripts, "_ask", side_effect=answer(("Direccion", "Dirección"), ("politicos", "políticos"))):
            scripts._fix_spelling(s)
        self.assertIn("Dirección de Seguridad", s.scenes[0].narration_text)
        self.assertEqual((s.remarks[0].line, s.closing_question), (s.scenes[1].narration_text, "¿Y los políticos?"))
        self.assertEqual(scripts._sync_narration_full(s.model_copy(deep=True)).narration_full, s.narration_full)

    def test_a_different_word_is_never_changed_alone(self):
        s = script()
        with patch.object(scripts, "_ask", side_effect=answer(("firma", "forma"))):
            scripts._fix_spelling(s)
        self.assertEqual(s.scenes[3].narration_text, LINES[3])

    def test_without_an_answer_the_script_goes_on(self):
        s = script()
        with patch.object(scripts, "_ask", side_effect=RuntimeError("saturado")):
            scripts._fix_spelling(s)
        self.assertEqual(s.scenes[0].narration_text, LINES[0])

    def test_what_the_user_types_is_checked_too(self):
        s = script()
        edited = scripts.apply_edits(s, {"3": "Murio en Alcobendas en 2001."})
        with patch.object(scripts, "_ask", side_effect=answer(("Murio", "Murió"))) as ask:
            edited = scripts.polish_edits(s, edited)
        self.assertEqual((edited, s.scenes[2].narration_text), (["Murió en Alcobendas en 2001."], "Murió en Alcobendas en 2001."))
        self.assertNotIn("Direccion", ask.call_args.args[1], "solo se repasa lo que cambió")


def shot(scene, photo, a, b, kind="photo", soft=0.0):
    return {"scene": scene, "photo": photo, "a": a, "b": b, "kind": kind, "soft": soft}


class SegmentTests(unittest.TestCase):
    def test_one_look_per_photo_and_stretch(self):
        score = {"shots": [shot(0, "1", 0, 2), shot(0, "1", 2, 4), shot(1, "2", 4, 6), shot(1, "2b", 6, 8), shot(1, "2", 8, 9), shot(2, None, 9, 11, "map"), shot(2, "2", 11, 13, soft=0.8)]}
        self.assertEqual([(s["photo"], s["scene"], s["a"], s["b"]) for s in final.segments(score, LINES)], [("1", 1, 0, 4), ("2", 2, 4, 6), ("2b", 2, 6, 8), ("2", 2, 8, 9)])

    def look(self, n, **changes):
        return final.Look(**{**dict(n=n, seen="una lápida", fits=True, watermark=False, blurry=False, why="", search=""), **changes})

    def test_only_problems_are_told_once_per_photo(self):
        parts = [{"photo": p, "scene": s, "a": a, "b": a + 2, "text": ""} for p, s, a in (("4", 4, 12.9), ("5", 5, 17.3), ("4", 4, 21.0), ("6", 6, 25.0))]
        looks = [self.look(1, fits=False, why="Muestra una lápida.", search="Jesús Soto plexiglás"), self.look(2), self.look(3, fits=False), self.look(4, watermark=True), self.look(9, fits=False)]
        found = final.picture_findings(looks, parts)
        self.assertEqual([(f["photo"], f["at"], f["what"], f["search"]) for f in found], [("4", 12.9, "Muestra una lápida.", "Jesús Soto plexiglás"), ("6", 25.0, "Lleva una marca de agua.", "")])

    def test_our_own_label_is_not_a_watermark(self):
        """«Recreación con IA» lo ponemos nosotros: en un video dio cinco falsas alarmas."""
        parts = [{"photo": p, "scene": n, "a": n, "b": n + 1, "text": ""} for n, p in enumerate(("1", "2", "3"), 1)]
        looks = [self.look(1, watermark=True), self.look(2, watermark=True), self.look(3, watermark=True, fits=False, why="Es otra persona.")]
        self.assertEqual([(f["photo"], f["what"]) for f in final.picture_findings(looks, parts, frozenset({"2", "3"}))], [("1", "Lleva una marca de agua."), ("3", "Es otra persona.")])

    def test_two_passes_add_up_and_one_is_enough(self):
        parts = [{"photo": "4", "scene": 4, "a": 0, "b": 2, "text": ""}, {"photo": "5", "scene": 5, "a": 2, "b": 4, "text": ""}]
        answers = [final.Looks(looks=[self.look(1, fits=False)]), final.Looks(looks=[self.look(2, fits=False)])]
        with patch.object(final, "_frame", return_value=b"jpg"):
            with patch.object(final, "_cascade", side_effect=answers):
                self.assertEqual({f["photo"] for f in final.picture_findings(final._look(parts, Path("v"), "x"), parts)}, {"4", "5"})
            with patch.object(final, "_cascade", side_effect=[RuntimeError("503"), answers[1]]):
                self.assertEqual(len(final._look(parts, Path("v"), "x")), 1)
            with patch.object(final, "_cascade", side_effect=RuntimeError("503")), self.assertRaises(RuntimeError):
                final._look(parts, Path("v"), "x")

    def test_a_typo_says_where_it_is(self):
        words = [{"text": "los", "start": 20.1}, {"text": "politicos,", "start": 21.4}]
        [found] = final.spelling_findings({"politicos": "políticos"}, script(), words)
        self.assertEqual((found["kind"], found["scene"], found["at"], found["wrong"], found["right"]), ("spelling", 2, 21.4, "politicos", "políticos"))

    def test_another_letter_may_sound_different_so_the_sentence_is_recorded_again(self):
        """«lizas» → «lizos»: cambiar solo el texto dejaría la voz diciendo otra cosa."""
        [found] = final.spelling_findings({"firma": "forma"}, script(), [])
        self.assertEqual((found["kind"], found["scene"]), ("word", 4))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("estudio", "subtitles", "audio", "images"):
            (self.job / folder).mkdir()
        self.video = self.job / "v.mp4"
        self.video.write_bytes(b"mp4")
        aligned = script()
        for n, scene in enumerate(aligned.scenes):
            scene.start_time, scene.end_time = n * 3.5, n * 3.5 + 3.5
        self.save("aligned_scenes.json", json.loads(aligned.model_dump_json()))
        self.save("script.json", json.loads(script().model_dump_json()))
        self.save("quality_report.json", {"video_path": str(self.video), "topic": "Pérez Jiménez", "master_sha256": "abc", "status": "passed"})
        self.save("estudio/partitura.json", {"shots": [shot(0, "1", 0, 4)]})
        self.save("images/image_manifest.json", {"scenes": {"1": {"source": "archive_catalog", "audit": "approved"}}})
        self.save("subtitles/subtitles.blocks.json", [{"start": 0, "end": 2, "text": "la Direccion de", "highlight_norm": "direccion", "words": [{"text": "la", "start": 0, "end": .2}, {"text": "Direccion", "start": .2, "end": 1}, {"text": "de", "start": 1, "end": 2}]}])
        (self.job / "subtitles/subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:02,000\nla Direccion de\n", encoding="utf-8")
        (self.job / "subtitles/subtitles.ass").write_text("Dialogue: {\\1a&H00&}la {\\b1}Direccion {\\b0}de\n", encoding="utf-8")
        (self.job / "audio/narration.mp3").write_bytes(b"voz")

    def save(self, name, data):
        (self.job / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def load(self, name):
        return json.loads((self.job / name).read_text(encoding="utf-8"))

    def test_it_saves_what_it_finds_for_this_very_file(self):
        bad = final.Look(n=1, seen="una lápida", fits=False, watermark=False, blurry=False, why="Muestra una lápida.", search="Soto")
        with patch.object(final, "_look", return_value=[bad]), patch.object(final, "_ask", side_effect=answer(("Direccion", "Dirección"))):
            final.review(self.job)
        saved = self.load(final.FILE)
        self.assertEqual((saved["master"], [f["kind"] for f in saved["findings"]]), ("abc", ["photo", "spelling"]))

    def test_the_headline_the_user_typed_is_the_one_checked(self):
        self.save("estudio/ajustes.json", {"hook": "El exilio del presidente"})
        with patch.object(final, "_look", return_value=[]), patch.object(final, "_ask", side_effect=answer()) as ask:
            final.review(self.job)
        self.assertIn("El exilio del presidente", ask.call_args.args[1])

    def test_scenes_without_their_times_are_never_mounted(self):
        report = {"topic": "Seguridad Nacional", "voice_report": {}}
        lost = script()
        with self.assertRaisesRegex(ValueError, "tiempos"):
            main._verify_job_voice(self.job, lost, {**report, "voice_report": {"audio_sha256": "x"}}, "9:16")

    def test_a_reviewer_that_does_not_answer_never_stops_the_video(self):
        with patch.object(final, "_look", side_effect=RuntimeError("503")), patch.object(final, "_ask", side_effect=answer()):
            self.assertIn("Míralo entero", final.review(self.job)["error"])

    def test_the_photos_already_seen_are_not_lost_if_the_spelling_fails(self):
        """El 30-12 el revisor miró las 29 fotos de un video y todo se tiró porque la ortografía no respondió."""
        seen = [final.Look(n=1, seen="una lápida", fits=False, watermark=False, blurry=False, why="Es una lápida.", search="")]
        with patch.object(final, "_look", return_value=seen), patch.object(final, "typos", side_effect=RuntimeError("429 RESOURCE_EXHAUSTED")):
            found = final.review(self.job)
        self.assertEqual(([f["what"] for f in found["findings"]], found["unread"], "error" in found), (["Es una lápida."], True, False))

    def test_what_is_fixed_leaves_the_list(self):
        notes = [{"kind": "photo", "photo": "4", "scene": 4}, {"kind": "word", "wrong": "a", "scene": 4}, {"kind": "spelling", "wrong": "b", "scene": 2}]
        for change, left in (({"photo": "4"}, ["word", "spelling"]), ({"line": 4}, ["photo", "spelling"]), ({"spelling": True}, ["photo", "word"])):
            self.save(final.FILE, {"findings": notes})
            final.settle(self.job, **change)
            self.assertEqual([f["kind"] for f in self.load(final.FILE)["findings"]], left, change)

    def test_the_button_corrects_the_text_without_touching_the_voice(self):
        self.save(final.FILE, {"master": "abc", "findings": [{"kind": "spelling", "wrong": "Direccion", "right": "Dirección", "scene": 1, "at": .2, "what": ""}]})
        self.save("estudio/ajustes.json", {"hook": "La Direccion"})
        with patch.object(main, "_refresh_job_gate_and_report"):
            self.assertTrue(main.fix_spelling_job(self.job))
        for name in ("aligned_scenes.json", "script.json", "subtitles/subtitles.blocks.json", "subtitles/subtitles.srt", "subtitles/subtitles.ass", "estudio/ajustes.json"):
            text = (self.job / name).read_text(encoding="utf-8")
            self.assertIn("Dirección", text, name)
            self.assertNotIn("Direccion", text, name)
        self.assertEqual(self.load("subtitles/subtitles.blocks.json")[0]["words"][1]["start"], .2)
        self.assertEqual((self.job / "audio/narration.mp3").read_bytes(), b"voz")
        self.assertEqual([s["start_time"] for s in self.load("aligned_scenes.json")["scenes"]], [0, 3.5, 7, 10.5], "sin sus tiempos, las fotos se desfasan de la voz")
        report = self.load("quality_report.json")
        self.assertTrue(report["pending_render"], "hay que volver a montarlo")
        self.assertEqual(self.load(final.FILE)["findings"], [], "lo arreglado ya no se señala")
        main._verify_job_voice(self.job, scripts.ScriptOutput(**self.load("aligned_scenes.json")), {**report, "topic": "Seguridad Nacional"}, "9:16")


if __name__ == "__main__":
    unittest.main()

"""FR-79 y FR-81: cómo se dice cada frase y qué se oye de fondo. Frases del video de José Gregorio Hernández."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from pydub import AudioSegment
from pydub.generators import Sine

import main
from src import audio_processor as audio, direction, final_review, voice_repair, voice_synthesizer as voice
from src.script_generator import Scene, ScriptOutput, VideoMetadata

LINES = ("Murió atropellado por un automóvil atendiendo a una enferma.", "Era José Gregorio Hernández, médico de Caracas en 1919.",
         "En 1878 cruzó el lago en barco y tomó un tren para llegar a Caracas.", "La ciudad entera salió a despedirlo.",
         "Sonaron las campanas de La Candelaria.", "¿Pesó más la ciencia o su devoción?")


def scenes(*tones, lines=LINES):
    return [Scene(scene_id=n, narration_text=line, visual_prompt="x", tone=tones[n - 1] if n <= len(tones) else None) for n, line in enumerate(lines, 1)]


def script(*tones, lines=LINES):
    return ScriptOutput(metadata=VideoMetadata(title="JG", description="", tags=[]), topic="José Gregorio Hernández", scenes=scenes(*tones, lines=lines),
                        narration_full=" ".join(lines), closing_question=lines[-1])


def heard(text, word=0.3, pause=0.4):
    """Lo que oye Whisper, con sus marcas."""
    t, words = 0.0, []
    for w in text.split():
        words.append({"word": w, "start": round(t, 2), "end": round(t + word, 2)})
        t += word + (pause if w[-1] in ".?" else 0)
    return [{"text": text, "words": words}]


class DirectTests(unittest.TestCase):
    def direct(self, *cues, **change):
        s, asked = script(), []
        cues = [direction.Cue(scene=n, tone=tone, sound=sound) for n, tone, sound in cues]
        done = direction.direct(s, lambda *order, **how: asked.append((order, how)) or direction.Cues(cues=cues))
        self.assertTrue(done)
        return s, asked[0]

    def test_each_scene_gets_its_tone_and_its_sound(self):
        s, (order, how) = self.direct((1, "grave", None), (3, "energia", "tren"), (5, None, "campanas"))
        self.assertEqual([(x.tone, x.sound) for x in s.scenes], [("grave", None), (None, None), ("energia", "tren"), (None, None), (None, "campanas"), (None, None)])
        self.assertIn("3. En 1878 cruzó el lago", order[1])
        self.assertTrue(how["quick"], "es una elección entre dos listas: no gasta el cupo de los que escriben")

    def test_only_what_exists_is_accepted(self):
        s, _ = self.direct((1, "gritando", "ovni"), (99, "grave", "campanas"), (4, " Grave ", "NINGUNO"))
        self.assertEqual([(x.tone, x.sound) for x in s.scenes[:1] + s.scenes[3:4]], [(None, None), ("grave", None)])

    def test_a_sound_from_the_future_is_left_out(self):
        """En 1595 no suena ningún tren, y el coche del catálogo es de 1938: no sirve para el atropello de 1919."""
        old = ("En 1595 unos piratas entraron en Caracas.", "Subieron por la montaña en silencio.", "En 1919 lo atropelló un automóvil.", "En 1950 volvió en coche.")
        s = script(lines=old)
        cues = direction.Cues(cues=[direction.Cue(scene=1, sound="campanas"), direction.Cue(scene=2, sound="tren"), direction.Cue(scene=3, sound="automovil"), direction.Cue(scene=4, sound="automovil")])
        direction.direct(s, lambda *_, **__: cues)
        self.assertEqual([x.sound for x in s.scenes], ["campanas", None, None, "automovil"])
        # El video suele abrir con el final de la historia y decir el año en la segunda frase.
        s = script(lines=("Lo mató un automóvil.", "Fue en 1919, en una esquina de La Pastora.", "Nadie lo olvidó."))
        direction.direct(s, lambda *_, **__: direction.Cues(cues=[direction.Cue(scene=1, sound="automovil")]))
        self.assertIsNone(s.scenes[0].sound)

    def test_a_cheerful_sound_never_accompanies_a_death(self):
        """«Su madre murió cuando tenía 8 años» salió con el canto de un gallo."""
        s, _ = self.direct((1, "grave", "gallo"), (2, None, "gallo"), (4, "grave", "aplausos"), (5, "grave", "campanas"))
        self.assertEqual([x.sound for x in s.scenes], [None, "gallo", None, None, "campanas", None])

    def test_a_sound_is_heard_in_one_stretch_only(self):
        """En el de Felipe Pirela sonaban aplausos en tres momentos distintos: a la segunda ya parece un efecto."""
        s, _ = self.direct((1, None, "campanas"), (3, None, "caballos"), (4, None, "caballos"), (5, None, "campanas"), (6, None, "caballos"))
        self.assertEqual([x.sound for x in s.scenes], ["campanas", None, "caballos", "caballos", None, None])

    def test_without_an_answer_it_is_told_as_always(self):
        s = script()
        self.assertFalse(direction.direct(s, lambda *_, **__: (_ for _ in ()).throw(RuntimeError("503"))))
        self.assertEqual({(x.tone, x.sound) for x in s.scenes}, {(None, None)})
        with self.assertRaises(ConnectionError):
            direction.direct(s, lambda *_, **__: (_ for _ in ()).throw(ConnectionError("sin red")))

    def test_every_sound_in_the_list_can_be_heard(self):
        for key, sound in direction.SOUNDS.items():
            with self.subTest(sound=key):
                self.assertTrue((direction.FOLDER / f"{key}.mp3").is_file())
                self.assertTrue(sound["name"] and sound["author"] and sound["page"].startswith("https://"))
                self.assertRegex(sound["license"], r"^(CC0|CC BY 4\.0|Dominio público)$", "solo licencias que permiten usarlo en un canal con anuncios")
                self.assertTrue(sound["credit"] or not sound["license"].startswith("CC BY"))


class CreditTests(unittest.TestCase):
    """La licencia CC BY obliga a nombrar al autor donde se publica el video."""
    SOUNDS = {"tren": {"author": "Work With Sounds / La Fonderie", "license": "CC BY 4.0", "credit": True},
              "rio": {"author": "ezwa", "license": "Dominio público", "credit": False},
              "campanas": {"author": "National Park Service", "license": "Dominio público", "credit": True}}

    def credits(self, look=None):
        s = scenes()
        s[0].sound, s[2].sound, s[3].sound = "campanas", "tren", "tren"
        with tempfile.TemporaryDirectory() as tmp, patch.object(direction, "SOUNDS", self.SOUNDS):
            if look:
                (Path(tmp) / "estudio").mkdir()
                (Path(tmp) / "estudio/ajustes.json").write_text(json.dumps(look), encoding="utf-8")
            return direction.credits(Path(tmp), s)

    def test_only_who_asks_for_it_and_once(self):
        self.assertEqual(self.credits(), "Sonidos: National Park Service, Work With Sounds / La Fonderie (CC BY 4.0).")

    def test_what_the_user_chose_is_what_is_credited(self):
        self.assertEqual(self.credits({"sounds": {"3": "rio", "4": "", "1": ""}}), "")
        self.assertEqual(self.credits({"quiet": True}), "")

    def test_the_credit_travels_with_the_post(self):
        s = script()
        s.scenes[2].sound = "tren"
        said = []
        bundle = SimpleNamespace(**{n: SimpleNamespace(caption="", description="", title="t", pinned_comment="") for n in ("youtube_shorts", "instagram_reels", "tiktok")})
        with patch.object(direction, "SOUNDS", self.SOUNDS), patch.object(main, "generate_social_copy", return_value=bundle), patch.object(main, "media_credits", return_value=("Imágenes: X.", False)),                 patch.object(main, "publish_video_multiplatform", side_effect=lambda **k: said.append(k["bundle"]) or {}):
            main.publish_social("JG", "x", Path("v.mp4"), ["instagram"], False, None, None, 1, images_dir=Path("nada/images"), script=s)
        self.assertTrue(said[0].instagram_reels.caption.endswith("Imágenes: X. Sonidos: Work With Sounds / La Fonderie (CC BY 4.0)."))


class TurnTests(unittest.TestCase):
    def test_the_same_emotion_is_said_in_one_breath(self):
        turns = direction.turns(scenes("grave", "grave", "energia"))
        self.assertEqual([(text, bool(style)) for text, style in turns], [(" ".join(LINES[:2]), True), (LINES[2], True), (" ".join(LINES[3:]), False)])
        self.assertNotEqual(turns[0][1], turns[1][1])

    def test_nothing_is_whispered(self):
        """Con «almost whispering», la frase de la botica se grabó en un susurro: en un móvil no se entiende."""
        for tone, (_, style) in direction.TONES.items():
            self.assertNotRegex(style, "whisper|hush|breath", tone)

    def test_without_tones_the_text_goes_as_always(self):
        self.assertIsNone(direction.turns(scenes()))

    def test_the_model_reads_the_words_and_never_the_directions(self):
        """Con las notas dentro del texto, este modelo las leía en voz alta: «Director's notes, style, engaging…»."""
        turns = direction.turns(scenes("grave", None, "energia"))
        contents = voice._contents("texto entero", turns, "gemini-3.8-flash-tts")
        self.assertEqual("".join(p.text for p in contents[0].parts).replace(" ", ""), "".join(LINES).replace(" ", ""))
        self.assertEqual([bool(p.speech_metadata) for p in contents[0].parts], [True, False, True, False])
        self.assertEqual(voice._contents("texto entero", turns, "gemini-2.5-flash-preview-tts"), "texto entero", "los antiguos no entienden los tonos")
        self.assertEqual(voice._contents("texto entero", None, "gemini-3.8-flash-tts"), "texto entero")
        self.assertNotEqual(voice._contents("texto entero", turns, "gemini-3.10-flash-tts"), "texto entero", "3.10 es posterior a 3.8")

    def test_foreign_names_are_adapted_in_every_turn(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(voice.settings, "GEMINI_API_KEY", "x"), \
                patch.object(voice, "_synthesize_gemini_tts_cascade", side_effect=lambda text, dest, *_, **k: (dest.write_bytes(b"x"), sent.update(k))) as cascade:
            sent = {}
            voice.synthesize_voice("Hollywood lo llamó.", Path(tmp) / "a.mp3", provider="gemini", turns=[("Hollywood lo llamó.", "grave")])
        self.assertEqual(sent["turns"], [("Jóliud lo llamó.", "grave")])
        self.assertEqual(cascade.call_args.args[0], "Jóliud lo llamó.")


class MasterTests(unittest.TestCase):
    def test_a_quiet_sentence_stays_quieter_and_still_can_be_heard(self):
        tone = lambda gain: Sine(320, sample_rate=48000).to_audio_segment(3000).apply_gain(gain)
        with tempfile.TemporaryDirectory() as tmp:
            raw, out = Path(tmp) / "raw.wav", Path(tmp) / "out.mp3"
            (tone(-14) + AudioSegment.silent(400, 48000) + tone(-22) + AudioSegment.silent(400, 48000) + tone(-14)).export(raw, format="wav").close()
            with patch.object(voice.settings, "ENABLE_AUDIO_MASTERING", True):
                voice._master_audio(raw, out, gentle=True)
            done = AudioSegment.from_file(out)
        loud, quiet = done[500:2500].dBFS, done[3900:5900].dBFS
        self.assertGreater(loud - quiet, 4.0, "antes salían casi iguales")
        self.assertLess(loud - quiet, 7.5)
        self.assertLess(done.max_dBFS, -1.0)
        self.assertGreater(loud, -22)


    def test_an_acted_take_does_not_make_the_video_longer(self):
        """Con tonos la voz hace más pausas: el mismo guion pasó de 89 a 103 segundos."""
        self.assertEqual([round(voice._tempo(256, seconds, 160), 2) for seconds in (103.3, 89.3, 96.0, 140.0)], [1.08, 1.0, 1.0, voice.MAX_TEMPO])
        self.assertEqual(voice._tempo(9, 5.0, 160), 1.0, "en una sola frase mandan los silencios, no el ritmo")
        with tempfile.TemporaryDirectory() as tmp:
            raw, out = Path(tmp) / "raw.wav", Path(tmp) / "out.mp3"
            Sine(320, sample_rate=48000).to_audio_segment(4400).apply_gain(-18).export(raw, format="wav").close()
            voice._master_audio(raw, out, gentle=True, tempo=1.1)
            self.assertAlmostEqual(len(AudioSegment.from_file(out)) / 1000, 4.0, delta=0.12)

    def test_a_patch_goes_at_the_speed_of_its_take(self):
        with patch.object(main, "synthesize_voice") as tts:
            main._same_voice({"provider": "gemini", "voice": "Puck", "tempo": 1.08})(scenes("grave")[:1], Path("x.mp3"))
            main._same_voice({"provider": "gemini", "voice": "Puck"})(scenes()[:1], Path("x.mp3"))
        self.assertEqual([c.kwargs["tempo"] for c in tts.call_args_list], [1.08, 1.0])


class SuspectTests(unittest.TestCase):
    def check(self, text):
        return audio.validate_narration(scenes(), heard(text))["suspects"]

    def test_a_different_word_is_pointed_out_with_its_second(self):
        said = " ".join(LINES)
        self.assertEqual(self.check(said), [])
        found = self.check(said.replace("tren", "burro"))
        self.assertEqual([(f["scene"], f["said"], f["heard"]) for f in found], [(3, "tren", "burro")])
        self.assertAlmostEqual(found[0]["at"], heard(said)[0]["words"][said.split().index("tren")]["start"], delta=0.05)

    def test_what_sounds_almost_the_same_is_not_a_mistake(self):
        """«el lago» y «el agua» se oyen casi igual: Whisper y Gemini lo confundieron en tres tomas correctas."""
        for said, ear in (("Hernández", "Ornandes"), ("lago", "agua")):
            self.assertEqual(self.check(" ".join(LINES).replace(said, ear)), [], ear)

    def test_a_missing_negation_changes_the_story(self):
        lines = ("Nunca cobró a sus pacientes pobres de Caracas.", "El médico no quiso marcharse de la ciudad.")
        found = audio.validate_narration(scenes(lines=lines), heard(" ".join(lines).replace("no quiso", "quiso")))["suspects"]
        self.assertEqual([(f["scene"], f["said"], f["heard"]) for f in found], [(2, "no", "")])

    def test_the_last_check_asks_to_listen(self):
        notes = final_review.voice_findings({"voice_report": {"suspects": [{"scene": 3, "said": "lago", "heard": "agua", "at": 31.24}, {"scene": 5, "said": "no", "heard": "", "at": 40.0}]}})
        self.assertEqual([(n["kind"], n["scene"], n["at"]) for n in notes], [("voice", 3, 31.24), ("voice", 5, 40.0)])
        self.assertIn("«agua»", notes[0]["what"])
        self.assertIn("«no»", notes[1]["what"])
        self.assertEqual(final_review.voice_findings({}), [])


class PatchTests(unittest.TestCase):
    """Al regrabar una frase se dice con su tono, y no con el de todo el video."""
    def test_a_passage_is_recorded_scene_by_scene_with_its_tone(self):
        got = []
        passage = audio.Passage(1, 2, (1.0, 1.4), None)
        tone = Sine(400, sample_rate=48000).to_audio_segment(1500)
        with tempfile.TemporaryDirectory() as tmp, patch.object(voice_repair, "transcribe_audio_with_whisper", return_value=heard(" ".join(LINES[1:3]))):
            take = Path(tmp) / "narration.mp3"
            tone.export(take, format="mp3").close()
            voice_repair.repair_narration(take, scenes("grave", "grave", "energia"), [passage], lambda part, path: got.append(part) or tone.export(path, format="mp3").close())
        self.assertEqual([[s.tone for s in part] for part in got], [["grave", "energia"]])

    def test_the_voice_of_a_job_is_asked_with_its_turns(self):
        with patch.object(main, "synthesize_voice") as tts:
            main._same_voice({"provider": "gemini", "voice": "Puck"})(scenes("grave")[:2], Path("x.mp3"))
            main._same_voice({"provider": "gemini", "voice": "Puck"})(scenes()[:2], Path("x.mp3"))
        self.assertEqual([bool(c.kwargs["turns"]) for c in tts.call_args_list], [True, False])
        self.assertEqual(tts.call_args.kwargs["text"], " ".join(LINES[:2]))
        self.assertFalse(tts.call_args.kwargs["fallback"])


class RecordingTests(unittest.TestCase):
    def test_what_was_chosen_survives_in_the_script(self):
        s = script("grave")
        s.scenes[4].sound = "campanas"
        again = ScriptOutput.model_validate_json(s.model_dump_json())
        self.assertEqual((again.scenes[0].tone, again.scenes[4].sound), ("grave", "campanas"))

    def test_the_writer_is_told_to_leave_it_empty(self):
        for name in ("tone", "sound"):
            self.assertIn("null", Scene.model_fields[name].description)


if __name__ == "__main__":
    unittest.main()

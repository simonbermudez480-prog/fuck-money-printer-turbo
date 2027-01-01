"""Regresiones del trabajo 20261222_005919: la voz omitió 14 palabras. Sin proveedores ni Whisper."""
import json
import tempfile
import unittest
from itertools import groupby
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from pydub import AudioSegment
from pydub.generators import Sine

import main
from src import audio_processor as audio, quality_gate as qa, voice_repair, voice_synthesizer as voice
from src.script_generator import Scene, ScriptOutput, VideoMetadata

LINES = [
    "Una sociedad entera exigía el matrimonio como única opción de vida para una mujer joven.",
    "En mil novecientos veinticuatro, una pluma anónima rompió ese silencio con una novela inolvidable.",
    "Ana Teresa Parra Sanojo nació en París, pero su alma creció entre haciendas venezolanas.",
    "Aunque vivió gran parte de su vida en el extranjero, su memoria conservaba el calor familiar.",
]
SKIPPED = LINES[0].replace("mujer joven.", "novela inolvidable.")


def scenes(*lines):
    return [Scene(scene_id=i, narration_text=line, visual_prompt="test") for i, line in enumerate(lines, 1)]


def transcript(*sentences, pause=0.5, word=0.3):
    """Cada frase con sus marcas y una pausa detrás, como las devuelve Whisper."""
    t, segments = 0.0, []
    for sentence in sentences:
        words = []
        for w in sentence.split():
            words.append(dict(word=w, start=round(t, 3), end=round(t + word, 3)))
            t += word
        segments.append({"text": sentence, "words": words})
        t += pause
    return segments


def setUpModule():
    """Sin red: ni el revisor final ni la búsqueda de más fotos forman parte de estas pruebas."""
    for name in ("main.final_review.review", "main._more_photos", "main._clips", "main.direction.direct"):
        off = patch(name, return_value=0)
        off.start()
        unittest.addModuleCleanup(off.stop)


class LocateDamageTests(unittest.TestCase):
    def failure(self, script, segments):
        with self.assertRaises(audio.NarrationError) as caught:
            audio.validate_narration(script, segments)
        return caught.exception

    def test_error_says_which_words_and_scenes_are_missing(self):
        error = self.failure(scenes(*LINES), transcript(SKIPPED, *LINES[2:]))
        self.assertEqual([(p.first, p.last) for p in error.passages], [(0, 1)])
        self.assertIn("escenas 1-2", str(error))
        self.assertIn("mujer joven. En mil novecientos veinticuatro", str(error))
        passage = error.passages[0]
        self.assertEqual(passage.start, (0.0, 0.0))
        # El corte cae en la pausa anterior a «Ana Teresa…», sin tocar esa frase.
        self.assertEqual(passage.end, (4.5, 5.0))

    def test_damage_inside_the_script_is_cut_between_healthy_neighbours(self):
        broken = " ".join(LINES[1].split()[:4])
        error = self.failure(scenes(*LINES), transcript(LINES[0], broken, *LINES[2:]))
        passage = error.passages[0]
        self.assertEqual((passage.first, passage.last), (1, 1))
        self.assertEqual(passage.start, (4.5, 5.0))
        self.assertEqual(passage.end, (6.2, 6.7))

    def test_leaked_direction_is_assigned_to_the_sentence_it_precedes(self):
        leak = "Notas del director estilo documental neutral dicción clara"
        for before, after, expected in [([], LINES, 0), (LINES[:2], LINES[2:], 2)]:
            with self.subTest(expected=expected):
                error = self.failure(scenes(*LINES), transcript(*before, leak, *after))
                self.assertEqual([(p.first, p.last) for p in error.passages], [(expected, expected)])
                self.assertIn("director", str(error))

    def test_omission_at_the_end_reaches_the_end_of_the_take(self):
        error = self.failure(scenes(*LINES), transcript(*LINES[:3]))
        passage = error.passages[0]
        self.assertEqual((passage.first, passage.last, passage.end), (3, 3, None))

    def test_two_separate_omissions_are_two_passages(self):
        script = scenes(*LINES, *[line.replace("su", "la") for line in LINES[2:]], *LINES[:1])
        error = self.failure(script, transcript(
            "Una sociedad", *LINES[1:4], "Ana Teresa Parra", script[5].narration_text, LINES[0]))
        self.assertEqual([(p.first, p.last) for p in error.passages], [(0, 0), (4, 4)])

    def test_year_transcribed_in_digits_is_not_a_missing_fragment(self):
        script = scenes(LINES[0], "Murió en Madrid en mil novecientos treinta y seis.")
        audio.validate_narration(script, transcript(LINES[0], "Murió en Madrid en 1936."))

    def test_a_different_text_is_not_a_local_repair(self):
        error = self.failure(scenes(*LINES), transcript("Hoy hablaremos del clima en las montañas del norte de Europa."))
        self.assertEqual(error.passages, ())


class RepairTakeTests(unittest.TestCase):
    """Cada escena es un tono distinto: se comprueba qué suena en cada momento del MP3 resultante."""
    TONES = {0: 300, 1: 500, 2: 800, 3: 1200}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.take = self.root / "narration.mp3"

    def tone(self, *indexes, ms=1500, gain=-14):
        clip = AudioSegment.silent(0, 48000)
        for n, i in enumerate(indexes):
            if n:
                clip += AudioSegment.silent(500, 48000)
            clip += Sine(self.TONES[i], sample_rate=48000).to_audio_segment(ms).apply_gain(gain).fade_in(10).fade_out(10)
        return clip

    def heard(self, path):
        """Secuencia de tonos audibles, por cruces por cero en ventanas de 100 ms."""
        clip, tones = AudioSegment.from_file(path).set_channels(1), []
        for at in range(0, len(clip) - 100, 100):
            samples = clip[at:at + 100].get_array_of_samples()
            hertz = sum((a < 0) != (b < 0) for a, b in zip(samples, samples[1:])) * 5
            tones.append(next((i for i, f in self.TONES.items() if abs(f - hertz) < 40), None))
        # Una ventana suelta puede caer a medias entre el tono y la pausa.
        return [tone for tone, run in groupby(tones) if tone is not None and len(list(run)) > 4]

    def test_only_the_damaged_passage_is_recorded_and_inserted_in_place(self):
        self.tone(0, 3).export(self.take, format="mp3", bitrate="192k").close()
        calls = []

        def record(part, path):
            calls.append(" ".join(s.narration_text for s in part))
            self.tone(1, 2, gain=-26).export(path, format="mp3", bitrate="192k").close()

        passage = audio.Passage(1, 2, (1.5, 2.0), (1.5, 2.0))
        with patch.object(voice_repair, "transcribe_audio_with_whisper", return_value=transcript(*LINES[1:3])):
            voice_repair.repair_narration(self.take, scenes(*LINES), [passage], record)
        self.assertEqual(calls, [" ".join(LINES[1:3])])
        self.assertEqual(self.heard(self.take), [0, 1, 2, 3])
        fixed = AudioSegment.from_file(self.take)
        self.assertAlmostEqual(len(fixed) / 1000, 7.4, delta=0.5)
        # El inserto no se oye más bajo que la toma original.
        self.assertAlmostEqual(fixed[2200:3200].dBFS, fixed[200:1200].dBFS, delta=1.5)
        self.assertEqual([p.name for p in self.root.iterdir()], ["narration.mp3"])

    def test_first_passage_replaces_the_beginning_of_the_take(self):
        self.tone(0, 2, 3).export(self.take, format="mp3").close()
        with patch.object(voice_repair, "transcribe_audio_with_whisper", return_value=transcript(*LINES[:2])):
            voice_repair.repair_narration(self.take, scenes(*LINES), [audio.Passage(0, 1, (0.0, 0.0), (1.5, 2.0))],
                                          lambda part, path: self.tone(1, 0).export(path, format="mp3").close())
        self.assertEqual(self.heard(self.take), [1, 0, 2, 3])

    def test_a_passage_that_skips_again_is_recorded_sentence_by_sentence(self):
        self.tone(3).export(self.take, format="mp3").close()
        calls = []

        def record(part, path):
            text = " ".join(s.narration_text for s in part)
            calls.append(text)
            self.tone(LINES.index(text) if text in LINES else 3).export(path, format="mp3").close()

        heard = [transcript(SKIPPED), transcript(LINES[0]), transcript(LINES[1])]
        with patch.object(voice_repair, "transcribe_audio_with_whisper", side_effect=heard):
            voice_repair.repair_narration(self.take, scenes(*LINES), [audio.Passage(0, 1, (0.0, 0.0), (0.0, 0.0))], record)
        self.assertEqual(calls, [" ".join(LINES[:2]), *LINES[:2]])
        self.assertEqual(self.heard(self.take), [0, 1, 3])

    def test_failed_repair_keeps_the_original_take(self):
        self.tone(0, 3).export(self.take, format="mp3").close()
        before = self.take.read_bytes()
        with patch.object(voice_repair, "transcribe_audio_with_whisper", return_value=transcript("Otra cosa distinta.")):
            with self.assertRaises(audio.NarrationError):
                voice_repair.repair_narration(self.take, scenes(*LINES), [audio.Passage(1, 1, (1.5, 2.0), (1.5, 2.0))],
                                              lambda part, path: self.tone(1).export(path, format="mp3").close())
        self.assertEqual(self.take.read_bytes(), before)
        self.assertEqual([p.name for p in self.root.iterdir()], ["narration.mp3"])


class SameVoiceTests(unittest.TestCase):
    def test_a_patch_never_falls_back_to_another_voice(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(voice.settings, "GEMINI_API_KEY", "test"), \
                patch.object(voice, "_synthesize_gemini_tts_cascade", return_value=False), \
                patch.object(voice, "_synthesize_elevenlabs") as eleven, patch.object(voice, "_synthesize_edge_tts") as edge:
            with self.assertRaises(RuntimeError):
                voice.synthesize_voice("Hola.", Path(tmp) / "a.mp3", provider="gemini", voice="Puck", fallback=False)
            eleven.assert_not_called()
            edge.assert_not_called()

    def test_the_voice_actually_used_is_reported(self):
        def edge(text, dest, name, rate):
            dest.write_bytes(b"audio")
            return True
        with tempfile.TemporaryDirectory() as tmp, \
                patch.multiple(voice.settings, GEMINI_API_KEY="test", ELEVENLABS_API_KEY="", EDGE_TTS_VOICE="es-MX-DaliaNeural"), \
                patch.object(voice, "_synthesize_gemini_tts_cascade", return_value=False), \
                patch.object(voice, "_synthesize_edge_tts", side_effect=edge):
            used = {}
            voice.synthesize_voice("Hola.", Path(tmp) / "a.mp3", provider="gemini", voice="Puck", info=used)
        self.assertEqual((used["provider"], used["voice"]), ("edge-tts", "es-MX-DaliaNeural"))


class PipelineRepairTests(unittest.TestCase):
    def test_a_local_omission_costs_one_passage_not_the_whole_job(self):
        """El intento real pidió dos tomas completas y abortó con todas las imágenes ya hechas."""
        script = ScriptOutput(metadata=VideoMetadata(title="Teresa de la Parra", description="", tags=[]),
                              scenes=scenes(*LINES), narration_full=" ".join(LINES))
        damaged = audio.NarrationError("Falta un fragmento.", passages=[audio.Passage(0, 1, (0.0, 0.0), (4.5, 5.0))])
        checks = iter([damaged, None])

        def align(**kw):
            problem = next(checks)
            if problem:
                raise problem
            kw["srt_output_path"].write_text("test")
            kw["srt_output_path"].with_suffix(".voice.json").write_text("{}")
            return kw["scenes"], kw["srt_output_path"]

        def synth(**kw):
            kw["output_path"].write_bytes(b"voz")
            kw.get("info", {}).update(provider="gemini", voice="Puck", model="tts")
            return kw["output_path"]

        def generate(**kw):
            paths = []
            for i in range(1, len(LINES) + 1):
                paths.append(kw["output_dir"] / f"scene_{i:03d}.png")
                Image.effect_noise((150, 250), 50 + i).save(paths[-1])
            qa.save_manifest(kw["output_dir"], {"scenes": {str(i): {"audit": "approved"} for i in range(1, len(LINES) + 1)}})
            return paths

        with tempfile.TemporaryDirectory() as tmp:
            root, cache = Path(tmp), Path(tmp) / "cache"
            cache.mkdir()
            args = main.build_parser().parse_args(["--topic", "Teresa de la Parra", "--skip-video", "--output-dir", tmp])
            with patch.multiple(main, JOBS_DIR=root / "jobs", OUTPUT_DIR=root), \
                    patch.multiple(main.settings, IMAGES_DIR=cache, SCRIPT_JSON_PATH=cache / "script.json",
                                   ALIGNED_SCENES_PATH=cache / "aligned.json", NARRATION_AUDIO_PATH=cache / "voice.mp3",
                                   SUBTITLES_SRT_PATH=cache / "subtitles.srt"), \
                    patch.object(main, "generate_script", return_value=script), \
                    patch.object(main, "synthesize_voice", side_effect=synth) as tts, \
                    patch.object(main, "process_audio_and_align", side_effect=align), \
                    patch.object(main, "generate_images_for_scenes", side_effect=generate), \
                    patch.object(main, "repair_narration",
                                 side_effect=lambda path, sc, passages, record: record(sc[:1], root / "p.mp3")) as repair:
                main.execute_pipeline(args)
            self.assertEqual(repair.call_count, 1)
            self.assertEqual(tts.call_count, 2)
            passage = tts.call_args.kwargs
            self.assertEqual((passage["text"], passage["provider"], passage["voice"], passage["fallback"]),
                             (LINES[0], "gemini", "Puck", False))
            report = json.loads(next((root / "jobs").glob("*/quality_report.json")).read_text("utf-8"))
        self.assertEqual(report["voice_report"]["voice"]["voice"], "Puck")
        self.assertEqual(report["voice_report"]["repairs"], [[1, 2]])


if __name__ == "__main__":
    unittest.main()

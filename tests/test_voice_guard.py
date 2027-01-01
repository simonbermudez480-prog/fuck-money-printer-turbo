"""Fase 31: guion y voz, sin proveedores externos ni archivos de salida."""
from pathlib import Path
import unittest
from unittest.mock import patch

from src import audio_processor as audio, script_generator as scripts, voice_synthesizer as voice
from src.research import Dossier


def script(*lines, closing=None):
    return scripts.ScriptOutput(
        metadata=scripts.VideoMetadata(title="Test", description="", tags=[]),
        scenes=[scripts.Scene(scene_id=i, narration_text=line, visual_prompt="test")
                for i, line in enumerate(lines, 1)],
        narration_full=" ".join(lines), closing_question=closing,
    )


def transcript(text):
    return [{"words": [dict(word=w, start=i / 3, end=(i + 1) / 3)
                       for i, w in enumerate(text.split())]}]


def setUpModule():
    """Sin red: la ortografía y el espectador tienen sus propias pruebas."""
    for name, value in (("src.script_generator._fix_spelling", {}), ("src.viewer.watch", None)):
        off = patch(name, return_value=value)
        off.start()
        unittest.addModuleCleanup(off.stop)


class VoiceGuardTests(unittest.TestCase):
    def test_closing_keeps_facts_and_is_idempotent(self):
        s = script("Escribe un libro en 1823. ¿Fue justo?", "Comenta el fallo en 1825. ¿FUE JUSTO?",
                   "¿Fue justo? ¿Fue justo?", "Comenta tu opinión.", closing="¿Otro final?")
        for _ in range(2):
            scripts._sync_narration_full(s)
            self.assertEqual(s.narration_full, "Escribe un libro en 1823. Comenta el fallo en 1825. ¿Fue justo?")
            self.assertEqual(s.closing_question, "¿Fue justo?")
            self.assertEqual([x.scene_id for x in s.scenes], [1, 2, 3])

    def test_closing_survives_duplicate_scene(self):
        s = script("Fue poeta.", "Fue poeta. ¿Qué opinas?", "¡Síguenos!")
        self.assertEqual(scripts._sync_narration_full(s).narration_full, "Fue poeta. ¿Qué opinas?")

    def test_retry_only_outside_margin_or_topic(self):
        def candidate(n):
            return script("Padilla " + "navegó " * (n - 1))
        wrong = script("Un relato sin protagonista.")
        with patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY="", NARRATION_WPM=100), \
                patch.object(scripts, "research_topic", side_effect=lambda topic: Dossier(topic)):
            self.assertIn("100 palabras por minuto", scripts._build_system_prompt(1, 100, 8))
            for results, best in [
                ([candidate(90)], 0), ([candidate(110)], 0), ([wrong, candidate(86), wrong], 1),
                ([candidate(77), candidate(125), candidate(60)], 0), ([candidate(70), candidate(112), candidate(60)], 1),
                ([candidate(80), wrong, wrong], 0), ([candidate(75), RuntimeError()], 0),
            ]:
                with patch.object(scripts, "_generate_with_gemini_cascade", side_effect=results) as gen:
                    self.assertIs(scripts.generate_script("Padilla", 1), results[best])
                    self.assertEqual(gen.call_count, len(results))
            with patch.object(scripts, "_generate_with_gemini_cascade", return_value=wrong) as gen:
                with self.assertRaises(ValueError):
                    scripts.generate_script("Padilla", 1)
                self.assertEqual(gen.call_count, 3)

    def test_number_expansion_does_not_hide_leaked_instructions(self):
        rest = " fue el año de la victoria naval de la flota sobre las fuerzas enemigas en el lago."
        scenes = script("1823" + rest).scenes
        spoken = "mil ochocientos veintitrés" + rest
        audio.validate_narration(scenes, transcript(spoken))
        with self.assertRaises(audio.NarrationError):
            audio.validate_narration(scenes, transcript("Notas del director estilo y dicción " + spoken))

    def test_invalid_transcript_or_missing_short_question(self):
        body = "Una victoria naval cambió el destino de la ciudad."
        scenes = script(body, "¿Fue justo?").scenes
        for segments in (None, [{"text": "Extra"}] + transcript(body + " ¿Fue justo?"),
                         [{"words": [{"word": "Una"}]}], transcript(body),
                         transcript(body + " ¿Fue justo? ¿Fue justo?")):
            with self.assertRaises(audio.NarrationError):
                audio.validate_narration(scenes, segments)

    def test_silence_not_hidden_by_whisper(self):
        for pause in ((0, 2.5), (2, 6), (6, 10)):
            with patch.object(audio, "get_audio_info_and_silences", return_value=(10, [pause])), \
                    patch.object(audio, "transcribe_audio_with_whisper") as whisper:
                with self.assertRaises(audio.NarrationError):
                    audio.process_audio_and_align(Path("test.mp3"), script("Hola").scenes)
                whisper.assert_not_called()

    def test_no_fake_mp3_on_ffmpeg_failure(self):
        with patch.object(voice.settings, "ENABLE_AUDIO_MASTERING", False), \
                patch.object(voice.subprocess, "run") as run, patch.object(Path, "unlink"), \
                patch.object(Path, "replace") as replace:
            run.return_value.returncode = 1
            run.return_value.stderr = b"invalid audio"
            for suffix in ("wav", "mp3"):
                with self.assertRaises(RuntimeError):
                    voice._master_audio(Path("raw." + suffix), Path("dest.mp3"))
                self.assertIn("libmp3lame" if suffix == "wav" else "copy", run.call_args.args[0])
            replace.assert_not_called()

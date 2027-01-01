"""Trabajo 20261222_130447: un corte de 20 segundos gastó los 12 modelos de Gemini."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import network, script_generator as scripts, voice_synthesizer as voice
from src.research import Dossier

DOWN = OSError("[Errno 11001] getaddrinfo failed")


def setUpModule():
    """Sin red: la ortografía y el espectador tienen sus propias pruebas."""
    for name, value in (("src.script_generator._fix_spelling", {}), ("src.viewer.watch", None)):
        off = patch(name, return_value=value)
        off.start()
        unittest.addModuleCleanup(off.stop)


class OutageTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(network.time, "sleep"))
        self.enterContext(patch.object(scripts, "research_topic", side_effect=lambda topic: Dossier(topic)))
        self.enterContext(patch.multiple(scripts.settings, GEMINI_API_KEY="test", DEEPSEEK_API_KEY="", ELEVENLABS_API_KEY=""))
        self.enterContext(patch.object(type(scripts.settings), "get_gemini_model_candidates", lambda s: ["a", "b", "c"]))

    def test_short_outage_repeats_the_same_model(self):
        done = scripts.ScriptOutput(metadata=scripts.VideoMetadata(title="T", description="", tags=[]),
                                    scenes=[scripts.Scene(scene_id=1, narration_text="Padilla navegó.", visual_prompt="x")],
                                    narration_full="Padilla navegó.")
        with patch.object(network, "_online", side_effect=[False, False, True]), \
                patch.object(scripts, "_generate_with_gemini", side_effect=[DOWN, done]) as call:
            self.assertIs(scripts.generate_script("Padilla", 1, target_words=2), done)
        self.assertEqual([c.kwargs["model_name"] for c in call.call_args_list], ["a", "a"])

    def test_long_outage_says_so_and_never_changes_the_voice(self):
        with patch.object(network, "_online", return_value=False), \
                patch.object(scripts, "_generate_with_gemini", side_effect=DOWN) as call:
            with self.assertRaisesRegex(ConnectionError, "conexión a internet"):
                scripts.generate_script("Padilla", 1)
            self.assertEqual(call.call_count, 1)
            with patch.object(voice, "_synthesize_gemini_tts", side_effect=DOWN), patch.object(voice, "_synthesize_edge_tts") as edge, \
                    tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ConnectionError):
                    voice.synthesize_voice("Hola.", Path(tmp) / "a.mp3", provider="gemini")
                edge.assert_not_called()


if __name__ == "__main__":
    unittest.main()

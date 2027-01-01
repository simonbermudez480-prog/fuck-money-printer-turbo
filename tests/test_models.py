"""Fase 49: los modelos más nuevos de Google que admite el plan gratuito, sin que su saturación detenga el video."""
import unittest
from contextlib import suppress
from unittest.mock import patch

from src import quality_gate as qa, script_generator as scripts, social_copywriter as social, web_chronicle as chronicle
from src.config import settings
from src.research import Dossier

NEW, LITE = "gemini-helium", "gemini-3.5-flash-lite"
DOSSIER = Dossier("La historia del Vasa", "Vasa", "es", "El Vasa se hundió en 1628 al salir del puerto de Estocolmo.")
SCRIPT = scripts.ScriptOutput(
    metadata=scripts.VideoMetadata(title="Vasa", description="", tags=[]), narration_full="El Vasa se hundió en 1628.",
    scenes=[scripts.Scene(scene_id=1, narration_text="El Vasa se hundió en 1628.", visual_prompt="test")])
REQUESTS = {
    "ángulo": lambda model: scripts._find_angle(DOSSIER, 5),
    "guion": lambda model: scripts._generate_with_gemini("Vasa", 1, 100, 8, model_name=model, dossier=DOSSIER),
    "verificación": lambda model: scripts._check_facts(SCRIPT, DOSSIER),
    "corrección": lambda model: scripts._rewrite_lines(SCRIPT, DOSSIER, [scripts.Doubt(scene=1, said="1628", truth="1627")]),
    "fotos": lambda model: qa._call_vision(["IMAGE 1:"]),
    "redes": lambda model: social._generate_with_gemini("Vasa", "Se hundió.", 60, model_name=model),
    "crónica": lambda model: chronicle._generate_with_gemini("El Vasa"),
}


def setUpModule():
    """Sin red: la ortografía tiene sus propias pruebas."""
    off = patch("src.script_generator._fix_spelling", return_value={})
    off.start()
    unittest.addModuleCleanup(off.stop)


class RequestTests(unittest.TestCase):
    """Lo que de verdad se envía a Google en cada encargo de la aplicación."""
    def setUp(self):
        self.enterContext(patch.object(settings, "GEMINI_API_KEY", "test"))
        for module in (scripts, qa, social):
            self.enterContext(patch.object(module, "mark_model_unhealthy"))
        self.enterContext(patch.object(qa.time, "sleep"))
        self.enterContext(patch.object(scripts, "RETRY_S", 0))
        self.enterContext(patch.multiple(qa, _EXHAUSTED_VISION_MODELS=set(), _NO_JSON_MODE_MODELS=set(), _TRANSIENT_VISION_FAILS={}))

    def sent(self, request, model):
        """Primera petición: (tokens para razonar, espera en ms)."""
        calls = []

        class Client:
            def __init__(self, api_key=None, http_options=None):
                self.models, self.wait = self, (http_options or {}).get("timeout")

            def generate_content(self, model, contents, config=None):
                config = config if isinstance(config, dict) else config.model_dump(exclude_none=True)
                calls.append(((config.get("thinking_config") or {}).get("thinking_budget"),
                              (config.get("http_options") or {}).get("timeout") or self.wait))
                raise RuntimeError("fin de la prueba")

        with patch("google.genai.Client", Client), patch.object(qa, "get_vision_models", lambda client: [model]), \
                patch.object(type(settings), "get_gemini_model_candidates", lambda s: [model]), suppress(Exception):
            REQUESTS[request](model)
        return calls[0]

    def test_lite_models_are_always_asked_to_think(self):
        """Google cambió 2.5 Flash por 3.5 Flash-Lite, que no razona si no se le pide: aprobó una lápida para hablar de plexiglás."""
        for request in REQUESTS:
            with self.subTest(request=request):
                self.assertGreaterEqual(self.sent(request, LITE)[0] or 0, 4096)
                self.assertIsNone(self.sent(request, NEW)[0], "los demás ya razonan por defecto")

    def test_new_models_get_the_minutes_they_need(self):
        """Helium tardó 172 s en elegir el ángulo; con 45 s de espera se descartaba siempre."""
        for request in REQUESTS:
            with self.subTest(request=request):
                self.assertGreaterEqual(self.sent(request, NEW)[1], 180_000)
                self.assertLessEqual(self.sent(request, LITE)[1], 90_000)


class ConfiguredModelsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("src.config.available_gemini_models", return_value=None))
        self.enterContext(patch.dict("os.environ", {"GEMINI_FALLBACK_MODELS": "", "GEMINI_VISION_MODELS": ""}))

    def test_every_writer_is_a_candidate(self):
        self.assertLessEqual(set(settings.GEMINI_WRITER_MODELS), set(settings.get_gemini_model_candidates()))

    def test_no_name_is_one_that_google_redirects_to_another_model(self):
        """Pedir un nombre retirado no falla: contesta otro modelo, con otra calidad y otra forma de razonar."""
        redirected = {"gemini-2.5-flash", "gemini-2.5-pro", "gemini-3.5-flash", "gemini-3.7-flash"}
        used = {*settings.get_gemini_model_candidates(), *settings.GEMINI_WRITER_MODELS, *settings.get_gemini_vision_candidates()}
        self.assertFalse(redirected & used)

    def test_photos_leave_the_daily_quota_of_the_best_writer_for_scripts(self):
        """El plan gratuito da 20 peticiones diarias a cada modelo y una revisión de fotos puede gastar diez."""
        self.assertNotIn(settings.GEMINI_WRITER_MODELS[0], settings.get_gemini_vision_candidates())


if __name__ == "__main__":
    unittest.main()

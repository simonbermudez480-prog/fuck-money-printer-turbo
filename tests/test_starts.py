"""FR-80: tres comienzos con distinta imagen y titular, y elegir uno sin rehacer el video. Datos del guion de José Gregorio Hernández."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import main
from src import direction, variants, video_assembler
from src.script_generator import Scene, ScriptOutput, VideoMetadata

LINES = ("Murió sin médicos en el hospital que ayudó a equipar.", "José Gregorio Hernández trajo el microscopio a Venezuela.", "En 1919 salió a ver a una enferma y lo atropellaron.",
         "Sonaron las campanas de La Candelaria.", "Caracas llevó su féretro en hombros.", "¿Por qué nadie lo atendió?")
OTHERS = ("Trajo el primer microscopio y murió sin asistencia.", "Un mecánico mató al médico más querido de Caracas.")
HOOKS = ("El médico sin médico", "El hombre del microscopio", "Atropellado en La Pastora")


class StartTests(unittest.TestCase):
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory())) / "hernandez_9x16_20261231_100416"
        (self.job / "estudio").mkdir(parents=True)
        self.script = ScriptOutput(metadata=VideoMetadata(title="t", description="", tags=[]), format="historia", topic="José Gregorio Hernández", openings=[LINES[0], *OTHERS],
                                   hooks=list(HOOKS), hook_text=HOOKS[0], scenes=[Scene(scene_id=n, narration_text=t, visual_prompt="x") for n, t in enumerate(LINES, 1)])
        self.write("quality_report.json", {"topic": "José Gregorio Hernández", "status": "passed", "video_path": str(self.job / "v.mp4"), "master_sha256": "x"})
        self.write("estudio/ajustes.json", {"mood": "tragic_drama", "without": ["3b"]})
        self.write("estudio/partitura.json", {"heroes": ["2", "4", "5b"]})
        main.save_script_to_disk(self.script, target_path=self.job / "aligned_scenes.json")

    def write(self, name, data):
        (self.job / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def look(self):
        return json.loads((self.job / "estudio/ajustes.json").read_text(encoding="utf-8"))

    def test_the_writer_already_left_two_more_ways_to_begin(self):
        self.assertEqual([(o.line, o.hook) for o in variants.starts(self.job, self.script)], list(zip(OTHERS, HOOKS[1:])))
        self.script.hooks = []
        self.assertEqual(variants.starts(self.job, self.script), [], "sin su titular no se pueden enseñar")

    def test_a_start_never_promises_what_the_video_does_not_tell(self):
        """«Las velas que abrieron una tumba» seguía ofreciéndose cuando el incendio ya se había quitado del guion."""
        self.script.openings, self.script.hooks = [LINES[0], "Un incendio obligó a exhumar sus restos.", OTHERS[1]], [HOOKS[0], "Las velas que abrieron una tumba", HOOKS[2]]
        self.assertEqual([o.line for o in variants.starts(self.job, self.script)], [OTHERS[1]])

    def test_an_older_video_gets_them_on_request(self):
        self.script.hooks = []
        main.save_script_to_disk(self.script, target_path=self.job / "aligned_scenes.json")
        new = variants.Openings(openings=[variants.Opening(line=OTHERS[0], hook=HOOKS[1]), variants.Opening(line=LINES[0], hook="Repetido"), variants.Opening(line=OTHERS[1], hook="«Atropellado».")])
        with patch.object(variants, "_ask", return_value=new) as ask:
            main.more_starts(self.job)
        self.assertIn(LINES[0], ask.call_args.args[1])
        self.assertEqual([(o.line, o.hook) for o in variants.starts(self.job, self.script)], [(OTHERS[0], HOOKS[1]), (OTHERS[1], "Atropellado")])

    def test_choosing_one_records_only_the_first_sentence(self):
        with patch.object(main, "rewrite_scene", return_value=True) as say:
            main.use_start(self.job, OTHERS[0], HOOKS[1], "4")
        say.assert_called_once_with(self.job, 1, OTHERS[0])
        self.assertEqual({k: self.look()[k] for k in ("hook", "opening", "mood", "without")}, {"hook": HOOKS[1], "opening": "4", "mood": "tragic_drama", "without": ["3b"]})
        report = json.loads((self.job / "quality_report.json").read_text(encoding="utf-8"))
        self.assertTrue(report["pending_render"])

    def test_the_one_that_was_there_can_be_chosen_again(self):
        with patch.object(main, "rewrite_scene", return_value=True):
            main.use_start(self.job, OTHERS[0], HOOKS[1], "4")
        self.script.scenes[0].narration_text = OTHERS[0]
        self.assertEqual([(o.line, o.hook) for o in variants.starts(self.job, self.script)], [(LINES[0], HOOKS[0]), (OTHERS[1], HOOKS[2])])

    def test_each_start_opens_with_the_picture_of_what_it_says(self):
        """«El hospital sin médicos» salió sobre la Plaza de San Pedro: se elegía la siguiente foto más llamativa."""
        self.assertEqual(variants.photo_for(self.job, self.script, "Caracas entera cargó con su féretro."), "5b")
        self.assertEqual(variants.photo_for(self.job, self.script, "Trajo el microscopio a Venezuela."), "4", "la de esa escena es la que ya abre: otra llamativa")
        self.assertIsNone(variants.photo_for(self.job.parent, self.script, "Caracas."))

    def test_the_same_sentence_with_another_picture_needs_no_voice(self):
        with patch.object(main, "rewrite_scene") as say:
            main.use_start(self.job, LINES[0], HOOKS[2], "5b")
        say.assert_not_called()
        self.assertEqual((self.look()["hook"], self.look()["opening"]), (HOOKS[2], "5b"))

    def test_if_the_voice_fails_the_start_stays_as_it_was(self):
        before = self.look()
        with patch.object(main, "rewrite_scene", side_effect=RuntimeError("sin cuota")), self.assertRaises(RuntimeError):
            main.use_start(self.job, OTHERS[0], HOOKS[1], "4")
        self.assertEqual(self.look(), before)

    def test_the_test_version_begins_in_another_way_without_asking_again(self):
        (self.job / "images").mkdir()
        with patch.object(main, "OUTPUT_DIR", self.job.parent / "output"), patch.object(variants, "_ask") as ask, patch.object(main, "rewrite_scene") as say, patch.object(main, "reassemble_job") as mount:
            made = main.make_variant(self.job)
        ask.assert_not_called()
        say.assert_called_once_with(made, 1, OTHERS[0])
        mount.assert_called_once()
        look = json.loads((made / "estudio/ajustes.json").read_text(encoding="utf-8"))
        self.assertEqual((look["hook"], look["opening"]), (HOOKS[1], "4"), "otra frase, otro titular y otra imagen")


class SoundTests(unittest.TestCase):
    """Poner sonido de fondo a un video que ya estaba hecho: solo cambia la mezcla."""
    setUp, write, look = StartTests.setUp, StartTests.write, StartTests.look

    def test_only_the_sound_changes(self):
        def choose(script, _):
            script.scenes[2].tone, script.scenes[3].sound = "grave", "campanas"
            return True
        before = (self.job / "aligned_scenes.json").read_bytes()
        with patch.object(direction, "direct", side_effect=choose):
            self.assertTrue(main.add_sounds(self.job))
        self.assertEqual((self.look()["sounds"], self.look()["quiet"], self.look()["mood"]), ({"4": "campanas"}, False, "tragic_drama"))
        self.assertEqual((self.job / "aligned_scenes.json").read_bytes(), before, "la voz y el guion están sellados")
        self.assertTrue(json.loads((self.job / "quality_report.json").read_text(encoding="utf-8"))["pending_render"])

    def test_without_an_answer_or_a_place_for_it_nothing_changes(self):
        before = self.look()
        with patch.object(direction, "direct", return_value=False), self.assertRaisesRegex(RuntimeError, "Gemini"):
            main.add_sounds(self.job)
        with patch.object(direction, "direct", return_value=True):
            self.assertFalse(main.add_sounds(self.job))
        self.assertEqual(self.look(), before)


class LoopTests(unittest.TestCase):
    """FR-82: el video se repite solo. El motor deja un respiro tras la última palabra, y el control del máster lo sabe."""
    def test_the_breath_at_the_end_is_not_a_wrong_duration(self):
        asked = {}
        def render(output_video_path, **_):
            output_video_path.write_bytes(b"mp4")
        with tempfile.TemporaryDirectory() as tmp, patch("src.studio_engine.assemble_video_studio", side_effect=render), patch("src.video_assembler._render_ffmpeg", side_effect=render),                 patch.object(video_assembler, "inspect_master", side_effect=lambda path, ratio, seconds: asked.setdefault(engine, seconds) and {}):
            scenes = [Scene(scene_id=n, narration_text=t, visual_prompt="x", duration=4.0) for n, t in enumerate(LINES, 1)]
            for engine in ("estudio", "ffmpeg"):
                video_assembler.assemble_video(scenes=scenes, image_paths=[Path("x.png")] * 6, audio_path=Path("a.mp3"), subtitles_path=None, output_video_path=Path(tmp) / "v.mp4", temp_dir=Path(tmp), render_engine=engine)
        self.assertEqual(asked, {"estudio": 24.35, "ffmpeg": 24.0})
        self.assertIn(f"const BREATH: f32 = {video_assembler.BREATH};", (Path(main.__file__).parent / "estudio/src/job.rs").read_text(encoding="utf-8"), "el mismo valor en los dos lados")


if __name__ == "__main__":
    unittest.main()

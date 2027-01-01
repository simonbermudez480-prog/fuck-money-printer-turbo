"""Clips de video en las escenas: qué se busca, qué se acepta y cómo quedan en el trabajo. Sin red."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import catalogar_pelicula as catalogo
import main
from src import clips, more_photos
from src.quality_gate import load_manifest, media_credits, save_manifest
from src.script_generator import Scene, ScriptOutput

FILM = {"id": "carreteras_1929", "title": "Highways of Venezuela", "year": 1929, "country": "Venezuela", "credit": "National Archives (EE. UU.)", "license": "dominio público",
        "url": "https://catalog.archives.gov/x.mp4", "page": "https://catalog.archives.gov/id/7331", "shots": [
            {"n": 46, "a": 466.2, "b": 477.7, "place": "Mercado de Caracas", "people": "", "shows": "Burros cargados en el mercado de Caracas"},
            {"n": 21, "a": 204.8, "b": 210.2, "place": "", "people": "", "shows": "Una manada de reses levanta polvo en la sabana"}]}


def scene(n: int, text: str, **extra) -> Scene:
    return Scene(scene_id=n, narration_text=text, visual_prompt="x", search_keywords="x", **extra)


def scenes(*texts: str) -> list[Scene]:
    return [scene(n, text) for n, text in enumerate(texts, 1)]


def fake_clip(*_args, **_kwargs) -> dict:
    return {"frames": 240, "fps": 30}


def movie(path: Path, seconds: float = 3, size: str = "640x480", source: str = "testsrc2", extra: str = "") -> Path:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"{source}=size={size}:rate=24:duration={seconds}{extra}", "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


class ShelfTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(clips, "films", return_value=[FILM]))

    def test_what_is_read_on_screen_says_where_and_when(self):
        self.assertEqual(clips.tag_of(FILM, FILM["shots"][0]), "Mercado de Caracas, 1929")
        self.assertEqual(clips.tag_of(FILM, FILM["shots"][1]), "Venezuela, 1929", "sin lugar seguro, solo el país")

    def test_each_scene_takes_the_last_year_that_was_said(self):
        found = clips.years_of(scenes("Nació en un pueblo.", "En 1930 llegó a Caracas.", "Vendía en el mercado.", "Volvió en 1951."), "1901, Mérida")
        self.assertEqual(found, {1: 1930, 2: 1930, 3: 1930, 4: 1951})
        self.assertEqual(clips.years_of(scenes("Nació en un pueblo."), "1822-1830, Gran Colombia"), {1: 1822})
        self.assertEqual(clips.years_of(scenes("Tenía 1500 cabras."), ""), {1: 1500})

    def test_a_film_of_another_time_is_not_offered(self):
        self.assertEqual(len(clips.shelf({1: 1935}, set())), 2)
        self.assertEqual(clips.shelf({1: 1821, 2: None}, set()), {}, "una película de 1929 no ilustra la Independencia")
        self.assertEqual([s["n"] for _, s in clips.shelf({1: 1935}, {"carreteras_1929-46"}).values()], [21], "no se repite la de los últimos videos")

    def test_what_is_read_in_big_letters_or_hides_the_answer_takes_no_clip(self):
        self.assertTrue(clips._allowed(scene(1, "Tocaba el arpa.", part="pista 2")))
        for part in ("pregunta 1", "cuenta", "respuesta"):
            self.assertFalse(clips._allowed(scene(1, "x", part=part)))
        self.assertFalse(clips._allowed(scene(1, "x", hide="Teresa Carreño")))


class AddTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.images = self.folder / "job/images"
        self.images.mkdir(parents=True)
        self.scenes = scenes("Levantó capillas.", "En 1930 bajó a Caracas.", "Vendía en el mercado.", "Tejía lana con sus manos.", "Tocaba el arpa.", "Murió en 1997.")
        save_manifest(self.images, {"aspect_ratio": "9:16", "scenes": {str(n): {"source": "archive_catalog", "audit": "approved"} for n in range(1, 7)}})
        self.enterContext(patch.object(clips, "films", return_value=[FILM]))
        self.enterContext(patch.object(clips, "install", side_effect=fake_clip))
        self.enterContext(patch.object(clips, "_reel", return_value=Path("x.mp4")))
        self.stock = self.enterContext(patch.object(clips, "_from_stock", side_effect=lambda video, dest, tall, shows: {
            "source": "pexels_video", "clip": {"frames": 240, "fps": 30, "tag": ""}, "credit": {"title": video["t"], "label": video["t"], "attribution_required": False, "shot": video["t"]}}))

    def add(self, *picks: tuple[int, str, str], judged=None, found=None) -> dict:
        wanted = [clips.Pick(scene=n, film=film, stock=stock, shows="") for n, film, stock in picks]
        with patch.object(clips, "_choose", return_value=wanted) as self.choose, patch.object(clips, "_pexels", side_effect=found or (lambda q, tall: [{"t": q}])), \
                patch.object(clips, "_judge", side_effect=judged or (lambda offers: {n: o[2][0] for n, o in offers.items()})):
            self.count = clips.add_clips(self.images, self.scenes, "Un tejedor", "", True, self.folder)
        return {n: e["more"] for n, e in load_manifest(self.images)["scenes"].items() if e.get("more")}

    def test_film_first_and_stock_for_what_it_does_not_have(self):
        code = next(c for c, (_, s) in clips.shelf({1: 1930}, set()).items() if s["n"] == 46)
        more = self.add((3, code, ""), (4, "", "hands weaving wool"))
        self.assertEqual({n: (m[0]["id"], m[0]["source"], m[0]["clip"]["tag"]) for n, m in more.items()},
                         {"3": ("3v", "filmoteca", "Mercado de Caracas, 1929"), "4": ("4v", "pexels_video", "")})
        self.assertEqual(more["3"][0]["credit"]["shot"], "carreteras_1929-46")

    def test_the_first_scene_keeps_its_photo_and_there_are_never_too_many(self):
        self.add(*[(n, "", f"clip {n}") for n in range(1, 7)])
        self.assertNotIn(1, [s.scene_id for s in self.choose.call_args[0][0]])
        self.assertEqual(self.count, 2, "un tercio de las escenas como mucho")
        self.assertEqual(self.add((5, "", "otro"), (6, "", "otro más")) and self.count, 0, "los que ya hay cuentan")

    def test_a_film_far_from_the_year_told_is_ignored(self):
        code = next(iter(clips.shelf({1: 1930}, set())))
        self.assertEqual(self.add((6, code, "")), {}, "1997 no se cuenta con una película de 1929")

    def test_without_a_reviewer_no_stock_clip_enters(self):
        def down(_offers):
            raise RuntimeError("Gemini no respondió")
        with self.assertRaises(RuntimeError):
            self.add((4, "", "hands weaving wool"), judged=down)
        self.assertEqual(self.add((4, "", "hands weaving wool"), judged=lambda offers: {}), {})
        script = ScriptOutput.model_construct(visual_contract=None)
        with patch.object(clips, "add_clips", side_effect=RuntimeError("sin red")):
            self.assertEqual(main._clips(self.images, self.scenes, script, "9:16", "Un tejedor"), 0, "el video sigue con sus fotos")

    def test_a_clip_that_cannot_be_prepared_leaves_nothing_behind(self):
        (self.images / "scene_004v.png").write_bytes(b"a medias")
        self.stock.side_effect = ValueError("sin resolución")
        self.assertEqual(self.add((4, "", "hands weaving wool")), {})
        self.assertFalse((self.images / "scene_004v.png").exists())


class FileTests(unittest.TestCase):
    """Con videos de verdad, creados aquí mismo."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.dir = Path(cls.temp.name)

    def test_a_clip_is_left_as_the_engine_reads_it(self):
        dest = self.dir / "scene_002v.png"
        made = clips.install(str(movie(self.dir / "a.mp4", 3, "1080x1920")), dest, True)
        self.assertEqual(made, {"frames": 90, "fps": 30})
        data = dest.with_suffix(".h264").read_bytes()
        starts = [i for i in range(len(data) - 5) if data[i:i + 5] == b"\x00\x00\x00\x01\x09"]
        self.assertEqual(len(starts), 90, "un delimitador por fotograma: así los separa engine.js")
        whole = [any(data[k:k + 3] == b"\x00\x00\x01" and data[k + 3] & 31 == 5 for k in range(s, s + 400)) for s in starts]
        self.assertTrue(whole[0] and whole[15] and not whole[7], "cada medio segundo se puede empezar a leer")
        self.assertTrue(dest.stat().st_size and (self.dir / "scene_002v_raw.jpg").stat().st_size > 10_000)

    def test_an_old_film_loses_its_black_edges(self):
        path = movie(self.dir / "vieja.mp4", 3, "560x420", extra=",pad=640:480:40:30")
        clips.install(str(path), self.dir / "scene_003v.png", True, old=True)
        size = clips._probe(str(self.dir / "scene_003v.png"))
        self.assertTrue(500 <= size["width"] <= 560 and 380 <= size["height"] <= 420, size)

    def test_less_than_two_seconds_is_not_a_clip(self):
        with self.assertRaises(ValueError):
            clips.install(str(movie(self.dir / "corta.mp4", 1)), self.dir / "scene_004v.png", True)

    def test_the_user_can_put_a_video_of_their_own(self):
        job = self.dir / "job"
        (job / "images").mkdir(parents=True)
        save_manifest(job / "images", {"aspect_ratio": "9:16", "scenes": {"1": {"source": "cloudflare_ai", "audit": "approved", "more": [{"id": "1b"}]}}})
        script = ScriptOutput.model_construct(scenes=scenes("Tocaba el arpa."))
        with patch.object(main, "_load_job_context", return_value=({"topic": "x"}, script, job / "quality_report.json")), patch.object(main, "_refresh_job_gate_and_report"):
            self.assertTrue(main.replace_scene_image(job, 1, movie(self.dir / "mio.mov", 3, "1280x720")))
            entry = load_manifest(job / "images")["scenes"]["1"]
            self.assertEqual((entry["source"], entry["clip"], [m["id"] for m in entry["more"]]), ("manual", {"frames": 90, "fps": 30, "tag": ""}, ["1b"]))
            self.assertTrue((job / "images/scene_001.h264").is_file())
            # Y volver a una foto: el video deja de estar.
            photo = self.dir / "foto.png"
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(self.dir / "mio.mov"), "-frames:v", "1", str(photo)], check=True)
            self.assertTrue(main.replace_scene_image(job, 1, photo))
        self.assertNotIn("clip", load_manifest(job / "images")["scenes"]["1"])
        self.assertFalse((job / "images/scene_001.h264").exists())


class SplitTests(unittest.TestCase):
    """«Plaza Bolívar, Caracas» salió sobre una calle llena de coches: el plano llevaba dentro el final del anterior, unido por un fundido."""
    def test_a_piece_never_holds_two_shots(self):
        import numpy as np
        rng = np.random.default_rng(7)
        # Dos paisajes con manchas grandes, como los de verdad; el segundo se recorre con la cámara.
        view = lambda: np.kron(rng.integers(40, 215, (10, 30)), np.ones((8, 8))).astype(np.uint8)
        first, second = view()[:60, :80], view()
        still = [first] * 50
        fade = [(first * (1 - k / 10) + second[:60, :80] * (k / 10)).astype(np.uint8) for k in range(1, 10)]
        pan = [second[:60, k:80 + k] for k in range(0, 60)]
        cut = [np.full((60, 80), 120, np.uint8)] * 40
        found = catalogo.changes(np.stack(still + fade + pan + cut))
        self.assertEqual(len(found), 2, found)
        (a, b), (c, d) = found
        self.assertTrue(44 <= a <= 52 and 57 <= b <= 66, found)
        self.assertEqual((c, d), (119, 119))


class CreditTests(unittest.TestCase):
    def test_the_archive_is_named_in_the_description(self):
        with tempfile.TemporaryDirectory() as folder:
            save_manifest(Path(folder), {"aspect_ratio": "9:16", "scenes": {"1": {"source": "pexels", "audit": "approved", "more": [
                {"id": "1v", "source": "filmoteca", "audit": "approved", "clip": {"frames": 1}, "credit": {"title": FILM["title"], "year": FILM["year"], "author": FILM["credit"], "license": FILM["license"], "provider": FILM["credit"], "attribution_required": True}}]}}})
            text, uses_ai = media_credits(Path(folder))
        # «EE. UU.» se cortaba en el punto y la película salía «vía» quien ya se citaba como autor.
        self.assertEqual(text, "Películas de dominio público: «Highways of Venezuela» (1929), National Archives (EE. UU.).")
        self.assertFalse(uses_ai)

    def test_changing_the_sentence_keeps_the_clip(self):
        entry = {"more": [{"id": "3v", "source": "filmoteca", "clip": {"frames": 240}, "credit": {"title": "Highways of Venezuela"}}]}
        more_photos.recheck(entry, scene(3, "Vendía lana en el mercado.", archive_queries=["Mercado de Caracas"]), "Un tejedor")
        self.assertEqual(len(entry["more"]), 1)

    def test_a_shot_that_was_trimmed_is_downloaded_again(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(clips, "CACHE_DIR", Path(folder)), patch.object(clips.subprocess, "run", side_effect=lambda order, **_: Path(order[-1]).write_bytes(b"x")) as run:
            shot = {"n": 128, "a": 1235.58, "b": 1246.4}
            before = clips._reel(FILM, shot)
            self.assertEqual(clips._reel(FILM, shot), before)
            self.assertNotEqual(clips._reel(FILM, {**shot, "a": 1240.2}), before)
        self.assertEqual(run.call_count, 2)

    def test_every_film_in_the_library_is_complete(self):
        library = json.loads(clips.LIBRARY.read_text(encoding="utf-8"))["films"]
        self.assertTrue(library)
        for film in library:
            self.assertTrue(film["url"].startswith("https://") and film["credit"] and film["page"] and 1890 < film["year"] < 1980, film["id"])
            self.assertEqual(len({s["n"] for s in film["shots"]}), len(film["shots"]))
            for shot in film["shots"]:
                self.assertTrue(shot["b"] - shot["a"] >= 2.5 and shot["shows"] and len(clips.tag_of(film, shot)) < 60, (film["id"], shot["n"]))


if __name__ == "__main__":
    unittest.main()

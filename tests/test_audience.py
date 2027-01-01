"""Facebook, Reels de prueba, otro comienzo y dónde se va la gente. Sin red."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import main
from src import audience, buffer_publisher as buffer, results, variants, youtube_uploader as youtube
from src.script_generator import Scene, ScriptOutput, VideoMetadata
from src.social_copywriter import InstagramReelsPost, SocialBundle, TikTokPost, YouTubeShortsPost

BUNDLE = SocialBundle(topic="Convit", youtube_shorts=YouTubeShortsPost(title="T", description="D", tags=["historia"], pinned_comment="P"),
                      instagram_reels=InstagramReelsPost(hook_line="H", caption="Texto", hashtags=[f"#e{n}" for n in range(12)]), tiktok=TikTokPost(hook="H", caption="C", hashtags=["#historia"]))
NOW = datetime(2027, 1, 5, 12, 0, tzinfo=timezone.utc)


class BufferTests(unittest.TestCase):
    def send(self, platforms, seconds=60.0, channels=("youtube", "instagram", "tiktok", "facebook"), **options) -> tuple[dict, dict]:
        pub, sent = buffer.BufferPublisher("t"), {}
        pub._cached_channels = {p: {"id": f"ch_{p}"} for p in channels}
        with patch.object(pub, "_execute_create_post", side_effect=lambda v: sent.update({v["input"]["channelId"]: v["input"]}) or {"status": "success"}), \
                patch.object(pub, "upload_file", return_value="a1"), patch.object(buffer, "_video_seconds", return_value=seconds):
            answer = pub.publish_all_platforms(Path("v.mp4"), BUNDLE, platforms=platforms, **options)
        return sent, answer["platforms"]

    def test_facebook_gets_a_reel_with_few_tags(self):
        sent, answer = self.send(["facebook"])
        post = sent["ch_facebook"]
        self.assertEqual((post["metadata"], post["assets"]), ({"facebook": {"type": "reel"}}, [{"video": {"id": "a1"}}]))
        self.assertTrue(post["text"].startswith("Texto") and post["text"].count("#") == 3)
        self.assertEqual(answer["facebook"]["status"], "success")

    def test_what_does_not_fit_in_a_reel_goes_as_a_video(self):
        self.assertEqual(self.send(["facebook"], seconds=158)[0]["ch_facebook"]["metadata"], {"facebook": {"type": "post"}})

    def test_without_a_page_connected_it_says_so(self):
        sent, answer = self.send(["instagram", "facebook"], channels=("instagram",))
        self.assertEqual((list(sent), answer["facebook"]["status"]), (["ch_instagram"], "not_connected"))

    def test_a_trial_is_shown_first_to_people_who_do_not_follow(self):
        trial = self.send(["instagram"], trial=True)[0]["ch_instagram"]["metadata"]["instagram"]
        self.assertEqual((trial["trialReelGraduationStrategy"], trial["shouldShareToFeed"]), ("manual", False))
        self.assertNotIn("trialReelGraduationStrategy", self.send(["instagram"])[0]["ch_instagram"]["metadata"]["instagram"])

    def test_which_channels_there_are_is_kept_for_the_app(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(results, "CHANNELS", Path(folder) / "canales.json"), \
                patch.object(buffer.BufferPublisher, "get_channels", return_value={"tiktok": {}, "facebook": {}}) as ask, patch.object(results.settings, "BUFFER_ACCESS_TOKEN", "t"):
            results.sync_channels()
            results.sync_channels()
            self.assertEqual(json.loads(results.CHANNELS.read_text(encoding="utf-8"))["services"], ["facebook", "tiktok"])
            self.assertEqual(ask.call_count, 1, "una vez al día basta")


class VariantTests(unittest.TestCase):
    def setUp(self):
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job = self.jobs / "zambrano_9x16_20261226_192223"
        for name in ("images", "estudio", "temp"):
            (self.job / name).mkdir(parents=True)
        for name, data in {"quality_report.json": {"topic": "Luis Zambrano", "video_path": "C:/viejo.mp4", "master_sha256": "x", "status": "passed"}, "publication.json": {"platforms": {}},
                           "revision_final.json": {}, "request.json": {"topic": "Luis Zambrano", "plan": "20261226-1"}, "estudio/ajustes.json": {"hook": "El motor de 20 piezas", "mood": "epic_history"}}.items():
            (self.job / name).write_text(json.dumps(data), encoding="utf-8")
        (self.job / "estudio/mezcla_1.wav").write_bytes(b"x")
        self.script = ScriptOutput(metadata=VideoMetadata(title="t", description="", tags=[]), format="historia", openings=["Construyó un motor.", "Perdió una mano."],
                                   scenes=[Scene(scene_id=n, narration_text=t, visual_prompt="x") for n, t in enumerate(("Construyó un motor.", "Es Luis Zambrano.", "Una sierra le cortó la mano."), 1)])

    def test_the_copy_is_a_job_of_its_own(self):
        made = variants.copy_job(self.job, self.jobs / "output")
        report, request = (json.loads((made / f).read_text(encoding="utf-8")) for f in ("quality_report.json", "request.json"))
        self.assertRegex(made.name, r"^zambrano_9x16_\d{8}_\d{6}$")
        self.assertEqual((request["variant_of"], "plan" in request), (self.job.name, False))
        self.assertEqual((Path(report["video_path"]).name, report["pending_render"], "master_sha256" in report), (f"{made.name}.mp4", True, False))
        self.assertEqual([(made / n).exists() for n in ("publication.json", "revision_final.json", "temp", "estudio/mezcla_1.wav", "images")], [False] * 4 + [True])

    def make(self, opening=variants.Opening(line="Una sierra le cortó la mano y siguió inventando.", hook="Inventó sin una mano"), **patches):
        with patch.object(main, "OUTPUT_DIR", self.jobs / "output"), patch.object(main, "_load_job_context", return_value=(patches.get("report", {}), self.script, None)), \
                patch.object(variants, "_ask", return_value=variants.Openings(openings=[opening])) as ask, patch.object(main, "rewrite_scene", side_effect=patches.get("rewrite")) as say, patch.object(main, "reassemble_job") as mount:
            self.asked, self.said, self.mounted = ask, say, mount
            return main.make_variant(self.job)

    def test_only_the_first_sentence_and_the_title_change(self):
        made = self.make()
        self.said.assert_called_once_with(made, 1, "Una sierra le cortó la mano y siguió inventando.")
        self.mounted.assert_called_once()
        self.assertEqual(json.loads((made / "estudio/ajustes.json").read_text(encoding="utf-8")), {"hook": "Inventó sin una mano", "mood": "epic_history", "silent": False, "hidden": [], "without": []})
        self.assertIn("El motor de 20 piezas", self.asked.call_args[0][1])

    def test_if_it_fails_nothing_is_left_behind(self):
        with self.assertRaises(RuntimeError):
            self.make(rewrite=RuntimeError("sin voz"))
        self.assertEqual([d.name for d in self.jobs.iterdir() if d.is_dir()], [self.job.name])

    def test_a_format_with_its_own_structure_or_a_sent_video_has_no_other_opening(self):
        self.script.format = "ranking"
        with self.assertRaisesRegex(ValueError, "Historia"):
            self.make()
        self.script.format = "historia"
        (self.job / "publication.json").write_text(json.dumps({"platforms": {"instagram": {"status": "success"}}}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Instagram"):
            self.make()

    def test_both_go_to_instagram_and_only_there(self):
        with patch.object(main, "publish_job", return_value=True) as send:
            self.assertTrue(main.publish_trial([self.job, self.jobs / "otro"]))
        self.assertEqual([(c.args[1], c.kwargs["trial"]) for c in send.call_args_list], [(["instagram"], True)] * 2)


class TestFolderTests(unittest.TestCase):
    """El 30-12 una prueba montó la copia de un trabajo y sobrescribió el MP4 ya publicado: la copia guardaba la ruta del original."""
    def load(self, **env) -> dict:
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        job = root / "prueba/jobs/a"
        job.mkdir(parents=True)
        (job / "quality_report.json").write_text(json.dumps({"video_path": str(root / "output/a.mp4"), "contact_sheet": str(root / "output/review/a.png")}), encoding="utf-8")
        (job / "script.json").write_text(json.dumps({"metadata": {"title": "t", "description": "", "tags": []}, "scenes": [{"scene_id": 1, "narration_text": "Uno.", "visual_prompt": "x"}]}), encoding="utf-8")
        with patch.dict(main.os.environ, env), patch.object(main, "OUTPUT_DIR", root / "prueba/output"):
            report = main._load_job_context(job)[0]
        return {k: Path(v).relative_to(root).as_posix() for k, v in report.items()}

    def test_a_copy_in_a_test_folder_never_writes_over_the_original(self):
        self.assertEqual(self.load(ESTUDIO_WORK_DIR="prueba"), {"video_path": "prueba/output/a.mp4", "contact_sheet": "prueba/output/review/a.png"})

    def test_a_folder_chosen_by_the_user_is_respected(self):
        self.assertEqual(self.load(ESTUDIO_WORK_DIR="")["video_path"], "output/a.mp4")


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(youtube, "is_connected", return_value=True))
        self.client = MagicMock()
        self.client.reports.return_value.query.return_value.execute.return_value = {"rows": [[0.01, 1.2], [0.5, 0.61234], [1.0, 0.2]]}
        self.service = self.enterContext(patch.object(youtube, "service", return_value=self.client))

    def add(self, name, **info) -> Path:
        (self.jobs / name).mkdir()
        path = self.jobs / name / "publication.json"
        path.write_text(json.dumps({"published_at": "2027-01-01T12:00:00", "platforms": {"youtube": {"status": "success", **info}}}), encoding="utf-8")
        return path

    def saved(self, path):
        return json.loads(path.read_text(encoding="utf-8"))["platforms"]["youtube"].get("retention")

    def test_the_curve_is_kept_with_the_publication(self):
        direct, by_buffer = self.add("a", video_id="abcdefghijk"), self.add("b", link="https://www.youtube.com/watch?v=ABCDEFGHIJK")
        self.assertEqual(audience.sync(self.jobs, NOW), 2)
        self.assertEqual(self.saved(direct)["points"], [[0.01, 1.2], [0.5, 0.612], [1.0, 0.2]])
        self.assertTrue(self.saved(by_buffer))
        asked = self.client.reports.return_value.query.call_args_list
        self.assertEqual({c.kwargs["filters"] for c in asked}, {"video==abcdefghijk", "video==ABCDEFGHIJK"})
        self.assertEqual(audience.sync(self.jobs, NOW + timedelta(hours=2)), 0, "una vez al día basta")

    def test_what_has_just_come_out_waits(self):
        self.add("a", video_id="abcdefghijk", sent_at="2027-01-04T20:00:00.000Z")
        self.add("b", video_id="abcdefghijk", status="error")
        self.assertEqual(audience.sync(self.jobs, NOW), 0)
        self.service.assert_not_called()

    def test_without_youtube_nothing_is_asked(self):
        self.add("a", video_id="abcdefghijk")
        with patch.object(youtube, "is_connected", return_value=False):
            self.assertEqual(audience.sync(self.jobs, NOW), 0)
        self.service.assert_not_called()

    def test_reading_the_curve_is_part_of_the_permission(self):
        self.assertIn("https://www.googleapis.com/auth/yt-analytics.readonly", youtube.SCOPES)


if __name__ == "__main__":
    unittest.main()

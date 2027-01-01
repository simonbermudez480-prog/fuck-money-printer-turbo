"""Fase 50: YouTube sin intermediarios, envío directo a Buffer y publicación con fecha."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import main
from src import buffer_publisher as buffer, multiplatform_publisher as multi, publish_queue, youtube_uploader as youtube
from src.social_copywriter import InstagramReelsPost, SocialBundle, TikTokPost, YouTubeShortsPost

BUNDLE = SocialBundle(
    topic="Convit", youtube_shorts=YouTubeShortsPost(title="El médico <que> venció la lepra", description="D", tags=["historia"], pinned_comment="P"),
    instagram_reels=InstagramReelsPost(hook_line="H", caption="C", hashtags=["#historia"]), tiktok=TikTokPost(hook="H", caption="C", hashtags=["#historia"]))
DUE = datetime(2027, 1, 5, 22, 30, tzinfo=timezone.utc)


class RouteTests(unittest.TestCase):
    """Buffer dejó de publicar Shorts en su plan gratuito el 28-12-2026."""
    def publish(self, connected, **options):
        answers = {"instagram": {"status": "success", "post_id": "ig"}, "tiktok": {"status": "success", "post_id": "tk"},
                   "youtube": {"status": "error", "message": "Free plan"}}
        sent = Mock(side_effect=lambda platforms, **_: {"platforms": {p: answers[p] for p in platforms}})
        with patch.object(youtube, "is_connected", return_value=connected), patch.object(multi, "upload_video_to_youtube", return_value="v1") as up, \
                patch.object(buffer, "BufferPublisher", return_value=SimpleNamespace(publish_all_platforms=sent)), \
                patch.object(multi.settings, "BUFFER_ACCESS_TOKEN", "t"):
            result = multi.MultiPlatformPublisher().publish_multiplatform(Path("v.mp4"), BUNDLE, create_package=False, **options)
        return result, up, sent

    def test_a_connected_channel_does_not_go_through_buffer(self):
        result, up, sent = self.publish(True, ai_generated=True, publish_at=DUE)
        self.assertEqual((result["youtube"]["status"], result["youtube"]["video_id"], result["youtube"]["link"]),
                         ("scheduled", "v1", "https://youtu.be/v1"))
        self.assertEqual(sent.call_args.kwargs["platforms"], ["instagram", "tiktok"])
        self.assertIn("#historia", up.call_args.kwargs["description"])
        self.assertEqual((sent.call_args.kwargs["publish_at"], up.call_args.kwargs["publish_at"], up.call_args.kwargs["ai_generated"]), (DUE, DUE, True))

    def test_only_youtube_never_bothers_buffer(self):
        result, _, sent = self.publish(True, platforms=["youtube"])
        self.assertEqual(result["youtube"]["status"], "success")
        sent.assert_not_called()

    def test_without_a_channel_buffer_still_tries(self):
        result, up, sent = self.publish(False)
        up.assert_not_called()
        self.assertIn("youtube", sent.call_args.kwargs["platforms"])
        self.assertEqual(result["youtube"]["status"], "error")

    def test_a_failed_upload_does_not_stop_the_other_networks(self):
        with patch.object(youtube, "is_connected", return_value=True), \
                patch.object(multi, "upload_video_to_youtube", side_effect=youtube.NotConnected(youtube.RECONNECT)), \
                patch.object(buffer, "BufferPublisher", return_value=SimpleNamespace(publish_all_platforms=lambda **_: {"platforms": {"tiktok": {"status": "success"}}})), \
                patch.object(multi.settings, "BUFFER_ACCESS_TOKEN", "t"):
            result = multi.MultiPlatformPublisher().publish_multiplatform(Path("v.mp4"), BUNDLE, platforms=["youtube", "tiktok"], create_package=False)
        self.assertEqual((result["youtube"]["status"], result["youtube"]["message"], result["tiktok"]["status"]), ("error", youtube.RECONNECT, "success"))


class YouTubeTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.video = Path(tmp) / "v.mp4"
        self.video.write_bytes(b"mp4")
        self.enterContext(patch.object(youtube, "TOKEN_FILE", Path(tmp) / "token.json"))
        self.enterContext(patch.object(youtube, "SECRETS_FILE", Path(tmp) / "client_secrets.json"))

    def upload(self, **options):
        service = MagicMock()
        service.videos().insert.return_value.next_chunk.return_value = (None, {"id": "v1"})
        with patch.object(youtube, "service", return_value=service), patch.object(youtube, "MediaFileUpload"):
            found = youtube.upload_video_to_youtube(self.video, "El médico <que> venció", "Uno < dos", ["lepra"] * 90, **options)
        self.assertEqual(found, "v1")
        return service.videos().insert.call_args.kwargs["body"]

    def test_what_youtube_would_reject_is_cleaned(self):
        body = self.upload(privacy_status="public")
        self.assertEqual((body["snippet"]["title"], body["snippet"]["description"]), ("El médico que venció", "Uno dos"))
        self.assertLessEqual(len(",".join(body["snippet"]["tags"])), 500)
        self.assertEqual(body["status"]["privacyStatus"], "public")
        self.assertNotIn("publishAt", body["status"])

    def test_images_made_with_ai_are_declared(self):
        self.assertTrue(self.upload(ai_generated=True)["status"]["containsSyntheticMedia"])
        self.assertFalse(self.upload()["status"]["containsSyntheticMedia"])

    def test_a_date_keeps_it_private_until_then(self):
        status = self.upload(privacy_status="public", publish_at=DUE)["status"]
        self.assertEqual((status["privacyStatus"], status["publishAt"]), ("private", "2027-01-05T22:30:00Z"))

    def test_publishing_never_opens_the_browser(self):
        with patch.object(youtube, "InstalledAppFlow") as flow, self.assertRaises(youtube.NotConnected):
            youtube.service()
        flow.from_client_secrets_file.assert_not_called()

    def test_connecting_without_the_key_says_what_to_do(self):
        with self.assertRaisesRegex(youtube.NotConnected, "Ajustes"):
            youtube.connect()

    def test_the_permission_is_kept_with_the_name_of_the_channel(self):
        youtube.SECRETS_FILE.write_text("{}", encoding="utf-8")
        flow = MagicMock()
        flow.from_client_secrets_file.return_value.run_local_server.return_value = Mock(
            granted_scopes=youtube.SCOPES, scopes=youtube.SCOPES, to_json=lambda: "{}")
        service = MagicMock()
        listed = service.channels().list().execute
        with patch.object(youtube, "InstalledAppFlow", flow), patch.object(youtube, "build", return_value=service),                 patch.object(youtube, "CHANNEL_FILE", youtube.TOKEN_FILE.with_name("youtube.json")):
            listed.side_effect = youtube.HttpError(Mock(status=403, reason="x"), json.dumps({"error": {"errors": [{"reason": "accessNotConfigured"}]}}).encode())
            with self.assertRaisesRegex(youtube.NotConnected, "YouTube Data API v3"):
                youtube.connect()
            self.assertFalse(youtube.is_connected())
            listed.side_effect = None
            listed.return_value = {"items": [{"snippet": {"title": "Historias de Venezuela"}}]}
            self.assertEqual(youtube.connect(), "Historias de Venezuela")
            self.assertTrue(youtube.is_connected())
            self.assertIn("Historias de Venezuela", youtube.CHANNEL_FILE.read_text(encoding="utf-8"))

    def test_cancelling_or_leaving_a_box_unticked_connects_nothing(self):
        youtube.SECRETS_FILE.write_text("{}", encoding="utf-8")
        half = Mock(granted_scopes=youtube.SCOPES[:1], scopes=youtube.SCOPES)
        for answer, words in ((youtube.OAuth2Error("access_denied"), "Vuelve a intentarlo"), (AttributeError("sin respuesta"), "Vuelve a intentarlo"), ([half], "casillas")):
            with self.subTest(words), patch.object(youtube, "InstalledAppFlow") as flow, self.assertRaisesRegex(youtube.NotConnected, words):
                flow.from_client_secrets_file.return_value.run_local_server.side_effect = answer
                youtube.connect()
        self.assertFalse(youtube.is_connected())

    def test_reasons_are_told_in_plain_words(self):
        for reason, words in (("uploadLimitExceeded", "mañana"), ("youtubeSignupRequired", "canal"), ("quotaExceeded", "mañana")):
            error = youtube.HttpError(Mock(status=400, reason="Bad"), json.dumps({"error": {"errors": [{"reason": reason}]}}).encode())
            self.assertIn(words, youtube.explain(error))


class BufferTests(unittest.TestCase):
    def setUp(self):
        self.pub = buffer.BufferPublisher("t")
        self.pub._cached_channels = {p: {"id": f"ch_{p}"} for p in ("youtube", "instagram", "tiktok")}
        self.sent = []
        self.enterContext(patch.object(self.pub, "_execute_create_post", side_effect=lambda v: self.sent.append(v["input"]) or {"status": "success"}))

    def test_the_whole_file_goes_to_buffer_without_shrinking_it(self):
        with patch.object(self.pub, "upload_file", return_value="asset1"), patch.object(buffer, "upload_video_to_public_host") as host:
            self.pub.publish_all_platforms(Path("v.mp4"), BUNDLE)
        host.assert_not_called()
        self.assertEqual([i["assets"] for i in self.sent], [[{"video": {"id": "asset1"}}]] * 3)

    def test_github_is_only_a_reserve(self):
        with patch.object(self.pub, "upload_file", side_effect=RuntimeError("403")), patch.object(buffer, "upload_video_to_public_host", return_value="https://v.mp4"):
            self.pub.publish_all_platforms(Path("v.mp4"), BUNDLE, platforms=["tiktok"])
        self.assertEqual(self.sent[0]["assets"], [{"video": {"url": "https://v.mp4"}}])

    def test_a_date_reaches_every_network(self):
        with patch.object(self.pub, "upload_file", return_value="asset1"):
            self.pub.publish_all_platforms(Path("v.mp4"), BUNDLE, publish_at=DUE)
        self.assertEqual({(i["mode"], i["dueAt"]) for i in self.sent}, {("customScheduled", "2027-01-05T22:30:00Z")})

    def test_a_large_file_travels_in_parts(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "v.mp4"
            video.write_bytes(b"x" * 25)
            offsets = []

            def patch_part(url, headers, data, timeout):
                offsets.append((int(headers["Upload-Offset"]), len(data)))
                done = offsets[-1][0] + len(data) == 25
                return Mock(status_code=200 if done else 204, json=lambda: {"id": "asset1"})
            with patch.object(self.pub, "_organization", return_value="org"), patch.object(buffer, "PART_BYTES", 10), \
                    patch.object(buffer.requests, "post", return_value=Mock(status_code=201, headers={"Location": "https://uploads.buffer.com/uploads/a"})), \
                    patch.object(buffer.requests, "patch", side_effect=patch_part):
                self.assertEqual(self.pub.upload_file(video), "asset1")
        self.assertEqual(offsets, [(0, 10), (10, 10), (20, 5)])


class OldVideosTests(unittest.TestCase):
    """Convit, Uslar y Gallegos no llegaron a YouTube y son anteriores a la huella del máster: tienen que poder subirse."""
    def setUp(self):
        self.job = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.video = self.job / "v.mp4"
        self.video.write_bytes(b"mp4")
        scene = {"scene_id": 1, "narration_text": "Convit venció la lepra.", "visual_prompt": "x"}
        (self.job / "script.json").write_text(json.dumps({"metadata": {"title": "t", "description": "", "tags": []}, "scenes": [scene]}), encoding="utf-8")

    def publish(self, published_at, **report):
        (self.job / "quality_report.json").write_text(json.dumps({"status": "published", "topic": "Convit", "video_path": str(self.video), **report}), encoding="utf-8")
        (self.job / "publication.json").write_text(json.dumps({"published_at": published_at.isoformat(), "platforms": {
            "instagram": {"status": "success"}, "youtube": {"status": "error"}}}), encoding="utf-8")
        with patch.object(main, "publish_social", return_value={"youtube": {"status": "success", "video_id": "v1"}}) as send:
            return main.publish_job(self.job, ["youtube", "instagram"], None, None), send

    def test_the_same_file_goes_only_where_it_is_missing(self):
        done, send = self.publish(datetime.now() + timedelta(seconds=5))
        self.assertTrue(done)
        self.assertEqual(send.call_args.kwargs["platforms"], ["youtube"])

    def test_a_file_changed_afterwards_does_not(self):
        for when, extra in ((datetime.now() - timedelta(days=1), {}), (datetime.now() + timedelta(seconds=5), {"pending_render": True}),
                            (datetime.now() + timedelta(seconds=5), {"master_sha256": "otra"})):
            with self.subTest(extra):
                done, send = self.publish(when, **extra)
                self.assertFalse(done)
                send.assert_not_called()


class ScheduleTests(unittest.TestCase):
    def test_a_date_must_leave_time_to_upload(self):
        now = datetime(2026, 12, 30, 12, 0)
        self.assertEqual(main.parse_publish_at("2026-12-30T18:00", now), datetime(2026, 12, 30, 18, 0).astimezone(timezone.utc))
        for wrong in ("2026-12-30T12:05", "2026-12-29T18:00", "2027-06-01T18:00", "mañana"):
            with self.subTest(wrong), self.assertRaises(ValueError):
                main.parse_publish_at(wrong, now)

    def test_what_is_scheduled_is_not_sent_twice(self):
        self.assertEqual(publish_queue._pending(["youtube", "tiktok"], {"youtube": {"status": "scheduled"}, "tiktok": {"status": "error"}}), ["tiktok"])
        with tempfile.TemporaryDirectory() as tmp:
            complete = main.save_publication(Path(tmp), ["youtube"], {"youtube": {"status": "scheduled", "video_id": "v1", "link": "https://youtu.be/v1", "due_at": "2027-01-05T22:30:00Z"}})
            saved = json.loads((Path(tmp) / "publication.json").read_text(encoding="utf-8"))["platforms"]["youtube"]
        self.assertTrue(complete)
        self.assertEqual((saved["video_id"], saved["link"], saved["due_at"]), ("v1", "https://youtu.be/v1", "2027-01-05T22:30:00Z"))


if __name__ == "__main__":
    unittest.main()

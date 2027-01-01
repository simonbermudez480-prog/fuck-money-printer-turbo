"""Fase 50: qué pasó de verdad con cada publicación, según la red y no según lo que se envió."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src import results

LIMIT = "This post would go over this channel's daily posting limit, so it wasn't published."


def post(status, **extra):
    return {"status": status, "dueAt": None, "sentAt": None, "externalLink": None, "error": None, "metrics": [], **extra}


class SyncTests(unittest.TestCase):
    """Trabajo 20261216_005743: Buffer aceptó el video de Convit, falló al enviarlo y la app siguió diciendo «publicado»."""
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.jobs = Path(tmp)
        self.file = self.jobs / "convit" / "publication.json"
        self.file.parent.mkdir()
        self.write({"youtube": {"status": "success", "post_id": "yt1", "message": "ok"}, "instagram": {"status": "success", "post_id": "ig1", "message": "ok"}})
        self.enterContext(patch.object(results, "_youtube_videos", return_value={}))
        self.enterContext(patch.object(results, "STAMP", self.jobs / "cache" / "resultados.json"))  # nunca la de la aplicación

    def write(self, platforms):
        self.file.write_text(json.dumps({"published_at": "2026-12-16T01:00:00", "platforms": platforms}), encoding="utf-8")

    def sync(self, posts):
        with patch.object(results, "_buffer_posts", return_value=posts):
            summary = results.sync(self.jobs)
        return json.loads(self.file.read_text(encoding="utf-8"))["platforms"], summary

    def test_a_failure_after_sending_is_told_and_can_be_retried(self):
        saved, summary = self.sync({"yt1": post("error", error={"message": LIMIT}), "ig1": post("sent", externalLink="https://instagram.com/reel/a")})
        self.assertEqual((saved["youtube"]["status"], saved["youtube"]["message"]), ("error", LIMIT))
        self.assertEqual((saved["instagram"]["status"], saved["instagram"]["link"]), ("success", "https://instagram.com/reel/a"))
        self.assertTrue(saved["instagram"]["confirmed"])
        self.assertEqual(summary["failed"], ["convit · youtube"])

    def test_figures_are_kept_with_plain_names(self):
        metrics = [{"type": "views", "value": 4427}, {"type": "averageTimeWatched", "value": 46.73}, {"type": "shares", "value": 90}, {"type": "engagementRate", "value": 18}]
        saved, _ = self.sync({"yt1": None, "ig1": post("sent", metrics=metrics)})
        self.assertEqual(saved["instagram"]["metrics"], {"views": 4427, "seconds": 46.73, "shares": 90})

    def test_a_scheduled_post_keeps_its_date(self):
        saved, _ = self.sync({"yt1": post("scheduled", dueAt="2026-12-30T22:00:00.000Z"), "ig1": post("sending")})
        self.assertEqual((saved["youtube"]["status"], saved["youtube"]["due_at"]), ("scheduled", "2026-12-30T22:00:00.000Z"))
        self.assertEqual(saved["instagram"]["status"], "success")
        self.assertNotIn("confirmed", saved["instagram"], "todavía en camino")

    def test_removing_it_from_the_queue_is_not_the_same_as_forgetting_an_old_one(self):
        self.write({"youtube": {"status": "scheduled", "post_id": "yt1"}, "instagram": {"status": "success", "post_id": "ig1", "link": "https://instagram.com/reel/a"}})
        saved, _ = self.sync({"yt1": None, "ig1": None})
        self.assertEqual(saved["youtube"]["status"], "error")
        self.assertEqual((saved["instagram"]["status"], saved["instagram"]["link"]), ("success", "https://instagram.com/reel/a"))

    def test_a_publication_made_meanwhile_is_not_lost(self):
        def slow(ids):
            self.write({"youtube": {"status": "success", "post_id": "yt2"}, "instagram": {"status": "success", "post_id": "ig1"}})
            return {"yt1": post("error", error={"message": LIMIT}), "ig1": post("sent")}
        with patch.object(results, "_buffer_posts", side_effect=slow):
            results.sync(self.jobs)
        saved = json.loads(self.file.read_text(encoding="utf-8"))["platforms"]
        self.assertEqual((saved["youtube"]["post_id"], saved["youtube"]["status"]), ("yt2", "success"))

    def test_without_internet_nothing_changes(self):
        before = self.file.read_bytes()
        with patch.object(results, "_buffer_posts", side_effect=OSError("getaddrinfo failed")), self.assertRaises(OSError):
            results.sync(self.jobs)
        self.assertEqual(self.file.read_bytes(), before)

    def test_direct_uploads_are_followed_on_youtube(self):
        self.write({"youtube": {"status": "success", "video_id": "v1", "link": "https://youtu.be/v1"}})
        for video, expected in (({"status": {"uploadStatus": "processed"}, "statistics": {"viewCount": "120", "likeCount": "9", "commentCount": "2"}}, "success"),
                                ({"status": {"uploadStatus": "rejected", "rejectionReason": "duplicate"}}, "error"), (None, "error")):
            with patch.object(results, "_youtube_videos", return_value={"v1": video}):
                saved, _ = self.sync({})
            self.assertEqual(saved["youtube"]["status"], expected)
            self.write({"youtube": {"status": "success", "video_id": "v1", "link": "https://youtu.be/v1"}})


    def test_a_scheduled_post_can_be_taken_back(self):
        self.write({"youtube": {"status": "scheduled", "post_id": "yt1"}, "instagram": {"status": "success", "post_id": "ig1"}})
        with patch.object(results.requests, "post", return_value=Mock(json=lambda: {"data": {"deletePost": {"__typename": "DeletePostSuccess"}}})) as sent:
            results.unschedule(self.file.parent, "youtube")
            with self.assertRaises(ValueError):
                results.unschedule(self.file.parent, "instagram")
        self.assertEqual(sent.call_args.kwargs["json"]["variables"], {"input": {"id": "yt1"}})
        self.assertEqual(list(json.loads(self.file.read_text(encoding="utf-8"))["platforms"]), ["instagram"])

    def test_if_buffer_does_not_remove_it_it_is_still_scheduled(self):
        self.write({"youtube": {"status": "scheduled", "post_id": "yt1"}})
        with patch.object(results.requests, "post", return_value=Mock(json=lambda: {"data": {"deletePost": {"__typename": "VoidMutationError", "message": "x"}}})),                 self.assertRaises(RuntimeError):
            results.unschedule(self.file.parent, "youtube")
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"))["platforms"]["youtube"]["status"], "scheduled")


class YouTubeDownTests(unittest.TestCase):
    def test_an_expired_permission_does_not_hide_the_other_networks(self):
        with patch.object(results.youtube, "is_connected", return_value=True),                 patch.object(results.youtube, "service", side_effect=results.youtube.NotConnected(results.youtube.RECONNECT)):
            self.assertEqual(results._youtube_videos(["v1"]), {})


class QuotaTests(unittest.TestCase):
    def test_many_posts_cost_few_requests(self):
        """Buffer da 3.000 consultas al mes: preguntar por cada publicación gastaba una por cada una."""
        def answer(*_, json, **__):
            return Mock(status_code=200, json=lambda: {"data": {alias: post("sent") for alias in results._ALIAS.findall(json["query"])}})
        with patch.object(results.requests, "post", side_effect=answer) as sent, patch.object(results.settings, "BUFFER_ACCESS_TOKEN", "t"):
            posts = results._buffer_posts([f"id{n}" for n in range(47)])
        self.assertEqual((len(posts), sent.call_count), (47, 2))

    def test_a_deleted_post_does_not_hide_the_others(self):
        """Buffer anula la respuesta entera si falta una sola publicación."""
        def answer(*_, json, **__):
            asked = dict(zip(results._ALIAS.findall(json["query"]), results.re.findall(r'id:"(\w+)"', json["query"])))
            gone = [alias for alias, i in asked.items() if i == "borrada"]
            body = {"data": None, "errors": [{"path": gone, "extensions": {"code": "NOT_FOUND"}}]} if gone else {"data": {a: post("sent") for a in asked}}
            return Mock(status_code=200, json=lambda: body)
        with patch.object(results.requests, "post", side_effect=answer), patch.object(results.settings, "BUFFER_ACCESS_TOKEN", "t"):
            posts = results._buffer_posts(["a1", "borrada", "a2"])
        self.assertEqual({i: bool(p) for i, p in posts.items()}, {"a1": True, "borrada": False, "a2": True})

    def test_an_id_that_is_not_an_id_never_reaches_the_query(self):
        with patch.object(results.requests, "post") as sent, patch.object(results.settings, "BUFFER_ACCESS_TOKEN", "t"):
            self.assertEqual(results._buffer_posts(['x"){id} delete(']), {})
        sent.assert_not_called()


if __name__ == "__main__":
    unittest.main()

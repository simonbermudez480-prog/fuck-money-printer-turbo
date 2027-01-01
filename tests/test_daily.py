"""Fase 52: los videos del día. Qué temas y tipos tocan, y a qué hora sale cada uno según los resultados del canal."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import main
from src import daily

NOW = datetime(2026, 12, 30, 9, 40)
# Lo que ha publicado el canal: día, hora y vistas en Instagram y TikTok.
REAL = [("14 14:09", 337, 592), ("14 18:02", 2061, 876), ("14 19:00", 1517, 1445), ("15 11:33", 1817, 268), ("16 00:51", 577, 4245), ("19 11:58", 548, 582), ("19 14:03", 1729, 485),
        ("24 11:31", 806, 574), ("24 12:22", 336, 902), ("26 19:46", 36179, 9697), ("27 12:04", 259, 724), ("27 12:13", 183, 1200), ("27 22:01", 1446, 1015)]


class Channel(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(daily, "FILE", self.dir / "plan.json"))
        self.jobs = self.dir / "jobs"
        self.jobs.mkdir()

    def job(self, name, topic="Un tema", kind="historia", when=None, views=None, status="success", request=None, **report):
        folder = self.jobs / name
        folder.mkdir()
        self.write(folder / "request.json", {"topic": topic, "format": kind, **(request or {})})
        self.write(folder / "script.json", {"topic": topic, "format": kind, "reference_title": topic})
        self.write(folder / "quality_report.json", {"topic": topic, "status": "passed", **report})
        if when:
            stamp = "due_at" if status == "scheduled" else "sent_at"
            info = lambda v: {"status": status, stamp: when.astimezone().isoformat(), **({"metrics": {"views": v}} if v is not None else {})}
            self.write(folder / "publication.json", {"platforms": {net: info(v) for net, v in zip(("instagram", "tiktok"), views or (None, None))}})
        return folder

    def write(self, path, data):
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def real(self):
        for n, (when, *views) in enumerate(REAL):
            self.job(f"v{n:02d}_20261214_1200{n:02d}", f"Tema {n}", when=datetime.strptime(f"2026-12-{when}", "%Y-%m-%d %H:%M"), views=views)


class HourTests(Channel):
    def times(self, count, now=NOW, busy=()):
        return [t.strftime("%d %H:%M") for t in daily.free_times(count, now, list(busy), daily.performance(self.jobs, now))]

    def test_what_was_promised_with_the_results_of_the_channel(self):
        """Con dos videos, 18:30 y 21:00; con tres, uno de día, en la franja menos probada: a mediodía ya hay seis."""
        self.real()
        self.assertEqual(self.times(2), ["30 18:30", "30 21:00"])
        self.assertEqual(self.times(3, NOW.replace(hour=7)), ["30 09:00", "30 18:30", "30 21:00"])
        self.assertEqual(self.times(3), ["30 15:30", "30 18:30", "30 21:00"], "a las 9:40 la de la mañana ya pasó")

    def test_the_table_tells_how_each_part_of_the_day_does(self):
        self.real()
        table = {s["name"]: s for s in daily.performance(self.jobs, NOW)}
        self.assertEqual((table["Tarde-noche"]["videos"], table["Mediodía"]["videos"], table["Mañana"]["ratio"]), (3, 6, None))
        self.assertGreater(table["Tarde-noche"]["ratio"], 1.5)
        self.assertLess(table["Mediodía"]["ratio"], 1)

    def test_a_new_channel_starts_the_same_way(self):
        self.assertEqual(self.times(2), ["30 18:30", "30 21:00"])

    def test_the_daytime_hour_rotates_until_all_have_been_tried(self):
        self.real()
        tried = []
        for n in range(6):
            day = NOW.replace(hour=7) + timedelta(days=n)
            first = daily.free_times(3, day, [], daily.performance(self.jobs, day + timedelta(days=3)))[0]
            tried.append(first.strftime("%H:%M"))
            self.job(f"x{n}_20261230_12000{n}", when=first, views=(700, 700))
        self.assertEqual((tried[0], set(tried)), ("09:00", {"09:00", "15:30"}), tried)

    def test_results_change_the_hours(self):
        for n in range(8):
            self.job(f"n{n}_20261201_12000{n}", when=datetime(2026, 12, 1 + n, 21), views=(200, 200))
            self.job(f"m{n}_20261201_13000{n}", when=datetime(2026, 12, 1 + n, 12, 30), views=(3000, 3000))
        self.assertIn("30 12:30", self.times(2))
        self.assertNotIn("30 21:00", self.times(2))

    def test_one_hit_does_not_decide_alone(self):
        self.job("a_20261201_120000", when=datetime(2026, 12, 1, 9), views=(90000, 90000))
        for n in range(4):
            self.job(f"b{n}_20261201_13000{n}", when=datetime(2026, 12, 2 + n, 18, 30), views=(1500, 1500))
        self.assertEqual(self.times(2, NOW.replace(hour=6)), ["30 18:30", "30 21:00"])

    def test_views_of_yesterday_do_not_count_yet(self):
        self.job("a_20261229_120000", when=NOW - timedelta(hours=20), views=(5, 5))
        self.assertEqual(sum(s["videos"] for s in daily.performance(self.jobs, NOW)), 0)

    def test_never_an_hour_already_gone_nor_two_together(self):
        late = NOW.replace(hour=20, minute=30)
        self.assertEqual(self.times(3, late)[0][:2], "31", "a las 20:30 ya no da tiempo a crear uno para las 21:00")
        self.assertEqual(self.times(1, busy=[datetime(2026, 12, 30, 19, 15)]), ["30 12:30"])
        for busy in ([datetime(2026, 12, 30, 19, 15)], [datetime(2026, 12, 30, 12), datetime(2026, 12, 30, 20)]):
            taken = [*busy, *daily.free_times(3, NOW, list(busy), daily.performance(self.jobs, NOW))]
            gaps = [abs((a - b).total_seconds()) for i, a in enumerate(taken) for b in taken[:i]]
            self.assertGreaterEqual(min(gaps), 2 * 3600)

    def test_scheduled_and_published_today_take_their_hour(self):
        self.job("a_20261230_080000", when=datetime(2026, 12, 30, 18, 30), status="scheduled")
        self.assertEqual(daily.busy(self.jobs, []), [datetime(2026, 12, 30, 18, 30)])


class KindTests(Channel):
    def rows(self, *kinds):
        """Del más antiguo al más reciente: (tipo, vistas)."""
        return [{"format": k, "views": v, "when": f"202612{n:02d}"} for n, (k, v) in enumerate(kinds, 1)]

    def test_the_proven_one_and_the_least_tried(self):
        rows = self.rows(*[("historia", 1500)] * 15, ("quien", 0), ("mito", 0), ("ranking", 0))
        self.assertEqual(daily.choose_kinds(2, rows), ["historia", "quien"])
        self.assertEqual(daily.choose_kinds(3, rows), ["historia", "quien", "mito"])

    def test_the_best_one_changes_with_the_results(self):
        rows = self.rows(*[("historia", 900)] * 9, *[("mito", 6000)] * 3, ("quien", 100))
        self.assertEqual(daily.choose_kinds(1, rows), ["mito"])
        self.assertEqual(daily.choose_kinds(2, rows), ["mito", "ranking"])

    def test_one_a_day_alternates(self):
        rows = self.rows(*[("historia", 900)] * 5)
        self.assertNotEqual(daily.choose_kinds(1, rows), ["historia"])


def proposal(kind, topic, *articles):
    return daily.Proposal(kind=kind, topic=topic, articles=list(articles) or [topic])


class TopicTests(Channel):
    WIKI = {"Arnoldo Gabaldón": (7, True), "Rafael Vegas": (0, True), "Salto Ángel": (12, False), "Arepa": (6, False), "Cuatro": (4, False), "Hallaca": (5, False), "Joropo": (4, False), "Luis Zambrano": (5, True)}

    def material(self, title, **_):
        photos, person = self.WIKI.get(title, (0, False))
        return {"article": title, "about": "Algo.", "photos": photos, "person": person} if photos else None

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(daily, "IDEAS", self.dir / "ideas.json"))

    def save_ideas(self, *names):
        self.write(self.dir / "ideas.json", {"ideas": [{"article": n, "topic": n, "about": "", "reason": "Como Convit"} for n in names]})

    def choose(self, kinds, *proposals, done=()):
        with patch.object(daily, "_ask", return_value=daily.Proposals(proposals=list(proposals))) as self.asked, patch.object(daily, "_material", side_effect=self.material):
            return daily.choose_topics(kinds, list(done), [])

    def test_only_what_can_really_be_made(self):
        found = self.choose(["quien", "mito"], proposal("quien", "Rafael Vegas"), proposal("quien", "Salto Ángel"), proposal("quien", "Arnoldo Gabaldón"), proposal("mito", "Salto Ángel"))
        self.assertEqual([(i["kind"], i["topic"]) for i in found], [("quien", "Arnoldo Gabaldón"), ("mito", "Salto Ángel")], "sin fotos no; un acertijo es sobre una persona")

    def test_nothing_already_told(self):
        done = [{"topic": "la historia del venezolano Luis Zambrano", "article": "Luis Zambrano", "views": 47000, "format": "historia"},
                {"topic": "4 inventos venezolanos", "article": "", "views": 0, "format": "ranking"}]
        found = self.choose(["historia", "ranking"], proposal("historia", "Luis Zambrano"), proposal("historia", "Arnoldo Gabaldón"), proposal("ranking", "5 inventos venezolanos", "Arepa", "Cuatro", "Hallaca", "Joropo"),
                            proposal("ranking", "5 tradiciones de Venezuela", "Arepa", "Cuatro", "Hallaca", "Joropo", "No existe"), done=done)
        self.assertEqual([i["topic"] for i in found], ["Arnoldo Gabaldón", "4 tradiciones de Venezuela"], "la lista pide los puestos que se pueden llenar")

    def test_the_name_people_use_is_kept_if_it_leads_to_the_article(self):
        self.WIKI = {**self.WIKI, "Oso frontino": (6, False)}
        found = self.choose(["mito", "mito"], proposal("mito", "Oso frontino", "Tremarctos ornatus"), proposal("mito", "La catarata más alta", "Salto Ángel"))
        self.assertEqual([i["topic"] for i in found], ["Oso frontino", "Salto Ángel"])

    def test_the_same_subject_is_not_used_twice_in_a_day(self):
        found = self.choose(["historia", "quien"], proposal("historia", "Arnoldo Gabaldón"), proposal("quien", "Arnoldo Gabaldón"), proposal("quien", "Luis Zambrano"))
        self.assertEqual([i["topic"] for i in found], ["Arnoldo Gabaldón", "Luis Zambrano"])

    def test_if_the_model_fails_the_saved_ideas_are_used(self):
        self.save_ideas("Arnoldo Gabaldón")
        with patch.object(daily, "_ask", side_effect=RuntimeError("saturado")), patch.object(daily, "_material", side_effect=self.material):
            found = daily.choose_topics(["ranking"], [], [])
        self.assertEqual([(i["kind"], i["topic"]) for i in found], [("historia", "Arnoldo Gabaldón")])

    def test_a_story_uses_the_checked_ideas_and_does_not_ask(self):
        self.save_ideas("Rafael Vegas", "Arnoldo Gabaldón")
        found = self.choose(["historia"], proposal("historia", "Luis Zambrano"))
        self.assertEqual(([i["topic"] for i in found], self.asked.called), (["Arnoldo Gabaldón"], False))
        self.choose(["historia", "mito"], proposal("mito", "Salto Ángel"))
        self.assertNotIn("«historia»", self.asked.call_args.args[1])

    def test_the_model_knows_what_works_and_what_not_to_repeat(self):
        self.choose(["historia"], proposal("historia", "Arnoldo Gabaldón"), done=[{"topic": "Luis Zambrano", "article": "", "views": 47000, "watched": 36, "shares": 1295, "duration": 158, "format": "historia"}])
        prompt = self.asked.call_args.args[1]
        self.assertIn("Luis Zambrano", prompt)
        self.assertIn("47000", prompt)


class PlanTests(Channel):
    def make(self, count, now=NOW):
        topics = iter(["Arnoldo Gabaldón", "Salto Ángel", "Joropo", "Arepa"])
        choose = lambda kinds, done, avoid: [{"kind": k, "topic": next(topics), "about": "", "reason": "Como Luis Zambrano"} for k in kinds]
        with patch.object(daily, "choose_topics", side_effect=choose):
            return daily.plan(self.jobs, count, now)

    def saved(self):
        return json.loads(daily.FILE.read_text(encoding="utf-8"))["items"]

    def test_each_video_gets_its_hour_and_asking_again_adds(self):
        self.make(2)
        self.assertEqual([(i["topic"], i["at"]) for i in self.saved()], [("Arnoldo Gabaldón", "2026-12-30T18:30"), ("Salto Ángel", "2026-12-30T21:00")])
        self.make(1)
        items = self.saved()
        self.assertEqual((len(items), len({i["id"] for i in items})), (3, 3))
        self.assertEqual(len({i["at"] for i in items}), 3)

    def test_an_hour_that_goes_by_is_changed(self):
        self.make(2)
        daily.retime(self.jobs, NOW.replace(hour=18, minute=20))
        hours = {i["topic"]: i["at"] for i in self.saved()}
        self.assertEqual(hours["Salto Ángel"], "2026-12-30T21:00", "la que aún vale no se toca")
        self.assertGreater(hours["Arnoldo Gabaldón"], "2026-12-30T21:00")

    def test_what_was_already_sent_keeps_its_hour_and_leaves_the_next_day(self):
        self.make(1)
        [item] = self.saved()
        self.job("j_20261230_100000", when=datetime(2026, 12, 30, 18, 30), status="scheduled", request={"plan": item["id"]})
        daily.retime(self.jobs, NOW.replace(hour=22))
        self.assertEqual(self.saved()[0]["at"], "2026-12-30T18:30")
        self.assertEqual(json.loads(daily.FILE.read_text(encoding="utf-8"))["day"], "2026-12-30")
        daily.retime(self.jobs, NOW + timedelta(days=1))
        self.assertEqual(self.saved(), [])

    def test_what_was_never_made_does_not_stay_for_ever(self):
        self.make(2)
        self.job("j_20261230_100000", request={"plan": self.saved()[0]["id"]})
        daily.retime(self.jobs, NOW + timedelta(days=1))
        self.assertEqual(len(self.saved()), 2)
        daily.retime(self.jobs, NOW + timedelta(days=2))
        self.assertEqual([i["topic"] for i in self.saved()], ["Arnoldo Gabaldón"], "el que está hecho espera el visto bueno")

    def test_a_trial_reel_says_nothing_about_the_hour(self):
        folder = self.jobs / "prueba_20261220_120000"
        folder.mkdir()
        info = {"status": "success", "sent_at": "2026-12-20T21:00:00", "metrics": {"views": 90000}, "trial": True}
        (folder / "publication.json").write_text(json.dumps({"platforms": {"instagram": info}}), encoding="utf-8")
        self.assertEqual(sum(s["videos"] for s in daily.performance(self.jobs, NOW)), 0)

    def test_somebody_people_remember_gets_a_longer_video(self):
        idea = {"article": "Felipe Pirela", "topic": "Felipe Pirela", "about": "Cantante", "reason": "Cantó boleros", "photos": 1, "person": True, "minutes": 2.6, "state": "Zulia"}
        with patch.object(daily, "_read", return_value={"ideas": [idea]}), patch.object(daily, "_material") as look:
            [chosen] = daily.choose_topics(["historia"], [], [])
        look.assert_not_called()
        self.assertEqual((chosen["topic"], chosen["minutes"]), ("Felipe Pirela", 2.6))

    def test_changing_one_keeps_its_kind_and_its_hour(self):
        self.make(2)
        first = self.saved()[0]
        with patch.object(daily, "choose_topics", return_value=[{"kind": first["kind"], "topic": "Fruto Vivas", "about": "", "reason": ""}]) as choose:
            daily.swap(self.jobs, first["id"], NOW)
        after = self.saved()[0]
        self.assertEqual((after["topic"], after["at"], after["kind"]), ("Fruto Vivas", first["at"], first["kind"]))
        self.assertNotEqual(after["id"], first["id"], "el trabajo anterior, si lo había, ya no es suyo")
        self.assertIn("Arnoldo Gabaldón", choose.call_args.args[2])

    def test_a_video_already_made_can_join(self):
        folder = self.job("teresa_9x16_20261229_210500", "Teresa Carreño", "quien")
        daily.add(self.jobs, folder, NOW)
        daily.add(self.jobs, folder, NOW)
        [item] = self.saved()
        self.assertEqual((item["job"], item["kind"], item["at"]), (folder.name, "quien", "2026-12-30T18:30"))


    def test_the_ones_still_to_be_made_delay_the_next(self):
        self.make(1, NOW.replace(hour=17, minute=20))
        self.assertEqual(self.saved()[0]["at"], "2026-12-30T18:30")
        self.make(1, NOW.replace(hour=20, minute=20))
        self.assertGreater(max(i["at"] for i in self.saved()), "2026-12-31", "a las 20:20 con otro por delante no llega a las 21:00")

    def test_only_the_very_file_that_was_approved(self):
        self.make(3)
        a, b, c = self.saved()
        for n, (item, sha, pending) in enumerate(((a, "visto", False), (b, "otro", False), (c, "visto", True))):
            self.job(f"j{n}_20261230_10000{n}", request={"plan": item["id"]}, master_sha256=sha, pending_render=pending)
        data = json.loads(daily.FILE.read_text(encoding="utf-8"))
        for item in data["items"]:
            item["ok"] = "visto"
        self.write(daily.FILE, data)
        self.assertEqual(daily.approved(self.jobs, NOW), [(self.jobs / "j0_20261230_100000", a["at"])])

    def test_a_video_made_again_is_the_one_that_counts(self):
        self.make(1)
        [item] = self.saved()
        self.job("z_20261230_100000", request={"plan": item["id"]})
        last = self.job("a_20261230_103000", request={"plan": item["id"]})
        self.assertEqual(daily._jobs(self.jobs)[item["id"]], last)


class LaunchTests(unittest.TestCase):
    """Programar lo aprobado: cada video a su hora, y uno que falla no detiene a los demás."""
    def launch(self, results, ready=(("C:/jobs/a", "2026-12-30T18:30"), ("C:/jobs/b", "2026-12-30T21:00"))):
        with patch.object(main, "publish_job", side_effect=results) as send, patch.object(main, "parse_publish_at", side_effect=lambda t: f"<{t}>"), \
                patch.object(daily, "approved", return_value=[(Path(f), at) for f, at in ready]):
            return main.publish_day(["instagram", "tiktok"], "public", None), send

    def test_one_failure_does_not_stop_the_rest(self):
        ok, send = self.launch([RuntimeError("sin red"), True])
        self.assertFalse(ok)
        self.assertEqual([(str(c.args[0]).replace("\\", "/"), c.kwargs["publish_at"]) for c in send.call_args_list], [("C:/jobs/a", "<2026-12-30T18:30>"), ("C:/jobs/b", "<2026-12-30T21:00>")])

    def test_all_of_them_or_none(self):
        self.assertTrue(self.launch([True, True])[0])
        self.assertFalse(self.launch([], ())[0], "sin nada aprobado no dice que ha ido bien")

    def test_the_order_remembers_which_video_of_the_day_it_is(self):
        args = main.build_parser().parse_args(["--topic", "x", "--plan-item", "20261230-1"])
        self.assertEqual(args.plan_item, "20261230-1")


if __name__ == "__main__":
    unittest.main()

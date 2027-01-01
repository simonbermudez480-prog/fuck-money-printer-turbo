"""Fase 50: temas parecidos a los que mejor han funcionado, sin repetir y con material comprobado."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src import topic_ideas as ideas


def page(title, letters=9000):
    return {"title": title, "extract": f"{title} (Mérida, 1901-1990) fue un inventor venezolano. Nació pobre." + "x" * letters}


class IdeaTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.jobs = tmp / "jobs"
        self.enterContext(patch.object(ideas, "FILE", tmp / "cache" / "ideas.json"))
        self.job("zambrano", "La historia del venezolano Luis Zambrano", 158, {"views": 36179, "seconds": 69.1, "shares": 1133}, {"views": 9697})
        self.job("soto", "La historia del venezolano jesus soto", 56, {"views": 183, "seconds": 16.9, "shares": 1}, {"views": 1200}, article="Jesús Rafael Soto")
        self.job("vargas", "La historia de José María Vargas", 55, None, None)

    def job(self, name, topic, seconds, instagram, tiktok, article=""):
        folder = self.jobs / name
        folder.mkdir(parents=True)
        (folder / "script.json").write_text(json.dumps({"topic": topic, "reference_title": article}), encoding="utf-8")
        (folder / "quality_report.json").write_text(json.dumps({"topic": topic, "media_report": {"duration_s": seconds}}), encoding="utf-8")
        if instagram:
            (folder / "publication.json").write_text(json.dumps({"platforms": {
                "instagram": {"status": "success", "metrics": instagram}, "tiktok": {"status": "success", "metrics": tiktok}}}), encoding="utf-8")

    def suggest(self, proposed, pages=None):
        answer = ideas.Ideas(ideas=[ideas.Idea(article=t, reason="Inventor popular, como Luis Zambrano.") for t in proposed])
        with patch.object(ideas, "_cascade", return_value=answer), \
                patch.object(ideas, "_own_files", side_effect=lambda _, p: ["foto"] * (0 if p["title"] == "Sin fotos" else 9)), \
                patch.object(ideas, "_article", side_effect=lambda _, t: page(t) if pages is None else pages.get(t, {})):
            return ideas.suggest(self.jobs)

    def test_the_best_goes_first_with_the_part_that_was_watched(self):
        first, second = ideas.history(self.jobs)[:2]
        self.assertEqual((first["topic"], first["views"], first["watched"], first["shares"]), ("La historia del venezolano Luis Zambrano", 45876, 44, 1133))
        self.assertEqual(second["watched"], 30)

    def test_only_articles_with_enough_material_are_offered(self):
        found = self.suggest(["Humberto Fernández-Morán", "Fantasma", "Breve", "Sin fotos"],
                             {"Humberto Fernández-Morán": page("Humberto Fernández-Morán"), "Breve": page("Breve", 500), "Sin fotos": page("Sin fotos")})
        self.assertEqual([(i["topic"], i["about"], i["photos"]) for i in found],
                         [("Humberto Fernández-Morán", "Inventor venezolano.", 9)])

    def test_nothing_already_told_comes_back(self):
        """Jesús Soto se pidió sin tilde y su artículo se llama Jesús Rafael Soto."""
        told = ["Jesús Rafael Soto", "José María Vargas", "Luis Zambrano (inventor)", "Teresa Carreño"]
        self.assertEqual([i["article"] for i in self.suggest(told)], ["Teresa Carreño"])

    def test_the_next_time_they_are_different(self):
        self.assertEqual(len(self.suggest(["Teresa Carreño"])), 1)
        self.assertEqual([i["article"] for i in self.suggest(["Teresa Carreño", "Jacinto Lara"])], ["Jacinto Lara"])
        self.assertEqual([i["article"] for i in json.loads(ideas.FILE.read_text(encoding="utf-8"))["ideas"]], ["Jacinto Lara"])

    def test_without_new_ideas_the_old_ones_stay(self):
        self.suggest(["Teresa Carreño"])
        with self.assertRaisesRegex(RuntimeError, "ideas"):
            self.suggest(["Teresa Carreño"])
        self.assertEqual(len(json.loads(ideas.FILE.read_text(encoding="utf-8"))["ideas"]), 1)


class PeopleTests(unittest.TestCase):
    """Luis Zambrano suma dos tercios de las vistas del canal en Instagram, y muchos comentaron que lo habían conocido."""
    def setUp(self):
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(ideas, "FILE", self.jobs / "ideas.json"))

    def find(self, state="Zulia", **material):
        names = [ideas.Idea(article=a, reason="Cantó boleros") for a in material]
        with patch.object(ideas, "_ask_people", return_value=ideas.Ideas(ideas=names)), patch.object(ideas, "_material", side_effect=lambda title, *_: material[title] and {"article": title, "about": "", **material[title]}):
            return ideas.suggest_people(self.jobs, state)

    def test_they_are_told_in_longer_videos_and_may_lack_free_photos(self):
        found = self.find(**{"Felipe Pirela": {"photos": 3, "letters": 3200, "person": True}, "Astolfo Romero": {"photos": 0, "letters": 31806, "person": True},
                             "Corto Sinfotos": {"photos": 0, "letters": 3100, "person": True}, "Teatro Baralt": {"photos": 9, "letters": 9000, "person": False}, "Nadie": None})
        self.assertEqual([(i["article"], i["minutes"], i["state"]) for i in found], [("Felipe Pirela", ideas.LONG, "Zulia"), ("Astolfo Romero", ideas.LONG, "Zulia")])

    def test_what_the_user_asked_for_survives_a_new_search(self):
        self.find(**{"Felipe Pirela": {"photos": 3, "letters": 3200, "person": True}})
        with patch.object(ideas, "_material", return_value={"article": "Humberto Fernández-Morán", "about": "", "photos": 5, "letters": 9000, "person": True}):
            ideas.add_idea("Fernández Morán", "Lo pidió @ana")
        with patch.object(ideas, "_ask", return_value=ideas.Ideas(ideas=[ideas.Idea(article="Juana Sujo", reason="x")])), patch.object(ideas, "_material", return_value={"article": "Juana Sujo", "about": "", "photos": 4, "person": True}):
            ideas.suggest(self.jobs)
        self.assertEqual([i["article"] for i in json.loads(ideas.FILE.read_text(encoding="utf-8"))["ideas"]], ["Juana Sujo", "Humberto Fernández-Morán", "Felipe Pirela"])

    def test_only_a_state_of_the_country(self):
        with self.assertRaises(ValueError):
            ideas.suggest_people(self.jobs, "Antioquia")


if __name__ == "__main__":
    unittest.main()

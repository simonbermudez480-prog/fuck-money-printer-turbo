"""FR-41: la foto que eligió el guion va primero. Escenas del trabajo 20261222_131622, sin proveedores."""
import unittest
from pathlib import Path
from unittest.mock import patch

from src import image_generator as images, quality_gate as qa
from src.script_generator import Scene

TOPIC = "La historia de Teresa de la Parra"


def photo(code, title, article="Teresa de la Parra"):
    return dict(code=code, title=f"Archivo:{title}.jpg", article_title=article, url=f"https://upload.wikimedia.org/{code}.jpg",
                license="CC0", author="A", description="")


PORTRAIT, STATUE = photo("A1", "Teresa de la Parra"), photo("A2", "Escultura en Parque Los Caobos")
MISTRAL = photo("B1", "1922-08, Social, en La Habana", "Gabriela Mistral")
CATALOG = [PORTRAIT, STATUE, MISTRAL]


def scene(text, file=None, subject=None):
    return Scene(scene_id=1, narration_text=text, visual_prompt="reading room", archive_queries=["Feminismo moderado"],
                 archive_file=file and file["title"], subject_name=subject)


class ArchiveCatalogTests(unittest.TestCase):
    def fetch(self, sc, source, seen=None):
        plan = dict(images._build_source_plan(sc, None, "9:16", None, 1, seen_urls=seen if seen is not None else set(), catalog=CATALOG))
        with patch.object(images, "_download_candidate", side_effect=lambda meta, *a, **kw: meta):
            return list(plan), plan[source](Path("unused"), 0) if source in plan else None

    def test_assigned_photo_is_the_first_source_and_needs_no_search(self):
        names, meta = self.fetch(scene("Se codeó con Gabriela Mistral.", MISTRAL, "Gabriela Mistral"), "archive_catalog")
        self.assertEqual((names[0], meta), ("archive_catalog", MISTRAL))
        self.assertEqual(qa.SOURCE_KINDS["archive_catalog"], "archive")

    def test_real_photo_of_the_protagonist_goes_before_stock_and_ai(self):
        claimed = {images._asset_key(PORTRAIT["url"])}
        names, meta = self.fetch(scene("Su feminismo era moderado."), "archive_reserve", claimed)
        self.assertEqual(meta, STATUE)
        self.assertTrue(all(names.index("archive_reserve") < names.index(n) for n in names if qa.SOURCE_KINDS[n] != "archive"))
        # Nunca para ilustrar a otra persona.
        self.assertNotIn("archive_reserve", self.fetch(scene("Conoció a Lydia Cabrera.", subject="Lydia Cabrera"), "")[0])

    def test_opaque_file_name_is_valid_only_if_the_sentence_names_it(self):
        def conflict(text, meta, subject=None):
            return qa._archive_conflict(qa.image_context(scene(text, subject=subject), "archive_catalog", meta), TOPIC)
        self.assertEqual(conflict("Se codeó con Gabriela Mistral.", MISTRAL, "Gabriela Mistral"), "")
        self.assertEqual(conflict("Su feminismo era moderado.", STATUE), "")
        self.assertIn("Gabriela Mistral", conflict("Su feminismo era moderado.", MISTRAL))
        self.assertTrue(conflict("Conoció a Lydia Cabrera.", PORTRAIT, "Lydia Cabrera"))

    def test_changing_the_assigned_photo_invalidates_the_cached_one(self):
        plain = scene("Su feminismo era moderado.")
        self.assertNotEqual(images._prompt_signature(plain, "9:16"),
                            images._prompt_signature(plain.model_copy(update={"archive_file": STATUE["title"]}), "9:16"))


if __name__ == "__main__":
    unittest.main()

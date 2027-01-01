"""FR-41: el guion parte del artículo completo y de fotografías que existen. Respuestas simuladas de Wikipedia."""
import unittest
from unittest.mock import patch

from src import research

ARTICLE = """Ana Teresa Parra Sanojo (París, 5 de octubre de 1889-Madrid, 23 de abril de 1936) fue una escritora venezolana.

== Biografía ==
Mantuvo una estrecha amistad con Gabriela Mistral. Su padre era cónsul venezolano en Berlín. Padecía asma.

=== Últimos años ===
En 1989 sus restos fueron trasladados al Panteón Nacional de Venezuela, en Caracas. La acompañó Lydia Cabrera.

== Véase también ==
Literatura de Venezuela

== Bibliografía ==
Biblioteca Nacional de Australia. Mueller, Rose Anna (2012).
"""


def link(title, image, description=""):
    return {"title": title, "pageimage": image, "description": description}


LINKS = [
    link("Panteón Nacional de Venezuela", "Panteón_Nacional_de_Caracas_.jpg", "mausoleo de héroes nacionales"),
    link("Gabriela Mistral", "Gabriela_Mistral_1945.jpg", "poetisa y diplomática chilena"),
    link("Biblioteca Nacional de Australia", "National_Library.jpg", "biblioteca en Camberra"),
    link("Asma", "Asthma.jpg", "enfermedad"),
    link("Caracas", "Collage_Caracas.jpg", "capital de Venezuela"),
    link("Lydia Cabrera", "Lidia_cabrera.JPG", "etnóloga cubana"),
    link("Berlín", "Flag_of_Berlin.svg", "capital de Alemania"),
]


class FakeWiki:
    """Contesta como la API de MediaWiki a las consultas que hace la investigación."""

    def __init__(self, articles=None, suggestions=(), links=LINKS, category=(), photos=(), english=None, visits=None, intros=None):
        self.photos, self.english, self.visits, self.intros = photos, english or {}, visits or {}, intros or {}
        self.articles = articles if articles is not None else {"Teresa de la Parra": ARTICLE}
        self.suggestions, self.links, self.category = list(suggestions), links, category
        self.calls = []

    def __call__(self, site, **p):
        self.calls.append((site, p))
        if p.get("action") == "opensearch":
            return [p["search"], self.suggestions if site == "es" else [], [], []]
        if p.get("generator") == "categorymembers":
            name = p["gcmtitle"].removeprefix("Category:")
            return {"query": {"pages": {"1": {"title": f"File:{name} en 1930.jpg"}}}} if name in self.photos else {}
        if p.get("exintro"):
            return {"query": {"pages": {t: {"title": t, "extract": self.intros[t]} for t in p["titles"].split("|") if t in self.intros}}}
        if p.get("prop") == "pageviews":
            return {"query": {"pages": {t: {"title": t, "pageviews": {"d": self.visits.get(t, 0)}} for t in p["titles"].split("|")}}}
        if p.get("prop") == "langlinks":
            return {"query": {"pages": {t: {"title": t, "langlinks": [{"*": self.english[t]}]}
                                        for t in p["titles"].split("|") if t in self.english}}}
        if p.get("prop") == "pageimages" and not p.get("generator"):
            return {"query": {"pages": {t: {"title": t, "pageimage": f"{t} English.jpg"} for t in p["titles"].split("|")}}}
        if p.get("generator") == "links":
            return {"query": {"pages": {str(i): page for i, page in enumerate(self.links)}}}
        if p.get("list") == "categorymembers":
            return {"query": {"categorymembers": [{"title": t} for t in self.category]}}
        if p.get("list") == "search":
            return {"query": {"search": []}}
        title = p.get("titles", "")
        if site == "es" and title in self.articles:
            return {"query": {"pages": {"1": {"title": title, "extract": self.articles[title]}}}}
        return {"query": {"pages": {"-1": {"title": title, "missing": ""}}}}


def info(lang, titles, width):
    return tuple(dict(title=t, url=f"https://upload.wikimedia.org/{t}", description="", license="Public domain",
                      author="A", page_url="p", license_url="", attribution_required=False, width=900, height=1200,
                      date="circa 1930")
                 for t in titles)


class ResearchTests(unittest.TestCase):
    def dossier(self, topic="La historia de Teresa de la Parra", own=(("File:Teresa de la Parra.jpg", True),), **kw):
        self.wiki = FakeWiki(**kw)
        with patch.object(research, "_api", side_effect=self.wiki), \
                patch.object(research, "_query_imageinfo_batch", side_effect=info), \
                patch.object(research, "_wiki_article_file_titles", side_effect=lambda lang, t: own if lang == "es" else ()):
            return research.research_topic(topic)

    def test_script_gets_the_article_body_not_just_its_introduction(self):
        found = self.dossier()
        self.assertEqual((found.title, found.lang), ("Teresa de la Parra", "es"))
        self.assertIn("En 1989 sus restos", found.text)
        self.assertIn("Lydia Cabrera", found.text)
        self.assertNotIn("Bibliografía", found.text)
        self.assertNotIn("Mueller, Rose Anna", found.text)

    def test_catalog_only_offers_what_the_article_tells(self):
        """Los enlaces de plantillas, los conceptos sueltos y los montajes no sirven para ilustrar una frase."""
        found = self.dossier(category=["File:Escultura de Teresa de la Parra.jpg", "File:Teresa de la Parra.jpg",
                                       "File:Las memorias.pdf"])
        own = [(e["code"], e["title"]) for e in found.catalog if e["code"].startswith("A")]
        self.assertEqual(own, [("A1", "File:Teresa de la Parra.jpg"), ("A2", "File:Escultura de Teresa de la Parra.jpg")])
        linked = [(e["code"], e["article_title"]) for e in found.catalog if e["code"].startswith("B")]
        # Por orden de aparición en el relato.
        self.assertEqual(linked, [("B1", "Gabriela Mistral"), ("B2", "Panteón Nacional de Venezuela"), ("B3", "Lydia Cabrera")])
        # El nombre del archivo delata una vista moderna o el retrato de otra persona.
        self.assertEqual(found.catalog[-1]["label"], "Lydia Cabrera, etnóloga cubana [Lidia cabrera]")
        self.assertEqual(found.catalog[-1]["year"], "1930")

    def test_a_person_is_introduced_by_what_their_article_says(self):
        """El rótulo de Charles Richet, fisiólogo y premio Nobel, decía «Escritor francés»: la descripción corta de Wikidata."""
        links = [link("Gabriela Mistral", "Gabriela_Mistral_1945.jpg", "escritora chilena"), link("Lydia Cabrera", "Lidia_cabrera.JPG", "35.ª presidenta de Cuba"),
                 link("Panteón Nacional de Venezuela", "Panteón_Nacional_de_Caracas_.jpg", "mausoleo de héroes nacionales")]
        found = self.dossier(links=links, intros={
            "Gabriela Mistral": "Gabriela Mistral (Vicuña, 7 de abril de 1889-Nueva York, 10 de enero de 1957) fue una médica y fisióloga chilena. Premio Nobel en 1913.",
            "Lydia Cabrera": "Lydia Cabrera (La Habana, 1899-Miami, 1991) fue una etnóloga cubana que ejerció como presidenta de 1979 a 1984.",
            "Panteón Nacional de Venezuela": "El Panteón Nacional es una edificación de Caracas (1874)."})
        self.assertEqual({e["article_title"]: e["label"].split(" [")[0] for e in found.catalog if e["code"][0] == "B"}, {
            "Gabriela Mistral": "Gabriela Mistral, médica y fisióloga chilena", "Lydia Cabrera": "Lydia Cabrera, 35.ª presidenta de Cuba",
            "Panteón Nacional de Venezuela": "Panteón Nacional de Venezuela, mausoleo de héroes nacionales"})

    def test_important_people_without_a_usable_photo_get_a_second_chance(self):
        """La foto principal de Gabriela Mistral mide 280 px y la de Lydia Cabrera, 110: hay otras en la misma fuente."""
        small = {"Gabriela Mistral 1945.jpg", "Lidia cabrera.JPG"}
        self.wiki = FakeWiki(english={"Gabriela Mistral": "Gabriela Mistral"}, photos=("Lydia Cabrera",))
        with patch.object(research, "_api", side_effect=self.wiki), \
                patch.object(research, "usable_images", side_effect=lambda pages: info("", [p["title"] for p in pages], 0)), \
                patch.object(research, "_query_imageinfo_batch", side_effect=lambda lang, titles, w: tuple(
                    m for m in info(lang, titles, w) if m["title"].removeprefix("File:") not in small)), \
                patch.object(research, "_wiki_article_file_titles", return_value=()):
            found = research.research_topic("Teresa de la Parra")
        self.assertEqual({e["article_title"]: e["title"] for e in found.catalog if "Panteón" not in e["article_title"]},
                         {"Gabriela Mistral": "File:Gabriela Mistral English.jpg", "Lydia Cabrera": "File:Lydia Cabrera en 1930.jpg"})

    def test_ambiguous_topic_means_the_article_people_look_for(self):
        titles = ["Batalla de Carabobo (1814)", "Batalla de Carabobo (1821)"]
        found = self.dossier("Batalla de Carabobo", suggestions=titles, visits=dict(zip(titles, (184, 1692))),
                             articles={t: f"La batalla de Carabobo fue un combate. {t}. " + ARTICLE for t in titles})
        self.assertEqual(found.title, titles[1])

    def test_file_without_a_usable_license_is_not_offered(self):
        self.wiki = FakeWiki()
        with patch.object(research, "_api", side_effect=self.wiki), \
                patch.object(research, "_query_imageinfo_batch", side_effect=lambda lang, titles, w: tuple(
                    m for m in info(lang, titles, w) if "Mistral" not in m["title"])), \
                patch.object(research, "_wiki_article_file_titles", return_value=()):
            found = research.research_topic("Teresa de la Parra")
        self.assertNotIn("Gabriela Mistral", [e["article_title"] for e in found.catalog])
        self.assertEqual([e["code"] for e in found.catalog], ["B1", "B2"])

    def test_a_topic_written_naturally_finds_its_article(self):
        """El subtítulo es parte de cómo se pide un video, no del nombre del artículo."""
        for topic, title in [("Simón Rodríguez, el maestro que Bolívar no olvidó", "Simón Rodríguez"), ("El Vasa: el barco que se hundió al salir del puerto", "Vasa"),
                             ("La historia de Teresa de la Parra — la voz que rompió el silencio", "Teresa de la Parra")]:
            with self.subTest(topic=topic):
                found = self.dossier(topic, articles={title: ARTICLE.replace("Ana Teresa Parra Sanojo", title)})
                self.assertEqual((found.title, found.topic), (title, topic))

    def test_misspelled_name_is_resolved(self):
        for topic, suggestions, expected in [
            ("la historia de Humberto fernadez mora", ["Humberto Fernández-Morán"], "la historia de Humberto Fernández-Morán"),
            ("romulo gallelgos", ["Avenida Rómulo Gallegos (Caracas)", "Rómulo Gallegos"], "Rómulo Gallegos"),
            ("La historia de Sima Rodríguez", ["Simón Rodríguez", "Municipio Simón Rodríguez"], "La historia de Simón Rodríguez"),
        ]:
            with self.subTest(topic=topic):
                name = expected.split(" de ")[-1]
                found = self.dossier(topic, articles={name: ARTICLE.replace("Ana Teresa Parra Sanojo", name)}, suggestions=suggestions)
                self.assertEqual(found.topic, expected)
                self.assertEqual(found.title, name)

    def test_a_similar_person_never_replaces_the_requested_one(self):
        for topic, suggestion in [("José Gregorio Peres", "José Gregorio Paredes"), ("José Gregorio Pérez", "José Gregorio Hernández"),
                                  ("Ana Torres", "Ana Torroja")]:
            with self.subTest(topic=topic):
                found = self.dossier(topic, articles={suggestion: ARTICLE.replace("Ana Teresa Parra Sanojo", suggestion)},
                                     suggestions=[suggestion])
                self.assertEqual((found.topic, found.title, found.text, found.catalog), (topic, "", "", []))

    def test_correct_topic_is_not_rewritten(self):
        self.assertEqual(self.dossier("La historia de Teresa de la parra", suggestions=["Teresa de la Parra"]).topic,
                         "La historia de Teresa de la parra")

    def test_without_network_the_script_can_still_be_written(self):
        with patch.object(research, "_api", return_value={}):
            found = research.research_topic("La guerra del Emú")
        self.assertEqual((found.topic, found.text, found.catalog), ("La guerra del Emú", "", []))


if __name__ == "__main__":
    unittest.main()

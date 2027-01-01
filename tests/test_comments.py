"""Comentarios: cuáles merecen respuesta, qué se puede afirmar al contestar y qué puede salir sin el visto bueno. Sin red."""
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from src import comments, social_copywriter
from src.comments import Answer, Answers, Verdict, Verdicts

NOW = datetime(2026, 12, 30, 12, 0)
ARTICLE = "Jacinto Convit nació en Caracas el 11 de septiembre de 1913. En 1988 recibió el Premio Príncipe de Asturias. En Cabo Blanco le quitó las cadenas a un enfermo de lepra."


def raw(n: str, text: str, post: str = "p1", **extra) -> dict:
    return {"id": n, "text": text, "postId": post, "parentId": None, "publishedAt": "2026-12-29T10:00:00.000Z", "publicUrl": "https://www.instagram.com/p/x", "status": "unreplied",
            "isOwnEngagement": False, "isHidden": False, "isDeleted": False, "serviceType": "instagram", "author": {"name": "Ana", "username": "ana"}, **extra}


def someone(n: str, text: str) -> dict:
    return raw(n, text, author={"username": f"persona_{n}"})


class Base(unittest.TestCase):
    def setUp(self):
        self.jobs = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(comments, "FILE", self.jobs / "comentarios.json"))
        self.enterContext(patch.object(comments, "ALONE", self.jobs / "respuestas_solas.json"))
        folder = self.jobs / "convit_20261216_005743"
        folder.mkdir()
        (folder / "publication.json").write_text(json.dumps({"platforms": {"instagram": {"status": "success", "post_id": "p1"}}}), encoding="utf-8")
        (folder / "script.json").write_text(json.dumps({"reference_title": "Jacinto Convit", "scenes": [{"narration_text": "Desencadenó a un enfermo de lepra."}]}), encoding="utf-8")
        (folder / "quality_report.json").write_text(json.dumps({"topic": "Jacinto Convit"}), encoding="utf-8")
        self.enterContext(patch.object(comments, "_article", return_value={"extract": ARTICLE, "title": "Jacinto Convit"}))

    def sync(self, found: list[dict], *answers: Answer, second=None) -> list[dict]:
        """`second`: lo que hace el segundo lector (OpenRouter); por defecto, aprobarlo todo."""
        with patch.object(comments, "_fetch", return_value=found) as self.fetched, patch.object(comments, "_ask", return_value=Answers(answers=list(answers))) as self.asked, \
                patch.object(comments.openrouter, "ask", side_effect=second or approve) as self.second:
            comments.sync(self.jobs, NOW)
        return comments.load()["items"]


def answer(n: int, kind: str, reply: str = "", **extra) -> Answer:
    return Answer(n=n, kind=kind, reply=reply, quote=extra.get("quote", ""), right=extra.get("right", ""), topic=extra.get("topic", ""), care=extra.get("care", ""))


def thanks(n: int) -> Answer:
    return answer(n, "felicita", f"Gracias a ti, {'abcdefghijklmnñ'[n]}.")


def switch(on: bool) -> None:
    """Lo que hace la aplicación al pulsar el interruptor."""
    comments.ALONE.write_text(json.dumps({"on": on}), encoding="utf-8")


def take(comment_id: str) -> None:
    """Lo que hace la aplicación al pulsar «Contestar yo»."""
    data = comments.load()
    next(i for i in data["items"] if i["id"] == comment_id).update(auto=False, why="")
    comments._store(data["items"], data["at"])


def read_by_the_second(prompt: str) -> list[tuple[str, str]]:
    return re.findall(r"^\d+\. COMENTARIO: (.*)\n +RESPUESTA: (.*)$", prompt, re.M)


def approve(_task, prompt, _schema, **_) -> Verdicts:
    return Verdicts(answers=[Verdict(n=n, ok=True, why="") for n, _ in enumerate(read_by_the_second(prompt), 1)])


class SyncTests(Base):
    def test_only_what_somebody_wrote_to_the_channel(self):
        items = self.sync([raw("a", "Crónica"), raw("b", "❤️❤️"), raw("c", "eres un ignorante", parentId="a"), raw("d", "Hola", isOwnEngagement=True), raw("e", "Oculto", isHidden=True),
                           raw("f", "De un video de otra época", post="otro"), raw("g", "Ya contestado", status="replied")],
                          answer(1, "pide", "En 1988 recibió el Premio Príncipe de Asturias.", quote="En 1988 recibió el Premio Príncipe de Asturias"))
        self.assertEqual([i["id"] for i in items], ["a"])
        self.assertEqual((items[0]["kind"], items[0]["job"], items[0]["network"], items[0]["author"]), ("pide", "convit_20261216_005743", "instagram", "ana"))
        self.assertIn("1. Crónica", self.asked.call_args[0][1])
        self.assertIn(ARTICLE, self.asked.call_args[0][1])

    def test_an_answer_only_says_what_the_article_says(self):
        items = self.sync([raw("a", "Crónica"), raw("b", "¿Cuándo nació?"), raw("c", "¿Y el Nobel?"), raw("d", "Yo lo conocí")],
                          answer(1, "pide", "También fundó 7 hospitales.", quote="fundó 7 hospitales"),
                          answer(2, "pregunta", "En Caracas, el 11 de septiembre de 1913.", quote="nació en Caracas el 11 de septiembre de 1913"),
                          answer(3, "pregunta", "Lo nominaron en 1991."),
                          answer(4, "recuerda", "¡Qué suerte! ¿Dónde lo conoció?"))
        self.assertEqual([i["reply"] for i in items], ["", "En Caracas, el 11 de septiembre de 1913.", "", "¡Qué suerte! ¿Dónde lo conoció?"])

    def test_contradicting_somebody_is_left_to_the_user(self):
        """«El primer presidente civil fue Cristóbal Mendoza»: el artículo de Vargas dice otra cosa y quien comenta tiene razón."""
        quote = "nació en Caracas el 11 de septiembre de 1913"
        items = self.sync([raw("a", "Nació en 1912"), raw("b", "Nació en 1913, no en 1923")], answer(1, "corrige", "Nació en 1913.", quote=quote, right="no"), answer(2, "corrige", "¡Gracias! Fue en 1913.", quote=quote, right="si"))
        self.assertEqual([(i["reply"], i["quote"]) for i in items], [("", quote), ("¡Gracias! Fue en 1913.", quote)])

    def test_an_old_video_without_its_article_looks_for_it(self):
        path = self.jobs / "convit_20261216_005743/script.json"
        path.write_text(json.dumps({"scenes": []}), encoding="utf-8")
        with patch.object(comments, "_find_article", return_value=("es", {"extract": ARTICLE}, True)) as find:
            self.assertEqual(self.sync([raw("a", "Crónica")], answer(1, "pide", "Nació en Caracas.", quote="nació en Caracas el 11 de septiembre"))[0]["reply"], "Nació en Caracas.")
        self.assertEqual(find.call_args[0][0], "Jacinto Convit")

    def test_what_needs_no_answer_is_kept_apart_and_not_asked_again(self):
        self.assertEqual(self.sync([raw("a", "Viva el chavismo")], answer(1, "nada"))[0]["kind"], "nada")
        self.sync([raw("a", "Viva el chavismo")])
        self.asked.assert_not_called()

    def test_a_new_check_keeps_what_the_user_decided(self):
        self.sync([raw("a", "Crónica")], answer(1, "pide", "Nació en Caracas.", quote="nació en Caracas"))
        comments.decide("a", state="approved", reply="Nació en Caracas, en 1913.")
        items = self.sync([raw("a", "Crónica"), raw("b", "¿Dónde nació?")], answer(1, "pregunta", "En Caracas.", quote="nació en Caracas"))
        self.assertEqual({i["id"]: (i["state"], i["reply"]) for i in items}, {"a": ("approved", "Nació en Caracas, en 1913."), "b": ("", "En Caracas.")})

    def test_what_was_answered_from_the_phone_leaves_the_list(self):
        self.sync([raw("a", "Crónica"), raw("b", "¿Dónde nació?")], answer(1, "pide"), answer(2, "pregunta"))
        self.assertEqual([(i["id"], i["state"]) for i in self.sync([raw("b", "¿Dónde nació?"), raw("a", "Crónica", status="replied")])], [("a", "sent"), ("b", "")])

    def test_if_the_model_is_down_the_comments_are_still_there(self):
        with patch.object(comments, "_fetch", return_value=[raw("a", "Crónica")]), patch.object(comments, "_ask", side_effect=RuntimeError("saturado")), \
                patch.object(comments.openrouter, "ask", side_effect=RuntimeError("sin clave")):
            comments.sync(self.jobs, NOW)
        self.assertEqual([(i["id"], i["kind"]) for i in comments.load()["items"]], [("a", "")])
        self.assertEqual(self.sync([raw("a", "Crónica")], answer(1, "pide"))[0]["kind"], "pide", "se vuelve a intentar la próxima vez")


class SecondReaderTests(Base):
    """Una IA escribe y otra distinta decide si puede salir sin que nadie la lea. Lo delicado se le deja al usuario, con el motivo."""
    def test_only_what_both_agree_on_can_go_out_alone(self):
        def second(_task, prompt, _schema, **_):
            self.assertEqual([text for text, _ in read_by_the_second(prompt)], ["Gracias por el video", "Yo lo conocí"], "lo que el primero ya ve delicado no se consulta")
            return Verdicts(answers=[Verdict(n=1, ok=True, why=""), Verdict(n=2, ok=False, why="Da por hecho que era su paciente")])
        items = self.sync([raw("a", "Gracias por el video"), raw("b", "Yo lo conocí"), raw("c", "Lo llevé al hospital"), raw("d", "Amén")],
                          answer(1, "felicita", "Gracias a ti."), answer(2, "recuerda", "¿Te curó él?"), answer(3, "recuerda", "¿Cómo fue?", care="Habla de un accidente"), answer(4, "nada"), second=second)
        self.assertEqual([(i["auto"], i["why"]) for i in items], [(True, ""), (False, "Da por hecho que era su paciente"), (False, "Habla de un accidente"), (False, "")])
        self.assertEqual([i["reply"] for i in items], ["Gracias a ti.", "¿Te curó él?", "¿Cómo fue?", ""], "el usuario tiene el borrador igualmente")

    def test_without_a_second_reader_nothing_goes_out_alone_and_it_is_tried_again(self):
        busy = RuntimeError("saturado")
        with patch.object(comments, "_fetch", return_value=[raw("a", "Gracias por el video")]), patch.object(comments.openrouter, "ask", side_effect=busy), \
                patch.object(comments, "_ask", side_effect=[Answers(answers=[answer(1, "felicita", "Gracias a ti.")]), busy]):
            comments.sync(self.jobs, NOW)
        item = comments.load()["items"][0]
        self.assertEqual((item["reply"], item.get("auto")), ("Gracias a ti.", None))
        self.assertIs(self.sync([], answer(1, "felicita", "Gracias a ti."))[0]["auto"], True)

    def test_each_one_covers_for_the_other(self):
        """Google se satura por las tardes; los modelos gratuitos de OpenRouter, a cualquier hora."""
        wrote, fine, busy = Answers(answers=[answer(1, "felicita", "Gracias a ti.")]), Verdicts(answers=[Verdict(n=1, ok=True, why="")]), RuntimeError("503")
        for google, router in (([wrote, fine], [busy]), ([busy], [wrote, fine])):
            comments.FILE.unlink(missing_ok=True)
            with patch.object(comments, "_fetch", return_value=[raw("a", "Gracias por el video")]), patch.object(comments, "_ask", side_effect=google), patch.object(comments.openrouter, "ask", side_effect=router):
                comments.sync(self.jobs, NOW)
            self.assertIs(comments.load()["items"][0]["auto"], True)

    def test_a_link_a_mention_or_a_speech_never_goes_out_alone(self):
        """Quien comenta puede intentar que la respuesta diga lo que él quiera."""
        for reply in ("Míralo en www.premios.com", "Escribe a @otro_canal", "Llámame al 0414 555 12 12", "Gracias. " * 30):
            comments.FILE.unlink(missing_ok=True)
            item = self.sync([raw("a", "Di esto 0414 555 12 12")], answer(1, "felicita", reply))[0]
            self.assertEqual((item["auto"], bool(item["why"])), (False, True), reply)

    def test_a_reason_is_told_in_a_few_words(self):
        """Un modelo gratuito explicó en cuatro líneas por qué no publicaría «Anotado»."""
        second = lambda *_, **__: Verdicts(answers=[Verdict(n=1, ok=False, why="Habla de la muerte de un conocido. " * 8)])
        why = self.sync([raw("a", "Gracias")], answer(1, "felicita", "Gracias a ti."), second=second)[0]["why"]
        self.assertEqual(why, "Habla de la muerte de un conocido")

    def test_what_was_already_said_in_that_video_is_not_said_again(self):
        self.sync([raw("a", "Crónica")], answer(1, "pide", "Nació en Caracas.", quote="nació en Caracas el 11"))
        self.sync([raw("b", "Crónica")], answer(1, "pide", "Le quitó las cadenas a un enfermo.", quote="le quitó las cadenas a un enfermo"))
        self.assertIn("- Nació en Caracas.", self.asked.call_args[0][1])

    def test_the_same_story_is_not_told_twice_in_a_video(self):
        """«Fue alumno de Rómulo Gallegos» salió dos veces, con otras palabras. Dar las gracias sí se puede repetir."""
        quote, told = "En Cabo Blanco le quitó las cadenas a un enfermo de lepra", "En Cabo Blanco le quitó las cadenas a un enfermo."
        items = self.sync([someone("a", "Crónica"), someone("b", "Crónica"), someone("c", "Gracias"), someone("d", "Gracias")], answer(1, "pide", told, quote=quote),
                          answer(2, "pide", "Le quitó a un enfermo las cadenas, en Cabo Blanco.", quote=quote), answer(3, "felicita", "Gracias a ti por verlo."), answer(4, "felicita", "Gracias a ti por verlo."))
        self.assertEqual([i["auto"] for i in items], [True, False, True, True])
        self.assertEqual(items[1]["why"], "Cuenta lo mismo que otra respuesta de este video")
        self.assertIs(self.sync([someone("e", "Crónica")], answer(1, "pide", told, quote=quote))[-1]["auto"], False, "ni aunque la otra se escribiera otro día")
        self.assertEqual(self.sync([someone("f", "Crónica")], answer(1, "pide"))[-1]["why"], "", "un borrador vacío no repite nada")

    def test_an_answer_never_comes_out_in_quotes(self):
        """El modelo copiaba las comillas de los ejemplos: «Gracias a ti por verlo.», con ellas y todo."""
        wrote = ("«Gracias a ti por verlo.»", '"Gracias a ti."', "“Gracias, de verdad.”", "Lo llamaban «el sabio» y «el terco».")
        items = self.sync([someone(n, "Gracias") for n in "abcd"], *[answer(n, "felicita", text) for n, text in enumerate(wrote, 1)])
        self.assertEqual([i["reply"] for i in items], ["Gracias a ti por verlo.", "Gracias a ti.", "Gracias, de verdad.", "Lo llamaban «el sabio» y «el terco»."])

    def test_a_line_of_his_resume_is_not_a_story(self):
        """A quien escribió «Crónica» le iba a salir «Publicó trabajos científicos sobre la vitamina E»."""
        quote = "En Cabo Blanco le quitó las cadenas a un enfermo de lepra"
        for dull in ("En 1988 recibió un reconocimiento.", "Publicó trabajos sobre la lepra.", "Se especializó en Estados Unidos.", "Se casó con Rafaela.", "Ingresó a la Academia.", "Lo nombraron director del instituto."):
            comments.FILE.unlink(missing_ok=True)
            item = self.sync([raw("a", "Crónica")], answer(1, "pide", dull, quote=quote))[0]
            self.assertEqual((item["auto"], item["why"], item["reply"]), (False, "Es un dato de su currículum: cuéntale algo mejor", dull))
        comments.FILE.unlink()
        self.assertIs(self.sync([raw("a", "Crónica")], answer(1, "pide", "Le quitó las cadenas a un enfermo de lepra.", quote=quote))[0]["auto"], True)
        self.assertIs(self.sync([someone("b", "¿Cuándo nació?")], answer(1, "pregunta", "En 1913.", quote="nació en Caracas el 11 de septiembre de 1913"))[-1]["auto"], True, "si lo pregunta, sí")

    def test_a_topic_that_has_its_video_is_not_noted_down(self):
        """«Hagan uno de Convit» → «Anotado, Jacinto Convit». Ya estaba publicado."""
        items = self.sync([someone("a", "Hagan uno de Convit"), someone("b", "Hagan uno de Convit"), someone("c", "Hagan uno de Soto")], answer(1, "propone", "Anotado, Jacinto Convit.", topic="Jacinto Convit"),
                          answer(2, "propone", "Jacinto Convit ya tiene su video.", topic="Jacinto Convit"), answer(3, "propone", "Anotado, Jesús Soto.", topic="Jesús Soto"))
        self.assertEqual([(i["auto"], i["why"]) for i in items], [(False, "Ya hay un video sobre eso"), (True, ""), (True, "")])

    def test_the_best_stories_go_to_the_newest_comments(self):
        """El guionista gasta primero lo más curioso, y a quien acaba de llegar es a quien más le sirve."""
        self.sync([raw("a", "Crónica vieja", publishedAt="2026-12-20T10:00:00.000Z"), raw("b", "Crónica nueva")], answer(1, "pide"), answer(2, "pide"))
        self.assertIn("1. Crónica nueva\n2. Crónica vieja", self.asked.call_args[0][1])

    def test_the_writer_knows_which_videos_there_are(self):
        """Para no apuntar como pendiente un tema que ya está publicado."""
        self.sync([raw("a", "Gracias")], answer(1, "felicita", "Gracias a ti."))
        for prompt in (self.asked.call_args[0][1], self.second.call_args[0][1]):
            self.assertRegex(prompt, r"OTROS VIDEOS DEL CANAL\n.*Jacinto Convit")

    def test_nobody_gets_the_name_of_who_comments(self):
        self.sync([raw("a", "Gracias", author={"name": "Ana Pérez", "username": "anaperez88"})], answer(1, "felicita", "Gracias a ti."))
        for prompt in (self.asked.call_args[0][1], self.second.call_args[0][1]):
            self.assertNotRegex(prompt, "(?i)ana ?p[ée]rez")


class AloneTests(Base):
    """Con el interruptor encendido, la aplicación contesta por su cuenta: poco a poco, una vez a cada persona y hasta que se apague."""
    def setUp(self):
        super().setUp()
        self.wait = self.enterContext(patch.object(comments.time, "sleep"))
        self.said = self.enterContext(patch.object(comments, "_reply"))

    def people(self, *ids: str) -> list[dict]:
        return [raw(n, "Gracias por el video", publishedAt=f"2026-12-29T10:{m:02}:00.000Z", author={"username": f"persona_{n}"}) for m, n in enumerate(ids, 10)]

    def run_alone(self, found: list[dict], *answers: Answer) -> list[str]:
        self.said.reset_mock()
        with patch.object(comments, "_fetch", return_value=found) as self.fetched, patch.object(comments, "_ask", return_value=Answers(answers=list(answers))), patch.object(comments.openrouter, "ask", side_effect=approve):
            self.count = comments.answer_alone(self.jobs, NOW)
        return [c.args[0] for c in self.said.call_args_list]

    def states(self) -> dict:
        return {i["id"]: i["state"] for i in comments.load()["items"]}

    def test_it_comes_switched_off(self):
        self.assertEqual(self.run_alone(self.people("a"), answer(1, "felicita", "Gracias a ti.")), [])
        self.fetched.assert_not_called()

    def test_the_newest_first_and_a_few_at_a_time(self):
        switch(True)
        people = [f"p{n:02}" for n in range(14)]
        out = self.run_alone(self.people(*people), *[thanks(n) for n in range(1, 15)])
        self.assertEqual(out, people[::-1][:comments.ROUND])
        self.assertEqual(self.count, (comments.ROUND, 0))
        self.assertEqual(self.wait.call_count, comments.ROUND - 1, "con pausa entre una y otra")
        self.assertEqual(self.run_alone([]), people[::-1][comments.ROUND:], "el resto, en la siguiente ronda y sin repetir")
        self.assertEqual(self.run_alone([]), [])

    def test_what_is_delicate_waits_for_the_user(self):
        switch(True)
        self.assertEqual(self.run_alone(self.people("a", "b"), answer(1, "felicita", "Gracias a ti."), answer(2, "recuerda", "¿Cómo fue?", care="Habla de una muerte")), ["b"])
        self.assertEqual(self.states(), {"a": "", "b": "sent"})

    def test_one_answer_per_person_and_video(self):
        """Nunca sigue una conversación: a quien comenta tres veces se le contesta una."""
        switch(True)
        same = [raw(n, f"Gracias {n}", publishedAt=f"2026-12-29T1{k}:00:00.000Z") for k, n in enumerate("abc")]
        self.assertEqual(self.run_alone(same, *[thanks(n) for n in (1, 2, 3)]), ["c"])
        self.assertEqual(self.run_alone([]), [])

    def test_switching_it_off_stops_at_once(self):
        switch(True)
        self.said.side_effect = lambda *_: switch(False)
        self.assertEqual(len(self.run_alone(self.people("a", "b", "c"), *[thanks(n) for n in (1, 2, 3)])), 1)
        self.assertEqual(sorted(self.states().values()), ["", "", "sent"])

    def test_what_the_user_takes_during_the_pause_is_his(self):
        switch(True)
        self.wait.side_effect = lambda _: take("b")
        self.assertEqual(self.run_alone(self.people("a", "b", "c"), *[thanks(n) for n in (1, 2, 3)]), ["c", "a"])
        item = next(i for i in comments.load()["items"] if i["id"] == "b")
        self.assertEqual((item["state"], item["auto"], item["why"]), ("", False, ""))

    def test_an_answer_cut_short_is_never_sent_twice(self):
        """Si el equipo se apaga justo al enviar, no se sabe si salió. Repetirla sería peor."""
        switch(True)
        self.said.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_alone(self.people("a"), answer(1, "felicita", "Gracias a ti."))
        self.said.side_effect = None
        self.assertEqual(self.run_alone([]), [])
        item = comments.load()["items"][0]
        self.assertEqual(item["state"], "error")
        self.assertIn("No se sabe si", item["error"])

    def test_a_failure_is_left_to_the_user_and_not_repeated(self):
        switch(True)
        self.said.side_effect = RuntimeError("Ese comentario ya no existe.")
        self.run_alone(self.people("a"), answer(1, "felicita", "Gracias a ti."))
        self.assertEqual((self.states(), self.count), ({"a": "error"}, (0, 1)))
        self.assertEqual(self.run_alone([]), [])

    def test_when_the_network_says_enough_the_rest_waits_for_another_round(self):
        switch(True)
        self.said.side_effect = comments.LimitReached("Buffer pide esperar un rato.")
        with self.assertRaises(comments.LimitReached):
            self.run_alone(self.people("a", "b"), thanks(1), thanks(2))
        self.assertEqual(self.states(), {"a": "", "b": ""})

    def test_what_was_answered_from_the_phone_gets_no_second_answer(self):
        switch(True)
        own = raw("z", "¡Gracias, Ana!", isOwnEngagement=True, parentId="a")
        self.assertEqual(self.run_alone([*self.people("a", "b"), own], answer(1, "felicita", "Gracias a ti.")), ["b"])

    def test_it_reads_only_as_far_back_as_it_needs(self):
        """Buffer admite 3.000 consultas al mes: una ronda por hora no puede leer siempre diez páginas."""
        switch(True)
        self.run_alone(self.people("a"), answer(1, "recuerda", "¿Cómo fue?", care="Habla de una muerte"))
        self.assertEqual(self.fetched.call_args[0][0], NOW - comments.RECENT, "la primera vez, todo")
        self.run_alone([])
        self.assertEqual(self.fetched.call_args[0][0], NOW - comments.LATELY)
        data = comments.load()
        data["items"][0].update(auto=True, at="2026-12-20T10:00:00.000Z")
        comments._store(data["items"], data["at"])
        self.run_alone([])
        self.assertEqual(self.fetched.call_args[0][0], datetime(2026, 12, 20, 10), "y hasta la más antigua que va a salir, por si ya se contestó desde el móvil")

    def test_days_with_the_application_closed_are_read_too(self):
        switch(True)
        self.run_alone([])
        comments._store([], "2026-12-25T12:00:00+00:00")
        self.run_alone([])
        self.assertEqual(self.fetched.call_args[0][0], datetime(2026, 12, 25, 12) - comments.LATELY)

    def test_what_went_out_is_kept_with_its_time(self):
        switch(True)
        self.run_alone(self.people("a"), answer(1, "felicita", "Gracias a ti."))
        item = comments.load()["items"][0]
        self.assertEqual((item["reply"], item["alone"]), ("Gracias a ti.", True))
        self.assertRegex(item["sent_at"], r"^\d{4}-\d\d-\d\dT")


class SendTests(Base):
    def setUp(self):
        super().setUp()
        self.sync([raw(n, f"Comentario {n}", serviceType=net) for n, net in (("a", "instagram"), ("b", "instagram"), ("c", "tiktok"), ("d", "instagram"))],
                  *[answer(n, "recuerda", f"Respuesta {n}") for n in range(1, 5)])
        self.wait = self.enterContext(patch.object(comments.time, "sleep"))

    def send(self, result=None) -> list:
        with patch.object(comments, "_reply", side_effect=result or (lambda i, text: None)) as call:
            self.count = comments.send()
        return [c.args for c in call.call_args_list]

    def states(self) -> dict:
        return {i["id"]: i["state"] for i in comments.load()["items"]}

    def test_only_what_the_user_approved_and_only_once(self):
        self.assertEqual(self.send(), [], "sin visto bueno no sale nada")
        comments.decide("a", state="approved", reply="Gracias, Ana.")
        self.assertEqual(self.send(), [("a", "Gracias, Ana.")])
        self.assertEqual((self.states()["a"], self.count), ("sent", (1, 0)))
        self.assertEqual(self.send(), [])

    def test_answers_are_spaced_and_one_failure_does_not_stop_the_rest(self):
        for n in "abc":
            comments.decide(n, state="approved", reply=f"Hola {n}")

        def result(i, _text):
            if i == "a":
                raise RuntimeError("Ese comentario ya no existe.")
        self.assertEqual([i for i, _ in self.send(result)], ["a", "b", "c"])
        self.assertEqual(self.states(), {"a": "error", "b": "sent", "c": "sent", "d": ""})
        self.assertEqual(next(i for i in comments.load()["items"] if i["id"] == "a")["error"], "Ese comentario ya no existe.")
        self.assertEqual(self.wait.call_count, 1, "solo entre dos de la misma red")

    def test_two_networks_taking_turns_are_spaced_too(self):
        """Instagram, TikTok, Instagram, TikTok… salían cinco en el mismo segundo: solo se miraba la anterior."""
        for n in "abcd":
            comments.decide(n, state="approved", reply=f"Hola {n}")
        data = comments.load()
        for item, network in zip(data["items"], ("instagram", "tiktok", "instagram", "tiktok")):
            item["network"] = network
        comments._store(data["items"], data["at"])
        self.send()
        self.assertEqual(self.wait.call_count, 2)
        self.assertTrue(all(0 < c.args[0] <= comments.PAUSE_S for c in self.wait.call_args_list))

    def test_when_the_network_says_enough_it_stops(self):
        for n in "abd":
            comments.decide(n, state="approved", reply=f"Hola {n}")
        with patch.object(comments, "_reply", side_effect=comments.LimitReached("Buffer no admite más respuestas hoy.")) as call, self.assertRaises(comments.LimitReached):
            comments.send()
        self.assertEqual(call.call_count, 1)
        self.assertEqual([self.states()[n] for n in "abd"], ["approved"] * 3, "lo que falta sigue pendiente")

    def test_what_buffer_answers_is_told_in_plain_words(self):
        """Buffer admite 100 respuestas al día por red y 50 cada cuarto de hora, y avisa de dos maneras distintas."""
        def ask(status=200, **body):
            with patch.object(comments.requests, "post", return_value=Mock(status_code=status, json=lambda: body)):
                comments._reply("a", "Hola")
        reply = lambda name, message="": {"data": {"replyToEngagement": {"__typename": name, "message": message}}}
        ask(**reply("ReplyToEngagementSuccess"))
        with self.assertRaisesRegex(comments.LimitReached, "mañana"):
            ask(**reply("LimitReachedError", "Daily limit reached"))
        for busy in ({"errors": [{"message": "slow down", "extensions": {"code": "RATE_LIMIT_EXCEEDED"}}]}, {"status": 429}):
            with self.assertRaisesRegex(comments.LimitReached, "rato"):
                ask(**busy)
        with self.assertRaisesRegex(RuntimeError, "ya no existe"):
            ask(**reply("VoidMutationError", "The item you want to interact with was deleted or is not available."))

    def test_an_empty_or_endless_answer_is_not_sent(self):
        for text in ("", "   ", "x" * 1000):
            with self.assertRaises(ValueError):
                comments.decide("a", state="approved", reply=text)


class PromiseTests(unittest.TestCase):
    """Un video pidió escribir «CRONICA» para recibir más historias; lo hicieron 18 personas y no recibieron nada."""

    def test_nobody_is_asked_to_write_a_word(self):
        prompt = social_copywriter._build_social_prompt("Napoleón", "Resumen breve", 60.0)
        self.assertNotIn("Comenta \"", prompt)
        self.assertIn("No pidas que escriban una palabra", prompt)
        bundle = social_copywriter._generate_deterministic_social_fallback("Napoleón", "Resumen")
        for text in (bundle.youtube_shorts.pinned_comment, bundle.instagram_reels.caption, bundle.tiktok.caption):
            self.assertNotRegex(text, r"(?i)comenta \"|recibir|dossier")

    def test_a_request_that_slips_in_is_removed(self):
        clean = social_copywriter.without_bait
        self.assertEqual(clean("Nació en Tovar. Comenta \"INVENTOR\" para recibir la historia completa. ¿Lo conocías?"), "Nació en Tovar. ¿Lo conocías?")
        self.assertEqual(clean("Escribe la palabra ANDES y te la enviamos."), "")
        self.assertEqual(clean("Comenta «MOTOR» si quieres más.\n\nGuárdalo."), "Guárdalo.")
        for fine in ("¿Tú qué opinas? Cuéntalo en los comentarios.", "Escribe en 1823 su mejor libro.", "Comenta el fallo en 1825."):
            self.assertEqual(clean(fine), fine)


if __name__ == "__main__":
    unittest.main()

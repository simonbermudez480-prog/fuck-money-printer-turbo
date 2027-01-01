"""OpenRouter: una respuesta con la forma pedida, o un error claro y a tiempo. Sin red."""
import json
import unittest
from itertools import repeat
from unittest.mock import MagicMock, patch

from src import openrouter
from src.comments import Answers, Verdict, Verdicts
from src.config import settings


def reply(body: dict, before: bytes = b"") -> MagicMock:
    answer = MagicMock()
    answer.__enter__.return_value.iter_content.side_effect = lambda _size: iter([before, json.dumps(body).encode()])
    return answer


def said(text: str | None) -> dict:
    return {"model": "z-ai/glm-5.3:free", "choices": [{"message": {"content": text}}]}


GOOD = '{"answers": [{"n": 1, "ok": true, "why": ""}]}'


class AskTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(settings, "OPENROUTER_API_KEY", "clave"))

    def ask(self, answer, **extra) -> Verdicts:
        with patch.object(openrouter.requests, "post", return_value=answer) as self.post:
            return openrouter.ask("segundo lector", "Léelas.", Verdicts, **extra)

    def test_the_answer_has_the_shape_that_was_asked_for(self):
        self.assertEqual(self.ask(reply(said(GOOD))), Verdicts(answers=[Verdict(n=1, ok=True, why="")]))
        sent = self.post.call_args.kwargs
        self.assertEqual(sent["headers"]["Authorization"], "Bearer clave")
        self.assertEqual(sent["json"]["models"], settings.OPENROUTER_MODELS, "si el primero está ocupado, OpenRouter pasa al siguiente")
        self.assertTrue(sent["json"]["provider"]["require_parameters"], "solo modelos que respetan el esquema")

    def test_blank_lines_while_it_thinks_and_words_around_the_answer_do_not_matter(self):
        self.assertTrue(self.ask(reply(said(f"Aquí tienes:\n```json\n{GOOD}\n```"), before=b"\n        \n\n")).answers[0].ok)

    def test_a_busy_model_or_an_empty_answer_says_so(self):
        with self.assertRaisesRegex(RuntimeError, "rate-limited"):
            self.ask(reply({"error": {"code": 429, "message": "Provider returned error", "metadata": {"raw": "glm is temporarily rate-limited upstream"}}}))
        with self.assertRaisesRegex(RuntimeError, "Add credits"):
            self.ask(reply({"error": {"code": 402, "message": "Add credits"}}))
        for empty in (None, "", "No puedo ayudar con eso."):
            with self.assertRaisesRegex(RuntimeError, "vacía"):
                self.ask(reply(said(empty)))

    def test_it_gives_up_on_time_even_if_it_keeps_sending_blank_lines(self):
        """Un modelo gratuito mandó líneas en blanco durante más de dos minutos: la espera de lectura nunca vencía."""
        slow = MagicMock()
        slow.__enter__.return_value.iter_content.side_effect = lambda _size: repeat(b"\n")
        with patch.object(openrouter.time, "monotonic", side_effect=range(0, 10_000, 10)), self.assertRaisesRegex(RuntimeError, "tardó"):
            self.ask(slow, patience=60)

    def test_without_a_key_nobody_is_asked(self):
        with patch.object(settings, "OPENROUTER_API_KEY", ""), self.assertRaisesRegex(RuntimeError, "OPENROUTER_API_KEY"):
            self.ask(reply(said(GOOD)))
        self.post.assert_not_called()


class SchemaTests(unittest.TestCase):
    def test_it_travels_flat_with_every_field_required_and_none_extra(self):
        schema = openrouter._strict(Answers)
        self.assertNotIn("$", json.dumps(schema))
        row = schema["properties"]["answers"]["items"]
        for part in (schema, row):
            self.assertEqual((part["additionalProperties"], set(part["required"])), (False, set(part["properties"])))
        self.assertEqual(row["properties"]["n"]["type"], "integer")
        self.assertIn("vacía si es 'nada'", row["properties"]["reply"]["description"], "las explicaciones de cada campo también llegan")


if __name__ == "__main__":
    unittest.main()

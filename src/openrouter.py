"""
OpenRouter: modelos de otras casas. Hacen de segundo lector, porque una respuesta debe revisarla alguien distinto de quien la escribió,
y de relevo cuando Google está saturado. Los gratuitos no cuestan nada: 50 peticiones al día.
"""
import json
import re
import time

import requests
from pydantic import BaseModel

from src.config import settings
from src.logger import logger

API = "https://openrouter.ai/api/v1/chat/completions"


def _strict(schema: type[BaseModel]) -> dict:
    """El esquema como lo piden las respuestas estructuradas: sin referencias, con todos los campos obligatorios y ninguno más."""
    whole = schema.model_json_schema()

    def flat(node: dict) -> dict:
        node = {**whole["$defs"][node["$ref"].rsplit("/", 1)[-1]], **node} if "$ref" in node else node
        node = {key: value for key, value in node.items() if key not in ("title", "$ref", "$defs")}
        if "items" in node:
            node["items"] = flat(node["items"])
        if "properties" in node:
            node["properties"] = {name: flat(field) for name, field in node["properties"].items()}
            node.update(required=list(node["properties"]), additionalProperties=False)
        return node

    return flat(whole)


def ask(task: str, prompt: str, schema: type[BaseModel], patience: float = 120) -> BaseModel:
    """Lo que conteste el primer modelo libre de OPENROUTER_MODELS. Si no contesta ninguno, RuntimeError con el motivo."""
    if not settings.OPENROUTER_API_KEY:
        raise RuntimeError("Falta OPENROUTER_API_KEY en el archivo .env.")
    asked = {"models": settings.OPENROUTER_MODELS, "provider": {"require_parameters": True}, "messages": [{"role": "user", "content": prompt}],
             "response_format": {"type": "json_schema", "json_schema": {"name": "respuesta", "strict": True, "schema": _strict(schema)}}}
    started, raw = time.monotonic(), b""
    with requests.post(API, headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"}, json=asked, stream=True, timeout=(10, patience)) as answer:
        for piece in answer.iter_content(None):
            raw += piece
            # Mientras piensa manda líneas en blanco: la espera de lectura no vencería nunca.
            if time.monotonic() - started > patience:
                raise RuntimeError("OpenRouter tardó demasiado.")
    body = json.loads(raw)
    if problem := body.get("error"):
        raise RuntimeError(f"OpenRouter no respondió: {(problem.get('metadata') or {}).get('raw') or problem.get('message')}")
    found = re.search(r"\{.*\}", body["choices"][0]["message"]["content"] or "", re.S)
    if not found:
        raise RuntimeError("OpenRouter devolvió una respuesta vacía.")
    logger.success("Listo: {} con '{}' en {:.0f} s.", task, body.get("model"), time.monotonic() - started)
    return schema.model_validate_json(found[0])

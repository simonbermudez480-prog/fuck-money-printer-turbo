"""
Motor centralizado de voz única e inteligencia conversacional para «El Cronista IA LIVE».
- Mantiene UNA sola voz neuronal fija (por defecto `es-CO-GonzaloNeural`), evitando cambios de timbre o acento entre turnos o reconexiones.
- Cerebro primario rápido con Cloudflare Workers AI (`llama-3.1-8b-instruct` / `llama-3.3-70b-instruct-fp8-fast`) y respaldo en Gemini Lite sin alterar la voz de salida.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

import requests
from requests.adapters import HTTPAdapter

from live_avatar.gemini_live_client import (
    AVATAR_SYSTEM_INSTRUCTION,
    _LocalAudioMonitor,
    _maybe_await,
    compute_pcm_rms,
)
from src.logger import logger


VOICE_PRESETS: list[str] = [
    "es-CO-GonzaloNeural",
    "es-MX-JorgeNeural",
    "es-AR-TomasNeural",
]

DEFAULT_UNIFIED_VOICE = "es-CO-GonzaloNeural"

_VALID_GESTURES = {"wave", "celebrate", "surprised", "thinking", "laugh", "dramatic", "salute"}

_BRAIN_JSON_SYSTEM = (
    AVATAR_SYSTEM_INSTRUCTION
    + """

FORMATO DE RESPUESTA OBLIGATORIO (responde SOLO un JSON válido, sin markdown ni explicaciones):
{
  "speech": "1 o 2 frases breves, energéticas y naturales en español latino (máximo 32 palabras) para decir en voz alta al público.",
  "gesture": "uno de: wave | celebrate | surprised | thinking | laugh | dramatic | salute",
  "headline": "título opcional muy corto (máx 4 palabras) si vas a destacar un dato histórico, o cadena vacía",
  "fact": "dato corto opcional (máx 18 palabras) si aportas un dato verificable, o cadena vacía"
}
"""
)


def _clean_for_tts(text: str) -> str:
    """Limpia emojis, asteriscos o acotaciones para que Edge-TTS lo pronuncie fluido."""
    cleaned = re.sub(r"\[[^\]]*\]", " ", text or "")
    cleaned = re.sub(r"[*_`~#<>]", " ", cleaned)
    # Quitar emojis fuera del plano BMP + pictogramas comunes
    cleaned = "".join(
        ch for ch in cleaned
        if ord(ch) <= 0xFFFF and not (0x2600 <= ord(ch) <= 0x27BF) and ord(ch) != 0xFE0F
    )
    return re.sub(r"\s+", " ", cleaned).strip()


def _parse_brain_json(raw_text) -> Optional[dict]:
    if not raw_text:
        return None
    try:
        if isinstance(raw_text, dict):
            data = raw_text
        else:
            text = str(raw_text).strip()
            m = re.search(r"\{.*\}", text, re.DOTALL)
            if not m:
                return None
            data = json.loads(m.group(0))
        if not isinstance(data, dict):
            return None
        speech = str(data.get("speech") or "").strip()
        if not speech:
            return None
        gesture = str(data.get("gesture") or "thinking").strip().lower()
        if gesture not in _VALID_GESTURES:
            gesture = "thinking"
        return {
            "speech": _clean_for_tts(speech)[:280],
            "gesture": gesture,
            "headline": str(data.get("headline") or "").strip()[:56],
            "fact": str(data.get("fact") or "").strip()[:180],
        }
    except Exception:
        return None


class UnifiedVoiceEngine:
    """
    Motor de voz única bloqueada + LLM rápido para transmisiones largas de TikTok LIVE.
    Misma interfaz operativa que GeminiLiveStreamer para integrarse directo en LiveHub.
    """

    def __init__(
        self,
        voice_name: Optional[str] = None,
        local_audio_monitor: bool = False,
        audio_output_device: Optional[int] = None,
        on_audio_chunk: Optional[Callable[[bytes, int, float], Awaitable | None]] = None,
        on_audio_clip: Optional[Callable[[bytes, str, float], Awaitable | None]] = None,
        on_transcript: Optional[Callable[[str, bool], Awaitable | None]] = None,
        on_tool_call: Optional[Callable[[str, dict], Awaitable | None]] = None,
        on_status: Optional[Callable[[bool, str], Awaitable | None]] = None,
    ):
        chosen = (voice_name or os.getenv("LIVE_TTS_VOICE") or DEFAULT_UNIFIED_VOICE).strip()
        self.voice_name = chosen if chosen in VOICE_PRESETS or "-" in chosen else DEFAULT_UNIFIED_VOICE
        self.sample_rate = 24000

        self.on_audio_chunk = on_audio_chunk
        self.on_audio_clip = on_audio_clip
        self.on_transcript = on_transcript
        self.on_tool_call = on_tool_call
        self.on_status = on_status

        self._cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self._cf_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        self._gemini_key = os.getenv("GEMINI_API_KEY", "").strip()

        self._http = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=4)
        self._http.mount("https://", adapter)
        self._http.mount("http://", adapter)

        self._muted = False
        self._closed = False
        self._running = False
        self._turn_lock = asyncio.Lock()
        self._monitor = _LocalAudioMonitor(self.sample_rate, audio_output_device) if local_audio_monitor else None
        if self._monitor:
            self._monitor.start()

    @property
    def is_connected(self) -> bool:
        return not self._closed

    @property
    def active_model(self) -> str:
        return f"Voz Única · {self.voice_name}"

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    def set_voice(self, voice_name: str) -> str:
        """Cambia explícitamente la voz centralizada (solo por acción manual del operador)."""
        clean = (voice_name or "").strip()
        if clean:
            self.voice_name = clean
        return self.voice_name

    def _call_cloudflare_brain(self, prompt_text: str) -> Optional[dict]:
        if not self._cf_account_id or not self._cf_token:
            return None
        headers = {"Authorization": f"Bearer {self._cf_token}"}
        models = (
            "@cf/meta/llama-3.1-8b-instruct",
            "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        )
        for model in models:
            url = f"https://api.cloudflare.com/client/v4/accounts/{self._cf_account_id}/ai/run/{model}"
            try:
                resp = self._http.post(
                    url,
                    headers=headers,
                    json={
                        "messages": [
                            {"role": "system", "content": _BRAIN_JSON_SYSTEM},
                            {"role": "user", "content": prompt_text},
                        ],
                        "max_tokens": 180,
                        "temperature": 0.65,
                    },
                    timeout=7,
                )
                if resp.status_code == 200:
                    raw = (resp.json().get("result") or {}).get("response", "")
                    parsed = _parse_brain_json(raw)
                    if parsed:
                        return parsed
                    # Si el modelo devolvió texto plano útil sin llaves JSON, limpiarlo y usarlo
                    if not isinstance(raw, dict):
                        plain = _clean_for_tts(str(raw))
                        if len(plain) >= 12 and not plain.startswith("{"):
                            return {"speech": plain[:240], "gesture": "thinking", "headline": "", "fact": ""}
            except Exception as e:
                logger.warning("Cloudflare brain ({}) falló: {}", model, e)
        return None

    def _call_gemini_lite_brain(self, prompt_text: str) -> Optional[dict]:
        if not self._gemini_key:
            return None
        try:
            from google import genai

            client = genai.Client(api_key=self._gemini_key)
            for model in ("gemini-2.5-flash-lite", "gemini-flash-lite-latest"):
                try:
                    resp = client.models.generate_content(
                        model=model,
                        contents=f"{_BRAIN_JSON_SYSTEM}\n\nINSTRUCCIÓN DEL SHOW:\n{prompt_text}",
                    )
                    raw = (getattr(resp, "text", None) or "").strip()
                    parsed = _parse_brain_json(raw)
                    if parsed:
                        return parsed
                    plain = _clean_for_tts(raw)
                    if len(plain) >= 12:
                        return {"speech": plain[:240], "gesture": "thinking", "headline": "", "fact": ""}
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def generate_reply_json(self, prompt_text: str) -> dict:
        """
        Genera la respuesta hablada y gesto usando LLM rápido.
        La voz TTS permanece invariable sin importar qué proveedor redactó el texto.
        """
        res = self._call_cloudflare_brain(prompt_text)
        if not res:
            res = self._call_gemini_lite_brain(prompt_text)
        if res:
            return res

        fallback = _clean_for_tts(prompt_text)
        return {
            "speech": fallback[:220] or "Seguimos en vivo con El Cronista IA. Participa ahora en el chat.",
            "gesture": "dramatic" if "REGALO" in prompt_text.upper() else "thinking",
            "headline": "",
            "fact": "",
        }

    async def _synthesize_edge_mp3(self, spoken_text: str) -> bytes:
        """Sintetiza MP3 directamente en memoria sin disco temporal ni subprocesos FFmpeg."""
        import edge_tts

        async def _stream_once() -> bytes:
            comm = edge_tts.Communicate(spoken_text, voice=self.voice_name, rate="+7%")
            buf = bytearray()
            async for chunk in comm.stream():
                if chunk.get("type") == "audio":
                    data = chunk.get("data")
                    if data:
                        buf.extend(data)
            return bytes(buf)

        last_err: Optional[Exception] = None
        for attempt in range(2):
            try:
                out = await asyncio.wait_for(_stream_once(), timeout=12.0)
                if out:
                    return out
            except Exception as e:
                last_err = e
                if attempt == 0 and not self._closed:
                    await asyncio.sleep(0.35)
        if last_err is not None:
            raise last_err
        return b""

    async def _synthesize_edge_pcm(self, spoken_text: str) -> bytes:
        import edge_tts

        with tempfile.TemporaryDirectory() as td:
            mp3_path = Path(td) / "turn.mp3"
            comm = edge_tts.Communicate(spoken_text, voice=self.voice_name, rate="+7%")
            await comm.save(str(mp3_path))
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(mp3_path),
                "-f",
                "s16le",
                "-acodec",
                "pcm_s16le",
                "-ar",
                str(self.sample_rate),
                "-ac",
                "1",
                "pipe:1",
            ]
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
            )
            return proc.stdout or b""

    async def connect_forever(self) -> None:
        self._running = True
        self._closed = False
        await _maybe_await(self.on_status, True, self.active_model)
        logger.success("Motor de Voz Única centralizada activo: {}", self.voice_name)
        while self._running and not self._closed:
            await asyncio.sleep(1.0)

    async def speak_prompt(self, prompt_text: str, timeout: float = 20.0) -> bool:
        if self._muted or self._closed:
            return False

        async with self._turn_lock:
            if self._muted or self._closed:
                return False
            reply = await asyncio.to_thread(self.generate_reply_json, prompt_text)
            spoken_text = _clean_for_tts(reply.get("speech") or "")
            if not spoken_text:
                return False

            gesture = reply.get("gesture") or "thinking"
            await _maybe_await(self.on_tool_call, "trigger_gesture", {"gesture": gesture, "reason": "turn"})
            if reply.get("headline") and reply.get("fact"):
                await _maybe_await(
                    self.on_tool_call,
                    "show_fact_banner",
                    {"headline": reply["headline"], "fact": reply["fact"]},
                )

            if self.on_audio_clip is not None and self._monitor is None:
                try:
                    mp3_bytes = await asyncio.wait_for(self._synthesize_edge_mp3(spoken_text), timeout=max(10.0, timeout))
                except Exception as e:
                    logger.warning("Error sintetizando clip MP3 ({}): {}: {}", self.voice_name, type(e).__name__, e)
                    return False

                if not mp3_bytes:
                    return False

                est_sec = max(1.0, min(18.0, len(mp3_bytes) / 6000.0))
                await _maybe_await(self.on_transcript, spoken_text, False)
                await _maybe_await(self.on_audio_clip, mp3_bytes, "audio/mpeg", est_sec)

                deadline = time.monotonic() + est_sec + 0.15
                while time.monotonic() < deadline:
                    if self._muted or self._closed:
                        break
                    await asyncio.sleep(0.2)

                await _maybe_await(self.on_transcript, "", True)
                return True

            try:
                pcm_all = await asyncio.wait_for(self._synthesize_edge_pcm(spoken_text), timeout=max(8.0, timeout))
            except Exception as e:
                logger.warning("Error sintetizando voz única ({}): {}: {}", self.voice_name, type(e).__name__, e)
                return False

            if not pcm_all:
                return False

            await _maybe_await(self.on_transcript, spoken_text, False)
            chunk_bytes = 3840  # ~80ms @ 24kHz mono 16-bit
            for off in range(0, len(pcm_all), chunk_bytes):
                if self._muted or self._closed:
                    break
                chunk = pcm_all[off : off + chunk_bytes]
                rms = compute_pcm_rms(chunk)
                if self._monitor:
                    self._monitor.enqueue(chunk)
                await _maybe_await(self.on_audio_chunk, chunk, self.sample_rate, rms)
                await asyncio.sleep(0.065)

            await _maybe_await(self.on_transcript, "", True)
            return True

    def close(self) -> None:
        self._closed = True
        self._running = False
        try:
            self._http.close()
        except Exception:
            pass
        if self._monitor:
            self._monitor.close()

"""
Servidor maestro FastAPI + WebSocket para «El Cronista IA · Directo Interactivo 9:16».
- Voz centralizada por defecto (`UnifiedVoiceEngine` con timbre único invariable) u opción `gemini_live`.
- Precarga asíncrona de rondas no repetitivas (Trivia, Mito o Verdad, Adivina el Personaje y Duelos).
- Auto-reconexión continua al chat de TikTok LIVE y señales vivas de bienvenida y Me Gusta.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import requests
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from live_avatar.avatar_assets import ensure_host_avatar
from live_avatar.chat_reader import TikTokChatListener
from live_avatar.gemini_live_client import GeminiLiveStreamer
from live_avatar.show_engine import AUTO_ROTATE_SEQUENCE, COVERS_DIR, ShowEngine, resolve_local_cover
from live_avatar.topic_generator import RoundQueueManager
from live_avatar.voice_engine import DEFAULT_UNIFIED_VOICE, UnifiedVoiceEngine, VOICE_PRESETS
from src.logger import logger


LIVE_DIR = Path(__file__).resolve().parent
ROOT_DIR = LIVE_DIR.parent
STATIC_DIR = LIVE_DIR / "static"
CACHE_DIR = LIVE_DIR / "cache"
SESSIONS_DIR = LIVE_DIR / "sessions"
MUSIC_DIR = ROOT_DIR / "assets" / "music"


class _ConnectionManager:
    def __init__(self):
        self.sockets: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.sockets.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.sockets.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        if not self.sockets:
            return
        dead: list[WebSocket] = []
        for ws in list(self.sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.sockets.discard(ws)


class TikTokConnectRequest(BaseModel):
    username: str


class ModeRequest(BaseModel):
    mode: str


class GoalRequest(BaseModel):
    label: str
    target: int = 100
    reset_current: bool = False


class MuteRequest(BaseModel):
    muted: bool


class PauseRequest(BaseModel):
    paused: bool


class MusicRequest(BaseModel):
    volume: float


class VoiceRequest(BaseModel):
    voice: str


class AutoRotateRequest(BaseModel):
    enabled: bool


class PerfRequest(BaseModel):
    low_power_mode: bool


class SimCommentRequest(BaseModel):
    username: str = "Carlos24"
    text: str


class SimGiftRequest(BaseModel):
    username: str = "MarianaG"
    gift_name: str = "Rosa"
    count: int = 1
    diamonds: int = 1


class SimJoinRequest(BaseModel):
    username: str = "Valeria"
    viewer_count: int = 0


class SimLikeRequest(BaseModel):
    username: str = "el chat"
    count: int = 30


class SimPromptRequest(BaseModel):
    prompt: str


class OracleRequest(BaseModel):
    username: str = "espectador"
    topic: str


class LiveHub:
    """Coordina ShowEngine, el motor de voz única, RoundQueueManager y TikTokChatListener."""

    def __init__(
        self,
        enable_ai: bool = True,
        tiktok_username: str = "",
        local_audio: bool = False,
        auto_timers: bool = True,
        voice_name: Optional[str] = None,
        voice_mode: Optional[str] = None,
        round_manager: Optional[RoundQueueManager] = None,
    ):
        self.enable_ai = enable_ai
        self.initial_tiktok = tiktok_username.lstrip("@").strip()
        self.auto_timers = auto_timers

        mode_val = (voice_mode or os.getenv("LIVE_VOICE_MODE") or "unified").strip().lower()
        if mode_val not in ("unified", "gemini_live"):
            mode_val = "unified"
        self.voice_mode = mode_val
        chosen_voice = (voice_name or (DEFAULT_UNIFIED_VOICE if mode_val == "unified" else "Charon")).strip()

        ensure_host_avatar()
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

        self.round_manager = round_manager or RoundQueueManager(allow_ai=enable_ai)
        self.engine = ShowEngine(
            round_manager=self.round_manager,
            auto_rotate=True,
            voice_name=chosen_voice,
            voice_mode=mode_val,
        )
        self.stage_ws = _ConnectionManager()
        self.control_ws = _ConnectionManager()

        self.speech_queue: asyncio.PriorityQueue[tuple[int, float, str, str]] = asyncio.PriorityQueue()
        self.last_interaction_ts: float = time.time()
        self.last_watchdog_ts: float = time.time()
        self._tasks: list[asyncio.Task] = []
        self._tiktok_listener: Optional[TikTokChatListener] = None
        self._tiktok_task: Optional[asyncio.Task] = None
        self._tiktok_wanted: bool = False
        self._last_broadcast_ts: float = 0.0
        self._broadcast_pending: bool = False
        self._running = False

        if self.voice_mode == "gemini_live":
            self.streamer = GeminiLiveStreamer(
                voice_name=chosen_voice,
                local_audio_monitor=local_audio,
                on_audio_chunk=self._on_ai_audio_chunk,
                on_transcript=self._on_ai_transcript,
                on_tool_call=self._on_ai_tool_call,
                on_status=self._on_ai_status,
            )
        else:
            self.streamer = UnifiedVoiceEngine(
                voice_name=chosen_voice,
                local_audio_monitor=local_audio,
                on_audio_chunk=self._on_ai_audio_chunk,
                on_audio_clip=self._on_ai_audio_clip,
                on_transcript=self._on_ai_transcript,
                on_tool_call=self._on_ai_tool_call,
                on_status=self._on_ai_status,
            )

    async def broadcast_state(self) -> None:
        self._last_broadcast_ts = time.monotonic()
        msg = {"type": "state", "data": self.engine.public_state()}
        await self.stage_ws.broadcast(msg)
        await self.control_ws.broadcast(msg)

    def _schedule_state_broadcast(self, min_interval: float = 0.6) -> None:
        if not self._running or self._broadcast_pending:
            return
        if not self.stage_ws.sockets and not self.control_ws.sockets:
            return
        elapsed = time.monotonic() - self._last_broadcast_ts
        delay = max(0.0, min_interval - elapsed)
        self._broadcast_pending = True

        async def _flush():
            try:
                if delay > 0:
                    await asyncio.sleep(delay)
                if self._running:
                    await self.broadcast_state()
            finally:
                self._broadcast_pending = False

        asyncio.create_task(_flush())

    async def _on_ai_audio_chunk(self, pcm_bytes: bytes, sample_rate: int, rms: float) -> None:
        b64 = base64.b64encode(pcm_bytes).decode("ascii")
        await self.stage_ws.broadcast(
            {
                "type": "audio_chunk",
                "pcm_b64": b64,
                "sample_rate": sample_rate,
                "rms": rms,
            }
        )

    async def _on_ai_audio_clip(self, audio_bytes: bytes, mime: str, duration_sec: float) -> None:
        b64 = base64.b64encode(audio_bytes).decode("ascii")
        await self.stage_ws.broadcast(
            {
                "type": "audio_clip",
                "audio_b64": b64,
                "mime": mime,
                "duration": round(duration_sec, 2),
            }
        )

    async def _on_ai_transcript(self, text: str, is_final: bool) -> None:
        await self.stage_ws.broadcast(
            {
                "type": "transcript",
                "text": text,
                "final": is_final,
            }
        )

    async def _on_ai_tool_call(self, name: str, args: dict) -> None:
        if name == "trigger_gesture":
            gesture = str(args.get("gesture") or "thinking")
            self.engine.current_gesture = gesture
            await self.stage_ws.broadcast(
                {"type": "gesture", "gesture": gesture, "reason": str(args.get("reason") or "")}
            )
        elif name == "show_fact_banner":
            headline = str(args.get("headline") or "").strip()[:56]
            fact = str(args.get("fact") or "").strip()[:180]
            if fact:
                self.engine.fact_banner = {"headline": headline or "Dato histórico", "fact": fact}
                await self.broadcast_state()

    async def _on_ai_status(self, connected: bool, model_name: str) -> None:
        self.engine.ai_connected = connected
        self.engine.ai_model = model_name or ""
        await self.broadcast_state()

    async def enqueue_speech(self, priority: int, prompt: str, tag: str = "speech") -> None:
        if not prompt or self.engine.ai_muted or self.engine.ai_paused:
            return
        if priority >= 2 and self.speech_queue.qsize() >= 3:
            return
        await self.speech_queue.put((priority, time.time(), tag, prompt))

    async def start(self) -> None:
        self._running = True
        if self.enable_ai:
            self._tasks.append(asyncio.create_task(self.streamer.connect_forever(), name="voice-engine"))
            self._tasks.append(asyncio.create_task(self._round_preloader_loop(), name="round-preloader"))
        self._tasks.append(asyncio.create_task(self._consumer_loop(), name="speech-consumer"))
        if self.auto_timers:
            self._tasks.append(asyncio.create_task(self._round_timer_loop(), name="round-timer"))
            self._tasks.append(asyncio.create_task(self._watchdog_loop(), name="idle-watchdog"))

        if self.initial_tiktok:
            await self.connect_tiktok(self.initial_tiktok)

        if self.enable_ai and self.engine.active_trivia:
            q = self.engine.active_trivia
            opts = ", ".join(f"{k}: {v}" for k, v in q["options"].items())
            await self.enqueue_speech(
                2,
                f"Da la bienvenida enérgica al directo interactivo con El Cronista y lanza la primera trivia: {q['question']} Opciones: {opts}.",
                tag="welcome",
            )

    async def stop(self) -> None:
        self._running = False
        await self.disconnect_tiktok()
        self.streamer.close()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        self._tasks.clear()
        try:
            self.engine.save_session_log(SESSIONS_DIR)
        except Exception as e:
            logger.warning("No se pudo guardar telemetry de sesión: {}", e)

    async def _round_preloader_loop(self) -> None:
        """Pregenera rondas nuevas de IA + imágenes de Wikipedia sin bloquear el show."""
        idx = 0
        await asyncio.sleep(4.0)
        while self._running:
            try:
                mode = AUTO_ROTATE_SEQUENCE[idx % len(AUTO_ROTATE_SEQUENCE)]
                idx += 1
                did_load = await asyncio.to_thread(self.round_manager.refill_once, mode, resolve_local_cover)
                await asyncio.sleep(20.0 if did_load else 30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Error precargando ronda '{}': {}", mode if "mode" in locals() else "", e)
                await asyncio.sleep(20.0)

    async def _consumer_loop(self) -> None:
        while self._running:
            try:
                priority, ts, tag, prompt = await self.speech_queue.get()
                try:
                    if priority > 0 and (time.time() - ts) > 22.0:
                        continue
                    if self.engine.ai_muted or self.engine.ai_paused:
                        continue
                    self.last_interaction_ts = time.time()
                    if self.enable_ai:
                        await self.streamer.speak_prompt(prompt, timeout=22.0)
                        await asyncio.sleep(0.4)
                finally:
                    self.speech_queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Error en speech-consumer ({}): {}", tag if "tag" in locals() else "", e)
                await asyncio.sleep(0.5)

    async def _round_timer_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(1.0)
                if not self._running:
                    break
                elapsed = time.time() - self.engine.round_started_at
                mode = self.engine.mode
                next_mode = None if self.engine.auto_rotate else mode

                if mode == "trivia" and self.engine.active_trivia:
                    q = self.engine.active_trivia
                    if not q["revealed"] and elapsed >= self.engine.round_duration:
                        res = self.engine.finish_trivia_round()
                        await self.stage_ws.broadcast({"type": "sfx", "sound": "reveal"})
                        await self.broadcast_state()
                        if res:
                            await self.enqueue_speech(1, res["prompt"], tag="reveal")
                    elif q["revealed"] and elapsed >= (self.engine.round_duration + 9.0):
                        nxt = self.engine.start_next_round(mode=next_mode)
                        await self.broadcast_state()
                        await self.enqueue_speech(2, nxt["prompt"], tag="next_round")

                elif mode == "myth" and self.engine.active_myth:
                    m = self.engine.active_myth
                    if not m["revealed"] and elapsed >= self.engine.round_duration:
                        res = self.engine.finish_myth_round()
                        await self.stage_ws.broadcast({"type": "sfx", "sound": "reveal"})
                        await self.broadcast_state()
                        if res:
                            await self.enqueue_speech(1, res["prompt"], tag="reveal_myth")
                    elif m["revealed"] and elapsed >= (self.engine.round_duration + 9.0):
                        nxt = self.engine.start_next_round(mode=next_mode)
                        await self.broadcast_state()
                        await self.enqueue_speech(2, nxt["prompt"], tag="next_round")

                elif mode == "guess" and self.engine.active_guess:
                    g = self.engine.active_guess
                    if not g["revealed"]:
                        if elapsed >= 11.0 and g["clue_stage"] == 1:
                            clue = self.engine.advance_guess_clue()
                            await self.stage_ws.broadcast({"type": "sfx", "sound": "oracle"})
                            await self.broadcast_state()
                            if clue:
                                await self.enqueue_speech(1, clue["prompt"], tag="clue_2")
                        elif elapsed >= 22.0 and g["clue_stage"] == 2:
                            clue = self.engine.advance_guess_clue()
                            await self.stage_ws.broadcast({"type": "sfx", "sound": "oracle"})
                            await self.broadcast_state()
                            if clue:
                                await self.enqueue_speech(1, clue["prompt"], tag="clue_3")
                        elif elapsed >= self.engine.round_duration:
                            res = self.engine.finish_guess_round()
                            await self.stage_ws.broadcast({"type": "sfx", "sound": "reveal"})
                            await self.broadcast_state()
                            if res:
                                await self.enqueue_speech(1, res["prompt"], tag="reveal_guess")
                    elif g["revealed"] and elapsed >= (self.engine.round_duration + 9.0):
                        nxt = self.engine.start_next_round(mode=next_mode)
                        await self.broadcast_state()
                        await self.enqueue_speech(2, nxt["prompt"], tag="next_round")

                elif mode == "duel" and elapsed >= self.engine.round_duration:
                    d = self.engine.active_duel or {}
                    win_side = d.get("side_a", "1") if d.get("votes_a", 0) >= d.get("votes_b", 0) else d.get("side_b", "2")
                    nxt = self.engine.start_next_round(mode=next_mode)
                    await self.broadcast_state()
                    await self.enqueue_speech(2, f"En el duelo anterior ganó {win_side}. {nxt['prompt']}", tag="next_duel")

                elif mode == "oracle" and elapsed >= self.engine.round_duration:
                    nxt = self.engine.start_next_round(mode=next_mode)
                    await self.broadcast_state()
                    await self.enqueue_speech(2, nxt["prompt"], tag="back_to_rotation")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Error en round-timer: {}", e)

    async def _watchdog_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(3.0)
                now = time.time()
                if self.engine.ai_muted or self.engine.ai_paused:
                    continue
                if (now - self.last_interaction_ts) >= 20.0 and (now - self.last_watchdog_ts) >= 20.0:
                    self.last_watchdog_ts = now
                    m = self.engine.mode
                    if m == "duel" and self.engine.active_duel:
                        d = self.engine.active_duel
                        prompt = (
                            f"El duelo entre {d['side_a']} y {d['side_b']} sigue abierto. "
                            f"Anima al chat en una frase ágil a votar 1 o 2 y recuerda que una Rosa suma x10."
                        )
                    elif m == "myth" and self.engine.active_myth:
                        prompt = (
                            f"El reto de Mito o Verdad está en juego: «{self.engine.active_myth['statement']}». "
                            f"Pide comentar SÍ o NO rápido en el chat."
                        )
                    elif m == "guess" and self.engine.active_guess and not self.engine.active_guess["revealed"]:
                        prompt = "Anima al chat en una frase corta a escribir quién es el personaje secreto según las pistas."
                    elif self.engine.active_trivia:
                        q = self.engine.active_trivia
                        prompt = (
                            f"Recuerda en una frase dinámica la trivia: {q['question']} "
                            f"Comenten A, B o C, o pidan cualquier personaje con !tema."
                        )
                    else:
                        prompt = "Invita al chat a proponer un personaje o evento histórico con !tema."
                    await self.enqueue_speech(3, prompt, tag="watchdog")
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Error en idle-watchdog: {}", e)

    async def resolve_oracle_topic(self, username: str, topic: str) -> dict:
        clean_topic = re.sub(r"\s+", " ", topic).strip()[:90]

        def _fetch_sync() -> tuple[str, Optional[str]]:
            summary = ""
            img_local_url: Optional[str] = None
            try:
                from src.wiki_media import fetch_wikipedia_article_images, fetch_wikipedia_context

                ctx = fetch_wikipedia_context(clean_topic, max_chars=260)
                if ctx:
                    summary = re.sub(r"^\[[A-Z]{2}\s+Wikipedia\s+—\s+[^\]]+\]:\s*", "", ctx).strip()
                imgs = fetch_wikipedia_article_images([clean_topic], target_width=640)
                if imgs:
                    img_url = imgs[0].get("url")
                    if img_url:
                        digest = hashlib.sha1(img_url.encode("utf-8")).hexdigest()[:12]
                        ext = ".png" if img_url.lower().endswith(".png") else ".jpg"
                        dst = CACHE_DIR / f"oracle_{digest}{ext}"
                        if not dst.exists():
                            r = requests.get(img_url, timeout=8, headers={"User-Agent": "VideosEducativosLive/2.0"})
                            if r.status_code == 200 and len(r.content) > 1024:
                                dst.write_bytes(r.content)
                        if dst.exists():
                            img_local_url = f"/covers/{dst.name}"
            except Exception as e:
                logger.warning("Oráculo Wikipedia falló para '{}': {}", clean_topic, e)

            if not summary:
                summary = f"Archivo histórico consultado por @{username} sobre «{clean_topic}»."
            return summary[:220], img_local_url

        summary, img_local_url = await asyncio.to_thread(_fetch_sync)
        res = self.engine.set_oracle_result(username, clean_topic, summary, img_local_url)
        await self.stage_ws.broadcast({"type": "sfx", "sound": "oracle"})
        await self.broadcast_state()
        await self.enqueue_speech(1, res["prompt"], tag="oracle")
        return res

    async def process_comment_event(self, username: str, text: str) -> dict:
        res = self.engine.handle_comment(username, text)
        action = res.get("action")
        if action == "oracle_request":
            asyncio.create_task(self.resolve_oracle_topic(username, res["topic"]))
            await self.broadcast_state()
            return res
        if action == "guess_solved":
            self.last_interaction_ts = time.time()
            # Acortar espera tras acierto para pasar rápido al siguiente tema
            self.engine.round_started_at = time.time() - self.engine.round_duration
            self.engine.current_gesture = "celebrate"
            await self.stage_ws.broadcast({"type": "sfx", "sound": "reveal"})
            await self.stage_ws.broadcast({"type": "gesture", "gesture": "celebrate", "reason": "acierto"})
            await self.enqueue_speech(0, res["prompt"], tag="guess_solved")
        elif action == "chat_for_ai":
            self.last_interaction_ts = time.time()
            await self.enqueue_speech(2, res["prompt"], tag="chat")
        elif action == "vote_recorded" and res.get("first_winner"):
            await self.stage_ws.broadcast({"type": "sfx", "sound": "vote"})
        await self.broadcast_state()
        return res

    async def process_gift_event(self, username: str, gift_name: str, count: int, diamonds: int) -> dict:
        res = self.engine.handle_gift(username, gift_name, count, diamonds)
        self.last_interaction_ts = time.time()
        self.engine.current_gesture = "celebrate"
        await self.stage_ws.broadcast({"type": "gift_alert", "data": res["alert"]})
        await self.stage_ws.broadcast({"type": "sfx", "sound": "gift_epic" if diamonds >= 10 else "gift_small"})
        await self.broadcast_state()
        await self.enqueue_speech(0, res["prompt"], tag="gift")
        return res

    async def process_join_event(self, username: str, viewer_count: int = 0) -> dict:
        res = self.engine.record_join(username, viewer_count)
        await self.stage_ws.broadcast({"type": "join_banner", "username": res["username"]})
        self._schedule_state_broadcast(0.6)
        if res.get("should_welcome") and res.get("prompt"):
            await self.enqueue_speech(2, res["prompt"], tag="welcome_user")
        return res

    async def process_like_event(self, username: str, count: int, total: int = 0) -> dict:
        res = self.engine.record_like(count=count, total=total, username=username)
        await self.stage_ws.broadcast({"type": "like_burst", "count": min(6, max(2, int(count or 1)))})
        self._schedule_state_broadcast(0.6)
        if res.get("like_milestone_hit") and res.get("prompt"):
            await self.enqueue_speech(1, res["prompt"], tag="like_milestone")
        return res

    async def connect_tiktok(self, username: str) -> dict:
        clean = username.strip().lstrip("@")
        if not clean:
            raise HTTPException(status_code=400, detail="Usuario de TikTok inválido.")
        await self.disconnect_tiktok()
        self._tiktok_wanted = True
        self.engine.tiktok_username = clean
        self.engine.tiktok_connected = False
        self.engine.tiktok_status = "waiting"

        last_greet_ts = 0.0
        backoff = 15.0

        async def _on_conn(_info: dict):
            nonlocal last_greet_ts, backoff
            backoff = 15.0
            self.engine.tiktok_connected = True
            self.engine.tiktok_status = "connected"
            logger.success("Conectado a TikTok LIVE @{}", clean)
            await self.broadcast_state()
            now = time.time()
            if (now - last_greet_ts) >= 90.0:
                last_greet_ts = now
                await self.enqueue_speech(1, f"¡Chat de TikTok conectado en @{clean}! Saluda breve en una frase.", tag="tt_conn")

        async def _on_disc(_info: dict):
            self.engine.tiktok_connected = False
            self.engine.tiktok_status = "waiting" if self._tiktok_wanted else "disconnected"
            await self.broadcast_state()

        async def _on_comm(payload: dict):
            await self.process_comment_event(payload["username"], payload["text"])

        async def _on_gift(payload: dict):
            await self.process_gift_event(payload["username"], payload["gift_name"], payload["count"], payload["diamonds"])

        async def _on_like(payload: dict):
            await self.process_like_event(payload.get("username", "el chat"), payload.get("count", 1), payload.get("total", 0))

        async def _on_join(payload: dict):
            await self.process_join_event(payload.get("username", "espectador"), payload.get("viewer_count", 0))

        async def _reconnect_loop():
            nonlocal backoff
            while self._running and self._tiktok_wanted:
                listener = TikTokChatListener(
                    clean,
                    on_connect=_on_conn,
                    on_comment=_on_comm,
                    on_gift=_on_gift,
                    on_like=_on_like,
                    on_join=_on_join,
                    on_disconnect=_on_disc,
                )
                self._tiktok_listener = listener
                try:
                    await listener.start()
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    logger.warning("TikTok LIVE (@{}) esperando / reconexión en {}s: {}", clean, int(backoff), e)
                finally:
                    try:
                        await listener.stop()
                    except Exception:
                        pass
                    if self._tiktok_listener is listener:
                        self._tiktok_listener = None

                self.engine.tiktok_connected = False
                self.engine.tiktok_status = "waiting" if self._tiktok_wanted else "disconnected"
                await self.broadcast_state()
                if not self._running or not self._tiktok_wanted:
                    break
                wait_sec = backoff
                backoff = min(35.0, backoff + 5.0)
                await asyncio.sleep(wait_sec)

        self._tiktok_task = asyncio.create_task(_reconnect_loop(), name=f"tiktok-{clean}")
        await self.broadcast_state()
        return {"connecting": clean, "status": "waiting"}

    async def disconnect_tiktok(self) -> None:
        self._tiktok_wanted = False
        if self._tiktok_listener is not None:
            try:
                await self._tiktok_listener.stop()
            except Exception:
                pass
            self._tiktok_listener = None
        if self._tiktok_task is not None:
            self._tiktok_task.cancel()
            try:
                await self._tiktok_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
            self._tiktok_task = None
        self.engine.tiktok_connected = False
        self.engine.tiktok_status = "disconnected"


def create_live_app(
    enable_ai: bool = True,
    tiktok_username: str = "",
    local_audio: bool = False,
    auto_timers: bool = True,
    voice_name: Optional[str] = None,
    voice_mode: Optional[str] = None,
    round_manager: Optional[RoundQueueManager] = None,
) -> FastAPI:
    hub = LiveHub(
        enable_ai=enable_ai,
        tiktok_username=tiktok_username,
        local_audio=local_audio,
        auto_timers=auto_timers,
        voice_name=voice_name,
        voice_mode=voice_mode,
        round_manager=round_manager,
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        await hub.start()
        try:
            yield
        finally:
            await hub.stop()

    api = FastAPI(title="El Cronista IA · Live Studio", lifespan=_lifespan)
    api.state.hub = hub

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    api.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @api.get("/")
    async def root_redirect():
        return RedirectResponse(url="/control")

    @api.get("/stage")
    async def stage_page():
        return FileResponse(STATIC_DIR / "stage.html")

    @api.get("/control")
    async def control_page():
        return FileResponse(STATIC_DIR / "control.html")

    @api.get("/assets/music/{filename}")
    async def music_file(filename: str):
        safe = Path(filename).name
        target = MUSIC_DIR / safe
        if not target.exists():
            raise HTTPException(status_code=404, detail="Pista no encontrada")
        return FileResponse(target, media_type="audio/wav")

    @api.get("/covers/{filename}")
    async def cover_file(filename: str):
        safe = Path(filename).name
        for folder in (CACHE_DIR, COVERS_DIR):
            target = folder / safe
            if target.exists() and target.is_file():
                return FileResponse(target)
        raise HTTPException(status_code=404, detail="Portada no encontrada")

    @api.get("/api/state")
    async def get_state():
        return hub.engine.public_state()

    @api.post("/api/tiktok/connect")
    async def api_tiktok_connect(req: TikTokConnectRequest):
        return await hub.connect_tiktok(req.username)

    @api.post("/api/tiktok/disconnect")
    async def api_tiktok_disconnect():
        await hub.disconnect_tiktok()
        await hub.broadcast_state()
        return {"disconnected": True}

    @api.post("/api/mode")
    async def api_mode(req: ModeRequest):
        res = hub.engine.start_next_round(mode=req.mode)
        await hub.broadcast_state()
        if res.get("prompt"):
            await hub.enqueue_speech(1, res["prompt"], tag="mode_switch")
        return hub.engine.public_state()

    @api.post("/api/round/next")
    async def api_round_next():
        chosen = None if hub.engine.auto_rotate else hub.engine.mode
        res = hub.engine.start_next_round(mode=chosen)
        await hub.broadcast_state()
        if res.get("prompt"):
            await hub.enqueue_speech(1, res["prompt"], tag="next_round")
        return hub.engine.public_state()

    @api.post("/api/round/reveal")
    async def api_round_reveal():
        res = hub.engine.finish_active_round()
        await hub.stage_ws.broadcast({"type": "sfx", "sound": "reveal"})
        await hub.broadcast_state()
        if res and res.get("prompt"):
            await hub.enqueue_speech(1, res["prompt"], tag="reveal")
        return hub.engine.public_state()

    @api.post("/api/goal")
    async def api_goal(req: GoalRequest):
        hub.engine.gift_goal["label"] = req.label.strip()[:60] or "Meta de Regalos"
        hub.engine.gift_goal["target"] = max(1, int(req.target))
        if req.reset_current:
            hub.engine.gift_goal["current"] = 0
        await hub.broadcast_state()
        return hub.engine.public_state()

    @api.post("/api/control/mute")
    async def api_mute(req: MuteRequest):
        hub.engine.ai_muted = bool(req.muted)
        hub.streamer.set_muted(hub.engine.ai_muted)
        if hub.engine.ai_muted:
            await hub.stage_ws.broadcast({"type": "clear_audio"})
        await hub.broadcast_state()
        return {"ai_muted": hub.engine.ai_muted}

    @api.post("/api/control/pause")
    async def api_pause(req: PauseRequest):
        hub.engine.ai_paused = bool(req.paused)
        await hub.broadcast_state()
        return {"ai_paused": hub.engine.ai_paused}

    @api.post("/api/control/music")
    async def api_music(req: MusicRequest):
        hub.engine.music_volume = max(0.0, min(1.0, float(req.volume)))
        await hub.broadcast_state()
        return {"music_volume": hub.engine.music_volume}

    @api.post("/api/control/voice")
    async def api_voice(req: VoiceRequest):
        chosen = req.voice.strip()
        if not chosen:
            raise HTTPException(status_code=400, detail="Voz inválida")
        if hasattr(hub.streamer, "set_voice"):
            hub.streamer.set_voice(chosen)
        else:
            hub.streamer.voice_name = chosen
        hub.engine.voice_name = chosen
        hub.engine.ai_model = getattr(hub.streamer, "active_model", "") or f"Voz · {chosen}"
        await hub.broadcast_state()
        return {"voice_name": chosen, "presets": VOICE_PRESETS}

    @api.post("/api/control/autorotate")
    async def api_autorotate(req: AutoRotateRequest):
        hub.engine.auto_rotate = bool(req.enabled)
        await hub.broadcast_state()
        return {"auto_rotate": hub.engine.auto_rotate}

    @api.post("/api/control/perf")
    async def api_perf(req: PerfRequest):
        hub.engine.low_power_mode = bool(req.low_power_mode)
        await hub.broadcast_state()
        return {"low_power_mode": hub.engine.low_power_mode}

    @api.post("/api/simulate/comment")
    async def api_sim_comment(req: SimCommentRequest):
        return await hub.process_comment_event(req.username, req.text)

    @api.post("/api/simulate/gift")
    async def api_sim_gift(req: SimGiftRequest):
        return await hub.process_gift_event(req.username, req.gift_name, req.count, req.diamonds)

    @api.post("/api/simulate/join")
    async def api_sim_join(req: SimJoinRequest):
        return await hub.process_join_event(req.username, req.viewer_count)

    @api.post("/api/simulate/like")
    async def api_sim_like(req: SimLikeRequest):
        return await hub.process_like_event(req.username, req.count, total=0)

    @api.post("/api/simulate/prompt")
    async def api_sim_prompt(req: SimPromptRequest):
        clean = req.prompt.strip()[:300]
        if clean:
            await hub.enqueue_speech(0, clean, tag="manual")
        return {"queued": bool(clean)}

    @api.post("/api/oracle/request")
    async def api_oracle_request(req: OracleRequest):
        return await hub.resolve_oracle_topic(req.username, req.topic)

    @api.post("/api/session/save")
    async def api_save_session():
        p = hub.engine.save_session_log(SESSIONS_DIR)
        return {"saved": str(p)}

    async def _ws_handler(ws: WebSocket, mgr: _ConnectionManager):
        await mgr.connect(ws)
        try:
            await ws.send_json({"type": "state", "data": hub.engine.public_state()})
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            mgr.disconnect(ws)
        except Exception:
            mgr.disconnect(ws)

    @api.websocket("/ws/stage")
    async def ws_stage(ws: WebSocket):
        await _ws_handler(ws, hub.stage_ws)

    @api.websocket("/ws/control")
    async def ws_control(ws: WebSocket):
        await _ws_handler(ws, hub.control_ws)

    return api


app = create_live_app(
    enable_ai=os.getenv("LIVE_DISABLE_AI", "").lower() not in ("1", "true"),
    tiktok_username=os.getenv("TIKTOK_LIVE_USERNAME", ""),
)

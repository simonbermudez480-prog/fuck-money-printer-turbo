"""
Motor del show interactivo «El Cronista IA · Directo Interactivo 9:16».
Soporta 5 dinámicas rotativas para evitar repetición y maximizar interacción real:
  1) Trivia A/B/C (`trivia`)
  2) Mito o Verdad SÍ/NO (`myth`)
  3) Adivina el Personaje con 3 pistas y revelado progresivo (`guess`)
  4) Duelo Histórico 1 vs 2 con boost por regalos (`duel`)
  5) Oráculo Histórico por pedido directo `!tema <personaje>` (`oracle`)
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Optional

from live_avatar.moderation import UserRateLimiter, sanitize_user_text
from live_avatar.topic_generator import DUEL_BANK, GUESS_BANK, MYTH_BANK, RoundQueueManager, TRIVIA_BANK


ROOT_DIR = Path(__file__).resolve().parent.parent
STORIES_JSON = ROOT_DIR / "web_hub" / "src" / "data" / "stories.json"
COVERS_DIR = ROOT_DIR / "web_hub" / "public" / "covers"

AUTO_ROTATE_SEQUENCE = ("trivia", "myth", "guess", "duel")


def _norm_answer(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9\s]", " ", plain).strip()


def _load_story_covers() -> list[dict]:
    items: list[dict] = []
    if not STORIES_JSON.exists():
        return items
    try:
        raw = json.loads(STORIES_JSON.read_text(encoding="utf-8"))
        for st in raw:
            slug = str(st.get("slug") or "")
            cover_path = COVERS_DIR / f"{slug}.jpg"
            items.append({
                "slug": slug,
                "title": st.get("title", ""),
                "description": st.get("description", ""),
                "closing_question": st.get("closing_question", ""),
                "cover_url": f"/covers/{slug}.jpg" if cover_path.exists() else None,
            })
    except Exception:
        pass
    return items


def resolve_local_cover(hint: str = "", query: str = "") -> Optional[str]:
    """Busca una portada local existente que coincida con un tema específico."""
    if not COVERS_DIR.exists():
        return None
    files = sorted(COVERS_DIR.glob("*.jpg"))
    if not files:
        return None
    for needle in (hint, query):
        token = re.sub(r"[^a-z0-9]+", "-", (needle or "").lower()).strip("-")
        if not token:
            continue
        for f in files:
            if token in f.stem.lower():
                return f"/covers/{f.name}"

    generic = {"batalla", "historia", "guerra", "imperio", "siglo", "gran", "reino", "mundo"}
    words = [w.lower() for w in re.findall(r"[a-zA-ZáéíóúñÁÉÍÓÚÑ]{5,}", f"{hint} {query}")]
    for w in words:
        if w in generic:
            continue
        norm = re.sub(
            r"[^a-z0-9]",
            "",
            w.replace("á", "a").replace("é", "e").replace("í", "i").replace("ó", "o").replace("ú", "u").replace("ñ", "n"),
        )
        if not norm:
            continue
        for f in files:
            if norm in f.stem.lower().replace("-", ""):
                return f"/covers/{f.name}"
    return None


class ShowEngine:
    """Estado central del espectáculo interactivo en vivo."""

    def __init__(
        self,
        round_manager: Optional[RoundQueueManager] = None,
        auto_rotate: bool = True,
        voice_name: str = "es-CO-GonzaloNeural",
        voice_mode: str = "unified",
    ):
        self.stories = _load_story_covers()
        self.round_manager = round_manager or RoundQueueManager(allow_ai=False)
        self.rate_limiter = UserRateLimiter(cooldown_seconds=7.0)

        self.auto_rotate: bool = auto_rotate
        self.voice_name: str = voice_name
        self.voice_mode: str = voice_mode
        self._rotate_idx: int = 0

        self.mode: str = "trivia"  # "trivia" | "myth" | "guess" | "duel" | "oracle"
        self.round_id: int = 0

        self.active_trivia: Optional[dict] = None
        self.active_myth: Optional[dict] = None
        self.active_guess: Optional[dict] = None
        self.active_duel: Optional[dict] = None
        self.active_oracle: Optional[dict] = None
        self.card_image_url: Optional[str] = None
        self.fact_banner: Optional[dict] = None

        self.round_started_at: float = time.time()
        self.round_duration: float = 35.0

        self.gift_goal: dict = {
            "label": "Especial: El Secreto Prohibido",
            "current": 0,
            "target": 100,
            "completed_count": 0,
        }
        self.top_gifters: dict[str, int] = {}
        self.top_players: dict[str, int] = {}
        self.user_streaks: dict[str, int] = {}
        self.last_vote_by_user: dict[str, tuple[str, str]] = {}

        self.stats: dict = {
            "viewers": 0,
            "likes": 0,
            "comments": 0,
            "gifts_count": 0,
            "total_diamonds": 0,
            "estimated_usd": 0.0,
            "started_at": datetime.now().isoformat(timespec="seconds"),
        }
        self.recent_chat: list[dict] = []
        self.last_join: Optional[dict] = None
        self._last_join_shout_ts: float = 0.0
        self._next_like_milestone: int = 25
        self.blocked_count: int = 0

        self.tiktok_username: str = ""
        self.tiktok_connected: bool = False
        self.tiktok_status: str = "disconnected"  # "disconnected" | "waiting" | "connected"
        self.ai_connected: bool = False
        self.ai_model: str = ""
        self.ai_muted: bool = False
        self.ai_paused: bool = False
        self.low_power_mode: bool = False
        self.music_volume: float = 0.22
        self.current_gesture: str = "thinking"

        self.start_next_round(mode="trivia")

    def next_auto_mode(self) -> str:
        self._rotate_idx = (self._rotate_idx + 1) % len(AUTO_ROTATE_SEQUENCE)
        return AUTO_ROTATE_SEQUENCE[self._rotate_idx]

    def start_next_round(self, mode: Optional[str] = None) -> dict:
        chosen = mode or (self.next_auto_mode() if self.auto_rotate else self.mode)
        if chosen not in ("trivia", "myth", "guess", "duel"):
            chosen = "trivia"
        if chosen in AUTO_ROTATE_SEQUENCE:
            self._rotate_idx = AUTO_ROTATE_SEQUENCE.index(chosen)

        self.mode = chosen
        self.round_id += 1
        self.round_started_at = time.time()
        self.fact_banner = None

        picked = self.round_manager.next_round(chosen, resolve_cover_fn=resolve_local_cover)
        self.card_image_url = picked.get("preloaded_image") or resolve_local_cover(
            picked.get("cover_hint", ""),
            picked.get("image_query") or picked.get("topic") or "",
        )

        if chosen == "duel":
            self.round_duration = 55.0
            self.active_duel = {
                **picked,
                "votes_a": 0,
                "votes_b": 0,
                "voters": {},
            }
            return {
                "mode": "duel",
                "round_id": self.round_id,
                "prompt": (
                    f"Nueva ronda de DUELO HISTÓRICO (#{self.round_id}): {picked['side_a']} contra {picked['side_b']}. "
                    f"Anima al chat en 2 frases cortas a comentar 1 o 2 para votar ahora."
                ),
            }

        if chosen == "myth":
            self.round_duration = 28.0
            self.active_myth = {
                **picked,
                "votes": {"VERDAD": 0, "MITO": 0},
                "voters": {},
                "winner_order": [],
                "revealed": False,
                "winner_summary": "",
            }
            return {
                "mode": "myth",
                "round_id": self.round_id,
                "prompt": (
                    f"Ronda de ¿MITO O VERDAD? (#{self.round_id}): «{picked['statement']}». "
                    f"Pregunta con suspenso en 2 frases si el chat cree que es SÍ (Verdad) o NO (Mito)."
                ),
            }

        if chosen == "guess":
            self.round_duration = 36.0
            self.active_guess = {
                **picked,
                "clue_stage": 1,
                "solved_by": None,
                "revealed": False,
                "winner_summary": "",
            }
            return {
                "mode": "guess",
                "round_id": self.round_id,
                "prompt": (
                    f"¡Adivina el personaje histórico! Pista 1: {picked['clues'][0]} "
                    f"Reta al chat en una frase corta a escribir el nombre antes de la siguiente pista."
                ),
            }

        # Trivia por defecto
        self.round_duration = 35.0
        self.active_trivia = {
            **picked,
            "options": dict(picked["options"]),
            "votes": {"A": 0, "B": 0, "C": 0},
            "voters": {},
            "winner_order": [],
            "revealed": False,
            "winner_summary": "",
        }
        opts_txt = ", ".join(f"{k}: {v}" for k, v in picked["options"].items())
        return {
            "mode": "trivia",
            "round_id": self.round_id,
            "prompt": (
                f"Pregunta de TRIVIA HISTÓRICA (#{self.round_id}): {picked['question']} "
                f"Opciones: {opts_txt}. Léela ágil y pide comentar A, B o C."
            ),
        }

    def _push_chat(self, username: str, text: str, tag: str = "chat") -> None:
        self.recent_chat.append({
            "username": username,
            "text": text,
            "tag": tag,
            "ts": datetime.now().strftime("%H:%M:%S"),
        })
        if len(self.recent_chat) > 12:
            self.recent_chat = self.recent_chat[-12:]

    def _parse_trivia_vote(self, cleaned: str) -> Optional[str]:
        low = cleaned.strip().lower()
        exact_map = {"a": "A", "b": "B", "c": "C", "1": "A", "2": "B", "3": "C"}
        if low in exact_map:
            return exact_map[low]
        m = re.match(r"^(?:la\s+|opci[oó]n\s+)?([abc123])(?:[).:\s!]|$)", low)
        if m:
            return exact_map[m.group(1)]
        if self.active_trivia:
            for k, label in self.active_trivia["options"].items():
                if len(label) >= 4 and label.lower() in low:
                    return k
        return None

    def _parse_myth_vote(self, cleaned: str) -> Optional[str]:
        low = _norm_answer(cleaned)
        if low in ("si", "verdad", "verdadero", "v", "1", "cierto", "real"):
            return "VERDAD"
        if low in ("no", "mito", "falso", "f", "2", "mentira"):
            return "MITO"
        if re.match(r"^(?:es\s+)?(?:si|verdad|verdadero|cierto)\b", low):
            return "VERDAD"
        if re.match(r"^(?:es\s+)?(?:no|mito|falso|mentira)\b", low):
            return "MITO"
        return None

    def _parse_duel_vote(self, cleaned: str) -> Optional[str]:
        low = cleaned.strip().lower()
        exact = {"1": "A", "a": "A", "2": "B", "b": "B"}
        if low in exact:
            return exact[low]
        m = re.match(r"^(?:team\s+|equipo\s+|voto\s+)?([12ab])(?:[).:\s!]|$)", low)
        if m:
            return exact[m.group(1)]
        if self.active_duel:
            for token in self.active_duel["side_a"].lower().split():
                if len(token) >= 4 and token in low:
                    return "A"
            for token in self.active_duel["side_b"].lower().split():
                if len(token) >= 4 and token in low:
                    return "B"
        return None

    def _matches_guess(self, cleaned: str) -> bool:
        if not self.active_guess or self.active_guess["revealed"]:
            return False
        norm_txt = _norm_answer(cleaned)
        if len(norm_txt) < 4:
            return False
        candidates = [_norm_answer(self.active_guess["answer"])] + [
            _norm_answer(a) for a in (self.active_guess.get("aliases") or [])
        ]
        for cand in candidates:
            if not cand or len(cand) < 4:
                continue
            if norm_txt == cand or re.search(rf"\b{re.escape(cand)}\b", norm_txt):
                return True
        return False

    def handle_comment(self, username: str, text: str) -> dict:
        allowed, cleaned, reason = sanitize_user_text(username, text)
        if not allowed:
            self.blocked_count += 1
            return {"action": "blocked", "reason": reason, "username": username}

        self.stats["comments"] += 1
        user_key = username.strip().lstrip("@").lower() or "espectador"

        # 1. Pedido explícito de Oráculo (!tema ... o tema: ...)
        oracle_match = re.match(r"^(?:!tema|!historia|tema:|busca:)\s+(.{2,100})$", cleaned, re.IGNORECASE)
        if oracle_match:
            topic_req = oracle_match.group(1).strip()
            self._push_chat(username, f"Pide historia: {topic_req}", tag="oracle")
            return {
                "action": "oracle_request",
                "username": username,
                "topic": topic_req,
                "text": cleaned,
            }

        # 2. Acertar en Adivina el Personaje
        if self.mode == "guess" and self.active_guess and not self.active_guess["revealed"]:
            if self._matches_guess(cleaned):
                g = self.active_guess
                g["revealed"] = True
                g["solved_by"] = username
                g["clue_stage"] = 3
                streak = self.user_streaks.get(user_key, 0) + 1
                self.user_streaks[user_key] = streak
                bonus = 50 + (10 if streak >= 2 else 0)
                self.top_players[username] = self.top_players.get(username, 0) + bonus
                g["winner_summary"] = f"¡@{username} lo adivinó: {g['answer']}! (+{bonus} pts)"
                self.fact_banner = {"headline": g["answer"], "fact": g["fact"]}
                self._push_chat(username, f"¡Acertó: {g['answer']}!", tag="vote")
                return {
                    "action": "guess_solved",
                    "username": username,
                    "answer": g["answer"],
                    "prompt": (
                        f"¡BRUTAL! @{username} acaba de adivinar el personaje secreto: {g['answer']} "
                        f"y suma racha de {streak}. {g['fact']} Felicítalo con euforia en 2 frases."
                    ),
                }

        # 3. Voto en Mito o Verdad
        if self.mode == "myth" and self.active_myth and not self.active_myth["revealed"]:
            choice = self._parse_myth_vote(cleaned)
            if choice:
                m = self.active_myth
                prev = m["voters"].get(user_key)
                if prev != choice:
                    if prev:
                        m["votes"][prev] = max(0, m["votes"][prev] - 1)
                    m["votes"][choice] += 1
                    m["voters"][user_key] = choice
                    self.last_vote_by_user[user_key] = ("myth", choice)
                    correct_choice = "VERDAD" if m["is_true"] else "MITO"
                    if choice == correct_choice and username not in m["winner_order"]:
                        m["winner_order"].append(username)
                self._push_chat(username, f"Cree que es {choice}", tag="vote")
                return {
                    "action": "vote_recorded",
                    "mode": "myth",
                    "username": username,
                    "choice": choice,
                }

        # 4. Voto en Trivia activa
        if self.mode == "trivia" and self.active_trivia and not self.active_trivia["revealed"]:
            vote = self._parse_trivia_vote(cleaned)
            if vote:
                prev = self.active_trivia["voters"].get(user_key)
                if prev != vote:
                    if prev:
                        self.active_trivia["votes"][prev] = max(0, self.active_trivia["votes"][prev] - 1)
                    self.active_trivia["votes"][vote] += 1
                    self.active_trivia["voters"][user_key] = vote
                    self.last_vote_by_user[user_key] = ("trivia", vote)
                    if vote == self.active_trivia["correct"] and username not in self.active_trivia["winner_order"]:
                        self.active_trivia["winner_order"].append(username)
                self._push_chat(username, f"Votó {vote}", tag="vote")
                return {
                    "action": "vote_recorded",
                    "mode": "trivia",
                    "username": username,
                    "choice": vote,
                    "first_winner": (len(self.active_trivia["winner_order"]) == 1 and vote == self.active_trivia["correct"]),
                }

        # 5. Voto en Duelo activo
        if self.mode == "duel" and self.active_duel:
            side = self._parse_duel_vote(cleaned)
            if side:
                prev = self.active_duel["voters"].get(user_key)
                if prev != side:
                    if prev == "A":
                        self.active_duel["votes_a"] = max(0, self.active_duel["votes_a"] - 1)
                    elif prev == "B":
                        self.active_duel["votes_b"] = max(0, self.active_duel["votes_b"] - 1)
                    if side == "A":
                        self.active_duel["votes_a"] += 1
                    else:
                        self.active_duel["votes_b"] += 1
                    self.active_duel["voters"][user_key] = side
                    self.last_vote_by_user[user_key] = ("duel", side)
                self._push_chat(username, f"Votó {'1' if side == 'A' else '2'}", tag="vote")
                return {
                    "action": "vote_recorded",
                    "mode": "duel",
                    "username": username,
                    "choice": side,
                }

        # 6. Pregunta/comentario libre para la IA
        self._push_chat(username, cleaned, tag="chat")
        if len(cleaned) < 4:
            return {"action": "ignored_short", "username": username, "text": cleaned}

        if not self.rate_limiter.allow(user_key):
            return {"action": "rate_limited", "username": username, "text": cleaned}

        return {
            "action": "chat_for_ai",
            "username": username,
            "text": cleaned,
            "prompt": f"El espectador @{username} dice en el chat: «{cleaned}». Respóndele en vivo en español con chispa o un dato breve en 1–2 frases.",
        }

    def handle_gift(self, username: str, gift_name: str, count: int, diamonds: int) -> dict:
        clean_user = username.strip().lstrip("@") or "espectador"
        user_key = clean_user.lower()
        diamonds = max(1, int(diamonds or 1))
        count = max(1, int(count or 1))

        self.stats["gifts_count"] += count
        self.stats["total_diamonds"] += diamonds
        self.stats["estimated_usd"] = round(self.stats["total_diamonds"] * 0.005, 2)

        self.top_gifters[clean_user] = self.top_gifters.get(clean_user, 0) + diamonds
        self.top_players[clean_user] = self.top_players.get(clean_user, 0) + diamonds * 2

        goal_completed = False
        self.gift_goal["current"] += diamonds
        if self.gift_goal["current"] >= self.gift_goal["target"]:
            goal_completed = True
            self.gift_goal["completed_count"] += 1
            self.gift_goal["current"] = self.gift_goal["current"] - self.gift_goal["target"]
            self.gift_goal["target"] = min(2000, int(self.gift_goal["target"] * 1.5))

        boost_note = ""
        last_mode, last_choice = self.last_vote_by_user.get(user_key, ("", ""))
        if self.mode == "duel" and self.active_duel:
            side = last_choice if last_mode == "duel" and last_choice in ("A", "B") else "A"
            boost = max(10, diamonds * 10)
            if side == "A":
                self.active_duel["votes_a"] += boost
                boost_note = f"+{boost} pts para {self.active_duel['side_a']}"
            else:
                self.active_duel["votes_b"] += boost
                boost_note = f"+{boost} pts para {self.active_duel['side_b']}"
        elif self.mode == "trivia" and self.active_trivia and last_mode == "trivia" and last_choice in ("A", "B", "C"):
            self.active_trivia["votes"][last_choice] += 3
            boost_note = f"¡Voto x3 en opción {last_choice}!"
        elif self.mode == "myth" and self.active_myth and last_mode == "myth" and last_choice in ("VERDAD", "MITO"):
            self.active_myth["votes"][last_choice] += 3
            boost_note = f"¡Voto x3 en {last_choice}!"
        elif self.mode == "guess" and self.active_guess and not self.active_guess["revealed"]:
            self.active_guess["clue_stage"] = min(3, self.active_guess["clue_stage"] + 1)
            boost_note = "¡Desbloqueó pista extra!"

        tier = "epic" if diamonds >= 100 else ("medium" if diamonds >= 10 else "small")
        self._push_chat(clean_user, f"Envió {gift_name} x{count} ({diamonds}💎)", tag="gift")

        goal_txt = " Además acaba de completar la META DE REGALOS del directo." if goal_completed else ""
        prompt = (
            f"[REGALO PRIORITARIO] @{clean_user} envió {gift_name} x{count} ({diamonds} diamantes). "
            f"{boost_note}{goal_txt} Agradécele con euforia real en 1–2 frases e invita al chat a participar."
        )
        return {
            "action": "gift_received",
            "alert": {
                "username": clean_user,
                "gift_name": gift_name,
                "count": count,
                "diamonds": diamonds,
                "tier": tier,
                "boost_note": boost_note,
                "goal_completed": goal_completed,
            },
            "prompt": prompt,
        }

    def advance_guess_clue(self) -> Optional[dict]:
        if self.mode != "guess" or not self.active_guess or self.active_guess["revealed"]:
            return None
        g = self.active_guess
        if g["clue_stage"] >= 3:
            return None
        g["clue_stage"] += 1
        idx = g["clue_stage"] - 1
        clue_txt = g["clues"][idx]
        return {
            "mode": "guess_clue",
            "clue_stage": g["clue_stage"],
            "prompt": f"Pista {g['clue_stage']} para adivinar el personaje: {clue_txt} ¡Escribe el nombre ahora!",
        }

    def finish_guess_round(self) -> Optional[dict]:
        if not self.active_guess or self.active_guess["revealed"]:
            return None
        g = self.active_guess
        g["revealed"] = True
        g["clue_stage"] = 3
        g["winner_summary"] = f"Era: {g['answer']}"
        self.fact_banner = {"headline": g["answer"], "fact": g["fact"]}
        return {
            "mode": "guess_reveal",
            "prompt": f"Se acabó el tiempo de «Adivina el Personaje»: ¡era {g['answer']}! {g['fact']}",
        }

    def finish_myth_round(self) -> Optional[dict]:
        if not self.active_myth or self.active_myth["revealed"]:
            return None
        m = self.active_myth
        m["revealed"] = True
        correct = "VERDAD" if m["is_true"] else "MITO"
        winners = []
        for user_key, choice in m["voters"].items():
            if choice == correct:
                streak = self.user_streaks.get(user_key, 0) + 1
                self.user_streaks[user_key] = streak
                bonus = 25 if m["winner_order"] and m["winner_order"][0].lower() == user_key else 15
                display = next((u for u in m["winner_order"] if u.lower() == user_key), user_key)
                self.top_players[display] = self.top_players.get(display, 0) + bonus
                winners.append(display)
            else:
                self.user_streaks[user_key] = 0
        m["winner_summary"] = (
            f"¡Es {correct}! Primero en acertar: @{winners[0]} ({len(winners)} aciertos)"
            if winners else f"Respuesta: ¡Es {correct}!"
        )
        self.fact_banner = {"headline": m["topic"], "fact": m["fact"]}
        return {
            "mode": "myth_reveal",
            "winners": winners,
            "prompt": f"Revelación de Mito o Verdad: ¡es {correct}! {m['fact']}",
        }

    def finish_trivia_round(self) -> Optional[dict]:
        if not self.active_trivia or self.active_trivia["revealed"]:
            return None
        q = self.active_trivia
        q["revealed"] = True
        correct = q["correct"]
        winners = []
        for user_key, choice in q["voters"].items():
            if choice == correct:
                streak = self.user_streaks.get(user_key, 0) + 1
                self.user_streaks[user_key] = streak
                bonus = 30 if q["winner_order"] and q["winner_order"][0].lower() == user_key else 15
                display_name = next((u for u in q["winner_order"] if u.lower() == user_key), user_key)
                self.top_players[display_name] = self.top_players.get(display_name, 0) + bonus
                winners.append(display_name)
            else:
                self.user_streaks[user_key] = 0
        q["winner_summary"] = (
            f"¡Primero en acertar: @{winners[0]}! ({len(winners)} aciertos)"
            if winners else f"Respuesta correcta: {correct} · {q['options'][correct]}"
        )
        self.fact_banner = {"headline": q["topic"], "fact": q["fact"]}
        winner_msg = f"Primero en acertar: @{winners[0]}." if winners else "Nadie acertó esta vez."
        return {
            "mode": "trivia_reveal",
            "winners": winners,
            "prompt": (
                f"Revela la respuesta de la trivia: la opción correcta es {correct} ({q['options'][correct]}). "
                f"{q['fact']} {winner_msg} Hazlo emocionante en 2 frases."
            ),
        }

    def finish_active_round(self) -> Optional[dict]:
        if self.mode == "trivia":
            return self.finish_trivia_round()
        if self.mode == "myth":
            return self.finish_myth_round()
        if self.mode == "guess":
            return self.finish_guess_round()
        return None

    def set_oracle_result(self, username: str, topic: str, summary: str, image_url: Optional[str] = None) -> dict:
        self.mode = "oracle"
        self.round_started_at = time.time()
        self.round_duration = 25.0
        self.active_oracle = {
            "username": username,
            "topic": topic,
            "summary": summary,
            "image_url": image_url,
        }
        self.card_image_url = image_url or resolve_local_cover("", topic)
        self.fact_banner = {"headline": topic, "fact": summary}
        self.round_manager.mark_used(topic)
        return {
            "mode": "oracle",
            "prompt": (
                f"@{username} consultó al Oráculo Histórico sobre «{topic}». "
                f"Dato: {summary}. Cuéntalo con ritmo en 2 frases e invita al siguiente a pedir !tema."
            ),
        }

    def record_join(self, username: str, viewer_count: int = 0) -> dict:
        clean = username.strip().lstrip("@") or "espectador"
        if viewer_count and viewer_count > 0:
            self.stats["viewers"] = int(viewer_count)
        self.last_join = {"username": clean, "ts": datetime.now().strftime("%H:%M:%S")}
        now = time.time()
        should_welcome = (now - self._last_join_shout_ts) >= 35.0
        prompt = ""
        if should_welcome:
            self._last_join_shout_ts = now
            prompt = f"Da una bienvenida súper rápida de 1 frase a @{clean} que acaba de entrar al directo e invítalo a participar."
        return {"username": clean, "should_welcome": should_welcome, "prompt": prompt}

    def record_like(self, count: int = 1, total: int = 0, username: str = "el chat") -> dict:
        if total and total > self.stats["likes"]:
            self.stats["likes"] = int(total)
        else:
            self.stats["likes"] += max(1, int(count or 1))

        milestone_hit = False
        prompt = ""
        if self.stats["likes"] >= self._next_like_milestone:
            milestone_hit = True
            reached = self._next_like_milestone
            while self.stats["likes"] >= self._next_like_milestone:
                self._next_like_milestone += 25
            prompt = f"¡Ya pasamos los {reached} Me Gusta gracias a @{username}! Agradece con energía en 1 frase corta."
        return {"likes": self.stats["likes"], "like_milestone_hit": milestone_hit, "prompt": prompt}

    def set_viewers(self, count: int) -> None:
        if count and count > 0:
            self.stats["viewers"] = int(count)

    def public_state(self) -> dict:
        now = time.time()
        remaining = max(0, int(round(self.round_duration - (now - self.round_started_at))))
        top_gifters = sorted(self.top_gifters.items(), key=lambda kv: kv[1], reverse=True)[:5]
        top_players = sorted(self.top_players.items(), key=lambda kv: kv[1], reverse=True)[:5]

        trivia_view = None
        if self.active_trivia:
            total_v = sum(self.active_trivia["votes"].values())
            trivia_view = {
                "id": self.active_trivia["id"],
                "topic": self.active_trivia["topic"],
                "era": self.active_trivia["era"],
                "question": self.active_trivia["question"],
                "options": self.active_trivia["options"],
                "votes": self.active_trivia["votes"],
                "total_votes": total_v,
                "correct": self.active_trivia["correct"] if self.active_trivia["revealed"] else None,
                "revealed": self.active_trivia["revealed"],
                "winner_summary": self.active_trivia["winner_summary"],
            }

        myth_view = None
        if self.active_myth:
            vt = self.active_myth["votes"]["VERDAD"]
            vm = self.active_myth["votes"]["MITO"]
            tot_m = max(1, vt + vm)
            myth_view = {
                "id": self.active_myth["id"],
                "topic": self.active_myth["topic"],
                "era": self.active_myth["era"],
                "statement": self.active_myth["statement"],
                "votes": self.active_myth["votes"],
                "total_votes": vt + vm,
                "pct_true": int(round((vt / tot_m) * 100)) if (vt + vm) else 50,
                "pct_myth": int(round((vm / tot_m) * 100)) if (vt + vm) else 50,
                "correct": ("VERDAD" if self.active_myth["is_true"] else "MITO") if self.active_myth["revealed"] else None,
                "revealed": self.active_myth["revealed"],
                "winner_summary": self.active_myth["winner_summary"],
            }

        guess_view = None
        if self.active_guess:
            g = self.active_guess
            guess_view = {
                "id": g["id"],
                "topic": g["topic"],
                "era": g["era"],
                "clue_stage": g["clue_stage"],
                "clues": g["clues"][: g["clue_stage"]],
                "revealed": g["revealed"],
                "answer": g["answer"] if g["revealed"] else None,
                "solved_by": g["solved_by"],
                "winner_summary": g["winner_summary"],
            }

        duel_view = None
        if self.active_duel:
            va = self.active_duel["votes_a"]
            vb = self.active_duel["votes_b"]
            tot = va + vb
            pct_a = int(round((va / tot) * 100)) if tot else 50
            duel_view = {
                "id": self.active_duel["id"],
                "title": self.active_duel["title"],
                "side_a": self.active_duel["side_a"],
                "side_b": self.active_duel["side_b"],
                "tagline": self.active_duel["tagline"],
                "votes_a": va,
                "votes_b": vb,
                "pct_a": pct_a,
                "pct_b": 100 - pct_a,
            }

        return {
            "mode": self.mode,
            "round_id": self.round_id,
            "time_left": remaining,
            "round_duration": int(self.round_duration),
            "trivia": trivia_view,
            "myth": myth_view,
            "guess": guess_view,
            "duel": duel_view,
            "oracle": self.active_oracle,
            "card_image_url": self.card_image_url,
            "fact_banner": self.fact_banner,
            "gift_goal": dict(self.gift_goal),
            "top_gifters": [{"user": u, "diamonds": d} for u, d in top_gifters],
            "top_players": [{"user": u, "points": p} for u, p in top_players],
            "stats": dict(self.stats),
            "recent_chat": list(self.recent_chat),
            "stage_chat": list(self.recent_chat[-4:]),
            "last_join": self.last_join,
            "blocked_count": self.blocked_count,
            "tiktok_username": self.tiktok_username,
            "tiktok_connected": self.tiktok_connected,
            "tiktok_status": self.tiktok_status,
            "ai_connected": self.ai_connected,
            "ai_model": self.ai_model,
            "ai_muted": self.ai_muted,
            "ai_paused": self.ai_paused,
            "low_power_mode": self.low_power_mode,
            "music_volume": self.music_volume,
            "voice_name": self.voice_name,
            "voice_mode": self.voice_mode,
            "auto_rotate": self.auto_rotate,
            "current_gesture": self.current_gesture,
            "stories_catalog_count": len(self.stories),
        }

    def save_session_log(self, sessions_dir: Optional[Path] = None) -> Path:
        out_dir = sessions_dir or (Path(__file__).resolve().parent / "sessions")
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = out_dir / f"live_session_{stamp}.json"
        payload = {
            "ended_at": datetime.now().isoformat(timespec="seconds"),
            "tiktok_username": self.tiktok_username,
            "voice_name": self.voice_name,
            "voice_mode": self.voice_mode,
            "stats": self.stats,
            "gift_goal": self.gift_goal,
            "top_gifters": self.top_gifters,
            "top_players": self.top_players,
            "blocked_count": self.blocked_count,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

"""
Módulo de lectura e intercepción de chat en tiempo real para TikTok LIVE (TikTokLive 7.x).
Extrae comentarios, regalos (sin doble conteo en rachas), likes y uniones de usuarios,
permitiendo tanto ejecución autónoma en consola como callbacks asíncronos hacia ShowEngine.
"""
import asyncio
import inspect
import sys
from typing import Awaitable, Callable, Optional

from TikTokLive import TikTokLiveClient
from TikTokLive.events import (
    CommentEvent,
    ConnectEvent,
    DisconnectEvent,
    GiftEvent,
    JoinEvent,
    LikeEvent,
)

CYAN = "\033[96m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
MAGENTA = "\033[95m"
RED = "\033[91m"
RESET = "\033[0m"
BOLD = "\033[1m"


def extract_user_name(event) -> str:
    """Obtiene el nombre visible o handle del usuario desde cualquier evento de TikTokLive."""
    user = getattr(event, "user", None)
    if user is None:
        return "espectador"
    for attr in ("unique_id", "nickname", "username", "display_name"):
        val = getattr(user, attr, None)
        if val and str(val).strip():
            return str(val).strip().lstrip("@")
    return "espectador"


def extract_comment_payload(event) -> dict:
    """Extrae comentario normalizado compatible con TikTokLive v6/v7 (`content` y `comment`)."""
    raw = getattr(event, "comment", None)
    if raw is None:
        raw = getattr(event, "content", "")
    text = str(raw or "").strip()
    return {
        "username": extract_user_name(event),
        "text": text,
        "is_super_fan": bool(getattr(event, "user_is_super_fan", False)),
    }


def extract_gift_payload(event) -> Optional[dict]:
    """
    Extrae un regalo cerrado; devuelve None mientras el combo sigue en racha (`event.streaking == True`)
    para evitar agradecer y contar diamantes múltiples veces por un mismo envío continuo.
    """
    if bool(getattr(event, "streaking", False)):
        return None

    gift = getattr(event, "gift", None)
    gift_info = getattr(gift, "info", None) if gift is not None else None

    gift_name = (
        getattr(gift, "name", None)
        or getattr(gift_info, "name", None)
        or "Regalo"
    )
    diamond_unit = int(
        getattr(gift, "diamond_count", 0)
        or getattr(gift_info, "diamond_count", 0)
        or 1
    )
    count = int(
        getattr(event, "repeat_count", 0)
        or getattr(gift, "count", 0)
        or getattr(event, "combo_count", 0)
        or 1
    )
    count = max(1, count)
    diamonds = max(1, diamond_unit * count)

    raw_val = getattr(event, "value", None)
    if isinstance(raw_val, (int, float)) and raw_val > 0:
        usd_value = round(float(raw_val), 4)
    else:
        usd_value = round(diamonds * 0.005, 4)

    return {
        "username": extract_user_name(event),
        "gift_name": str(gift_name),
        "count": count,
        "diamonds": diamonds,
        "usd_value": usd_value,
    }


async def _maybe_await(cb: Optional[Callable], *args):
    if cb is None:
        return
    res = cb(*args)
    if inspect.isawaitable(res):
        await res


class TikTokChatListener:
    def __init__(
        self,
        username: str,
        on_connect: Optional[Callable[[dict], Awaitable | None]] = None,
        on_comment: Optional[Callable[[dict], Awaitable | None]] = None,
        on_gift: Optional[Callable[[dict], Awaitable | None]] = None,
        on_like: Optional[Callable[[dict], Awaitable | None]] = None,
        on_join: Optional[Callable[[dict], Awaitable | None]] = None,
        on_disconnect: Optional[Callable[[dict], Awaitable | None]] = None,
    ):
        clean_user = username.lstrip("@").strip()
        self.username = clean_user
        self.client = TikTokLiveClient(unique_id=clean_user)
        self.connected = False
        self.room_id: Optional[int] = None
        self._callbacks = {
            "connect": on_connect,
            "comment": on_comment,
            "gift": on_gift,
            "like": on_like,
            "join": on_join,
            "disconnect": on_disconnect,
        }
        self._register_handlers()

    def _register_handlers(self):
        @self.client.on(ConnectEvent)
        async def _on_connect(event: ConnectEvent):
            self.connected = True
            self.room_id = getattr(event, "room_id", None)
            if self._callbacks["connect"]:
                await _maybe_await(self._callbacks["connect"], {"username": self.username, "room_id": self.room_id})
            else:
                print(f"{GREEN}{BOLD}✓ Conectado al directo de @{self.username} (Room ID: {self.room_id}){RESET}")

        @self.client.on(CommentEvent)
        async def _on_comment(event: CommentEvent):
            payload = extract_comment_payload(event)
            if not payload["text"]:
                return
            if self._callbacks["comment"]:
                await _maybe_await(self._callbacks["comment"], payload)
            else:
                print(f"{CYAN}💬 [@{payload['username']}]:{RESET} {payload['text']}")

        @self.client.on(GiftEvent)
        async def _on_gift(event: GiftEvent):
            payload = extract_gift_payload(event)
            if payload is None:
                return
            if self._callbacks["gift"]:
                await _maybe_await(self._callbacks["gift"], payload)
            else:
                print(
                    f"\n{YELLOW}{BOLD}🎁 REGALO:{RESET} @{payload['username']} envió "
                    f"{payload['gift_name']} x{payload['count']} ({payload['diamonds']} diamantes)"
                )

        @self.client.on(LikeEvent)
        async def _on_like(event: LikeEvent):
            payload = {
                "username": extract_user_name(event),
                "count": int(getattr(event, "count", 1) or 1),
                "total": int(getattr(event, "total", 0) or 0),
            }
            if self._callbacks["like"]:
                await _maybe_await(self._callbacks["like"], payload)
            else:
                print(f"{MAGENTA}❤️  @{payload['username']} envió {payload['count']} me gusta (Total: {payload['total']}){RESET}")

        @self.client.on(JoinEvent)
        async def _on_join(event: JoinEvent):
            payload = {
                "username": extract_user_name(event),
                "viewer_count": int(getattr(event, "member_count", 0) or 0),
            }
            if self._callbacks["join"]:
                await _maybe_await(self._callbacks["join"], payload)
            else:
                print(f"👋 @{payload['username']} se unió al directo")

        @self.client.on(DisconnectEvent)
        async def _on_disconnect(event: DisconnectEvent):
            self.connected = False
            if self._callbacks["disconnect"]:
                await _maybe_await(self._callbacks["disconnect"], {"username": self.username})
            else:
                print(f"{RED}Desconectado del directo de @{self.username}.{RESET}")

    async def start(self):
        connect_fn = getattr(self.client, "connect", None)
        if callable(connect_fn):
            await connect_fn()
            return
        res = await self.client.start()
        if isinstance(res, asyncio.Future) or inspect.isawaitable(res):
            await res

    async def stop(self):
        self.connected = False
        disconnect = getattr(self.client, "disconnect", None)
        if callable(disconnect):
            try:
                res = disconnect()
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass
        loop_task = getattr(self.client, "_event_loop_task", None)
        if isinstance(loop_task, asyncio.Task) and not loop_task.done():
            loop_task.cancel()
            try:
                await loop_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass


def main():
    if len(sys.argv) > 1:
        target_user = sys.argv[1]
    else:
        target_user = input("Ingresa el usuario de TikTok que esté transmitiendo en vivo (ej: @usuario): ").strip()

    if not target_user:
        print(f"{RED}Debes ingresar un nombre de usuario válido.{RESET}")
        return

    listener = TikTokChatListener(target_user)
    try:
        asyncio.run(listener.start())
    except KeyboardInterrupt:
        print(f"\n{YELLOW}Sesión finalizada por el usuario.{RESET}")


if __name__ == "__main__":
    main()

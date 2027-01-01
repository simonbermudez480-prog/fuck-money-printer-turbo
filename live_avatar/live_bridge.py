"""
Lanzador unificado para «El Cronista IA · Directo Interactivo 9:16 en TikTok LIVE».

Ejemplos:
  python -m live_avatar.live_bridge --open-control
  python -m live_avatar.live_bridge --tiktok @tu_usuario --open-control
  python -m live_avatar.live_bridge --voice es-MX-JorgeNeural --open-control
  python -m live_avatar.live_bridge --voice-mode gemini_live --voice Charon
"""
from __future__ import annotations

import argparse
import threading
import time
import webbrowser

import uvicorn

from live_avatar.server import create_live_app


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="El Cronista IA · Servidor en Vivo 9:16 + Control de TikTok LIVE")
    p.add_argument("--tiktok", type=str, default="", help="Usuario de TikTok LIVE al que conectarse al iniciar (ej: @usuario)")
    p.add_argument("--host", type=str, default="127.0.0.1", help="Host de escucha local (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="Puerto HTTP/WebSocket (default: 8765)")
    p.add_argument("--voice-mode", type=str, default="unified", choices=["unified", "gemini_live"],
                   help="unified = una sola voz neuronal fija + LLM rápido (default); gemini_live = WebSocket bidireccional")
    p.add_argument("--voice", type=str, default=None, help="Voz fija (ej: es-CO-GonzaloNeural, es-MX-JorgeNeural, es-AR-TomasNeural)")
    p.add_argument("--local-audio", action="store_true", help="Reproducir también el audio por altavoces desde Python")
    p.add_argument("--open-control", action="store_true", help="Abrir el Panel de Control automáticamente en el navegador")
    p.add_argument("--no-ai", action="store_true", help="Ejecutar sin llamadas a IA (solo ensayos visuales)")
    return p


def main() -> None:
    args = build_parser().parse_args()
    app = create_live_app(
        enable_ai=not args.no_ai,
        tiktok_username=args.tiktok,
        local_audio=args.local_audio,
        voice_name=args.voice,
        voice_mode=args.voice_mode,
    )

    if args.open_control:
        url = f"http://{args.host}:{args.port}/control"
        threading.Thread(
            target=lambda: (time.sleep(1.5), webbrowser.open(url)),
            daemon=True,
            name="open-control-browser",
        ).start()

    print("\n============================================================")
    print(f"  EL CRONISTA IA · DIRECTO INTERACTIVO 9:16 ({args.voice_mode})")
    print(f"  Escenario (TikTok LIVE Studio): http://localtest.me:{args.port}/stage")
    print(f"  Panel de Control + Simulador:   http://127.0.0.1:{args.port}/control")
    print("  Seguridad audio: tu micrófono físico NO se abre ni se graba.")
    print("============================================================\n")

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()

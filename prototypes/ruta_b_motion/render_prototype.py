"""Renderizador determinista de composiciones HTML/CSS/SVG hacia MP4 via Edge + FFmpeg."""

from __future__ import annotations

import base64
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from playwright.sync_api import sync_playwright


_EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)


def _find_browser_executable() -> Optional[str]:
    for candidate in _EDGE_CANDIDATES:
        if candidate.exists():
            return str(candidate)
    return None


def _build_ffmpeg_command(
    fps: int,
    audio_path: Path,
    output_video_path: Path,
    encoder: str,
) -> list[str]:
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-r",
        str(fps),
        "-i",
        "-",
        "-i",
        str(audio_path),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
    ]
    if encoder == "h264_qsv":
        cmd.extend(["-c:v", "h264_qsv", "-preset", "faster", "-global_quality", "20"])
    else:
        cmd.extend(["-c:v", "libx264", "-preset", "veryfast", "-crf", "18"])

    cmd.extend([
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        "-shortest",
        str(output_video_path),
    ])
    return cmd


def _capture_frames_pipe(
    html_path: Path,
    payload: dict[str, Any],
    total_frames: int,
    fps: int,
    audio_path: Path,
    output_video_path: Path,
    encoder: str,
) -> tuple[int, list[str]]:
    exe_path = _find_browser_executable()
    console_errors: list[str] = []

    with sync_playwright() as pw:
        launch_kwargs: dict[str, Any] = {"headless": True}
        if exe_path:
            launch_kwargs["executable_path"] = exe_path
        browser = pw.chromium.launch(**launch_kwargs)
        try:
            context = browser.new_context(
                viewport={"width": 1080, "height": 1920},
                device_scale_factor=1,
            )
            page = context.new_page()
            page.on("pageerror", lambda err: console_errors.append(str(err)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.goto(html_path.resolve().as_uri(), wait_until="load")
            page.evaluate("data => window.setTimelineData(data)", payload)
            page.evaluate("window.renderAt(0.0)")

            cdp = context.new_cdp_session(page)
            with tempfile.NamedTemporaryFile(suffix=".log", delete=False) as err_fp:
                err_log_path = Path(err_fp.name)
            try:
                with err_log_path.open("wb") as err_out:
                    proc = subprocess.Popen(
                        _build_ffmpeg_command(fps, audio_path, output_video_path, encoder),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.DEVNULL,
                        stderr=err_out,
                    )
                    assert proc.stdin is not None
                    try:
                        for idx in range(total_frames):
                            if proc.poll() is not None:
                                break
                            t = idx / float(fps)
                            page.evaluate("t => window.renderAt(t)", t)
                            res = cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 92})
                            try:
                                proc.stdin.write(base64.b64decode(res["data"]))
                            except BrokenPipeError:
                                break
                    finally:
                        try:
                            proc.stdin.close()
                        except OSError:
                            pass

                    proc.wait(timeout=120)
                    if proc.returncode != 0:
                        err_txt = err_log_path.read_text(encoding="utf-8", errors="replace")
                        raise RuntimeError(
                            f"FFmpeg ({encoder}) terminó con código {proc.returncode}: {err_txt[-600:]}"
                        )
            finally:
                err_log_path.unlink(missing_ok=True)
        finally:
            browser.close()

    return total_frames, console_errors


def render_html_motion_video(
    html_path: Path,
    payload: dict[str, Any],
    audio_path: Path,
    output_video_path: Path,
    fps: int = 30,
    use_qsv: bool = True,
) -> dict[str, Any]:
    """Renderiza una composición HTML determinista (window.renderAt(t)) a MP4 con audio."""
    output_video_path.parent.mkdir(parents=True, exist_ok=True)
    duration = float(payload.get("duration") or 16.0)
    total_frames = max(1, int(round(duration * fps)))

    t0 = time.perf_counter()
    encoders = ("h264_qsv", "libx264") if use_qsv else ("libx264",)
    last_exc: Optional[Exception] = None
    encoder_used = encoders[-1]
    console_errors: list[str] = []

    for enc in encoders:
        try:
            _, console_errors = _capture_frames_pipe(
                html_path=html_path,
                payload=payload,
                total_frames=total_frames,
                fps=fps,
                audio_path=audio_path,
                output_video_path=output_video_path,
                encoder=enc,
            )
            encoder_used = enc
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc

    if last_exc is not None:
        raise last_exc

    elapsed = round(time.perf_counter() - t0, 2)
    size_bytes = output_video_path.stat().st_size if output_video_path.exists() else 0
    return {
        "output_video": str(output_video_path),
        "frames": total_frames,
        "fps": fps,
        "duration": duration,
        "encoder_used": encoder_used,
        "render_seconds": elapsed,
        "file_size_bytes": size_bytes,
        "console_errors": console_errors,
    }

"""
Módulo de Diseño Sonoro Cinematográfico (Fase 23):
- Música ambiental adaptada al tono del guion (epic_history, mystery_intrigue, tragic_drama, science_wonder).
- Ducking automático mediante sidechaincompress controlado por la narración.
- Efecto whoosh sutil en el corte de apertura rápida.
- Síntesis local libre de derechos como respaldo si el usuario no colocó pistas propias en assets/music/.
"""
import math
import random
import struct
import subprocess
import wave
from pathlib import Path
from typing import Optional

from src.config import ASSETS_DIR, settings
from src.logger import logger

MUSIC_DIR = ASSETS_DIR / "music"
SFX_DIR = ASSETS_DIR / "sfx"

_AUDIO_EXTS = (".mp3", ".wav", ".ogg", ".m4a", ".flac")

_MOOD_CHORDS = {
    # (frecuencias Hz del acorde ambiental cálido, filtro paso-bajo Hz)
    "epic_history": ([73.42, 110.00, 146.83, 174.61], 480),       # Re menor (D2, A2, D3, F3)
    "mystery_intrigue": ([65.41, 98.00, 155.56, 246.94], 430),   # Do menor suspenso
    "tragic_drama": ([110.00, 164.81, 220.00, 261.63], 450),     # La menor cálido
    "science_wonder": ([87.31, 130.81, 174.61, 220.00], 560),    # Fa mayor abierto
}


def _write_warm_pad_wav(dest: Path, freqs: list[float], lowpass_hz: int, duration_s: float = 28.0) -> None:
    """Genera una cama sonora armónica evolutiva en estéreo con pulso suave cinematográfico (~72 BPM)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    fade_samples = int(sr * 1.5)
    root_f = freqs[0]
    pulse_hz = 1.2  # 72 BPM sutil para ritmo documental

    frames = bytearray()
    for i in range(n_samples):
        t = i / sr
        env = 1.0
        if i < fade_samples:
            env = 0.5 * (1.0 - math.cos(math.pi * i / fade_samples))
        elif i > n_samples - fade_samples:
            rem = n_samples - i
            env = 0.5 * (1.0 - math.cos(math.pi * rem / fade_samples))

        # Pulso orgánico sutil sobre la tónica grave
        pulse = 0.68 + 0.32 * (0.5 * (1.0 - math.cos(2.0 * math.pi * pulse_hz * t))) ** 1.5
        l_val = 0.14 * pulse * math.sin(2.0 * math.pi * root_f * t)
        r_val = 0.14 * pulse * math.sin(2.0 * math.pi * (root_f * 1.001) * t)

        for idx, f in enumerate(freqs):
            weight = 0.30 / (idx + 1)
            lfo_l = 0.72 + 0.28 * math.sin(2.0 * math.pi * (0.08 + 0.025 * idx) * t)
            lfo_r = 0.72 + 0.28 * math.cos(2.0 * math.pi * (0.07 + 0.025 * idx) * t)
            l_val += weight * lfo_l * math.sin(2.0 * math.pi * (f * 0.9982) * t)
            r_val += weight * lfo_r * math.sin(2.0 * math.pi * (f * 1.0018) * t)
            # Quinta armónica muy suave para profundidad
            l_val += 0.08 * weight * lfo_r * math.sin(2.0 * math.pi * (f * 1.5) * t)
            r_val += 0.08 * weight * lfo_l * math.sin(2.0 * math.pi * (f * 1.501) * t)

        s_l = max(-32767, min(32767, int(l_val * env * 13500)))
        s_r = max(-32767, min(32767, int(r_val * env * 13500)))
        frames.extend(struct.pack("<hh", s_l, s_r))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", f"lowpass=f={lowpass_hz},aecho=0.8:0.88:60|95:0.38|0.28",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 1000:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def _write_whoosh_wav(dest: Path, duration_s: float = 0.48) -> None:
    """Genera un efecto sutil de transición tipo whoosh filtrado."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    rng = random.Random(42)
    frames = bytearray()
    prev = 0.0
    for i in range(n_samples):
        p = i / n_samples
        env = math.sin(math.pi * (p ** 0.7)) ** 1.6
        white = rng.uniform(-1.0, 1.0)
        prev = 0.88 * prev + 0.12 * white
        val = max(-32767, min(32767, int(prev * env * 22000)))
        frames.extend(struct.pack("<hh", val, val))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", "bandpass=f=360:width_type=h:w=420,afade=t=out:st=0.22:d=0.26",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 500:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def _write_impact_sub_wav(dest: Path, duration_s: float = 0.65) -> None:
    """Genera un golpe subgrave cálido (88 Hz -> 42 Hz) para gancho inicial y cambios de capítulo."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    frames = bytearray()
    phase = 0.0
    for i in range(n_samples):
        p = i / n_samples
        freq = 88.0 - 46.0 * (p ** 0.55)
        phase += 2.0 * math.pi * freq / sr
        attack = min(1.0, i / (sr * 0.012))
        decay = math.exp(-5.2 * p)
        val = max(-32767, min(32767, int(math.sin(phase) * attack * decay * 26000)))
        frames.extend(struct.pack("<hh", val, val))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", "lowpass=f=180,afade=t=out:st=0.35:d=0.30",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 500:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def _write_transition_soft_wav(dest: Path, duration_s: float = 0.26) -> None:
    """Genera una transición aérea muy sutil para cortes visuales intermedios."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    rng = random.Random(108)
    frames = bytearray()
    prev = 0.0
    for i in range(n_samples):
        p = i / n_samples
        env = math.sin(math.pi * p) ** 1.8
        prev = 0.85 * prev + 0.15 * rng.uniform(-1.0, 1.0)
        val = max(-32767, min(32767, int(prev * env * 18000)))
        frames.extend(struct.pack("<hh", val, val))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", "bandpass=f=520:width_type=h:w=380",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 400:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def _write_riser_close_wav(dest: Path, duration_s: float = 1.60) -> None:
    """Genera un crescendo atmosférico sutil para preparar la pregunta final."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    frames = bytearray()
    ph1 = 0.0
    ph2 = 0.0
    for i in range(n_samples):
        p = i / n_samples
        f1 = 180.0 + 240.0 * (p ** 1.4)
        f2 = f1 * 1.498
        ph1 += 2.0 * math.pi * f1 / sr
        ph2 += 2.0 * math.pi * f2 / sr
        env = (p ** 1.6) * (1.0 - max(0.0, (p - 0.86) / 0.14))
        sig = 0.65 * math.sin(ph1) + 0.35 * math.sin(ph2)
        val = max(-32767, min(32767, int(sig * env * 16000)))
        frames.extend(struct.pack("<hh", val, val))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", "lowpass=f=760,aecho=0.8:0.85:45|75:0.35|0.25",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 500:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def _write_callout_tick_wav(dest: Path, duration_s: float = 0.14) -> None:
    """Genera un chasquido sutil tipo obturador/reloj para aparición de tarjetas de datos."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw_wav = dest.with_suffix(".raw.wav")
    sr = 44100
    n_samples = int(sr * duration_s)
    rng = random.Random(2026)
    frames = bytearray()
    for i in range(n_samples):
        t = i / sr
        p = i / n_samples
        env = math.exp(-32.0 * p) * min(1.0, i / 24.0)
        tone = 0.65 * math.sin(2.0 * math.pi * 1650.0 * t) + 0.35 * rng.uniform(-1.0, 1.0)
        val = max(-32767, min(32767, int(tone * env * 22000)))
        frames.extend(struct.pack("<hh", val, val))

    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))

    cmd = [
        "ffmpeg", "-y", "-i", str(raw_wav),
        "-af", "bandpass=f=1650:width_type=h:w=900",
        "-ar", "44100", "-ac", "2",
        str(dest),
    ]
    res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if res.returncode == 0 and dest.exists() and dest.stat().st_size > 300:
        raw_wav.unlink(missing_ok=True)
    else:
        raw_wav.replace(dest)


def ensure_default_sound_assets() -> None:
    """Crea una sola vez las pistas ambientales v2 y micro-SFX libres de derechos si no existen."""
    MUSIC_DIR.mkdir(parents=True, exist_ok=True)
    SFX_DIR.mkdir(parents=True, exist_ok=True)
    for mood, (freqs, lp) in _MOOD_CHORDS.items():
        track = MUSIC_DIR / f"{mood}_v2.wav"
        if not track.exists() or track.stat().st_size < 10000:
            try:
                _write_warm_pad_wav(track, freqs, lp)
            except Exception as e:
                logger.warning("No se pudo sintetizar pista ambiental '{}': {}", mood, e)

    sfx_specs = [
        ("whoosh_open.wav", 1000, _write_whoosh_wav),
        ("impact_sub.wav", 500, _write_impact_sub_wav),
        ("transition_soft.wav", 400, _write_transition_soft_wav),
        ("riser_close.wav", 500, _write_riser_close_wav),
        ("callout_tick.wav", 300, _write_callout_tick_wav),
    ]
    for name, min_bytes, writer in sfx_specs:
        sfx_path = SFX_DIR / name
        if not sfx_path.exists() or sfx_path.stat().st_size < min_bytes:
            try:
                writer(sfx_path)
            except Exception as e:
                logger.warning("No se pudo sintetizar SFX {}: {}", name, e)


def _select_music_track(mood: str) -> Optional[Path]:
    """Busca primero pistas puestas por el usuario en assets/music/<mood>/ y luego las predeterminadas v2/v1."""
    clean_mood = (mood or "epic_history").strip().lower()
    mood_folder = MUSIC_DIR / clean_mood
    if mood_folder.is_dir():
        custom = sorted(p for p in mood_folder.iterdir() if p.is_file() and p.suffix.lower() in _AUDIO_EXTS)
        if custom:
            return custom[0]
    for candidate in (
        MUSIC_DIR / f"{clean_mood}_v2.wav",
        MUSIC_DIR / f"{clean_mood}.wav",
        MUSIC_DIR / "epic_history_v2.wav",
        MUSIC_DIR / "epic_history.wav",
    ):
        if candidate.exists():
            return candidate
    any_tracks = sorted(p for p in MUSIC_DIR.iterdir() if p.is_file() and p.suffix.lower() in _AUDIO_EXTS)
    return any_tracks[0] if any_tracks else None


def _probe_duration(path: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        return max(0.5, float(res.stdout.strip()))
    except Exception:
        return 0.0


def _collect_sfx_events(
    duration_s: float,
    quick_open_at: Optional[float],
    chapter_times: Optional[list[float]],
    transition_times: Optional[list[float]],
    closing_at: Optional[float],
    callout_times: Optional[list[float]] = None,
) -> list[tuple[Path, float, int]]:
    """Planifica hasta 8 micro-SFX espaciados limpiamente dentro de la duración del audio."""
    impact_sub = SFX_DIR / "impact_sub.wav"
    whoosh = SFX_DIR / "whoosh_open.wav"
    trans_soft = SFX_DIR / "transition_soft.wav"
    riser = SFX_DIR / "riser_close.wav"
    tick = SFX_DIR / "callout_tick.wav"

    candidates: list[tuple[Path, float, int]] = []
    if duration_s > 2.5 and impact_sub.exists():
        candidates.append((impact_sub, 0.04, -17))
    if quick_open_at is not None and duration_s > 3.0 and whoosh.exists():
        candidates.append((whoosh, max(0.5, quick_open_at), -18))

    for ct in (chapter_times or [])[:2]:
        if 2.5 < ct < duration_s - 2.0 and impact_sub.exists():
            candidates.append((impact_sub, ct, -20))

    for tk_t in (callout_times or [])[:3]:
        if 2.5 < tk_t < duration_s - 2.0 and tick.exists():
            candidates.append((tick, tk_t, -21))

    if closing_at is not None and duration_s > 6.0 and 1.8 < closing_at < duration_s - 0.5 and riser.exists():
        candidates.append((riser, max(2.0, closing_at - 1.5), -21))

    # Seleccionar hasta 3 transiciones medias bien distribuidas
    mid_trans = [t for t in (transition_times or []) if 3.5 < t < duration_s - 3.5]
    if mid_trans and trans_soft.exists():
        if len(mid_trans) <= 3:
            chosen = mid_trans
        else:
            step = len(mid_trans) / 3.0
            chosen = [mid_trans[int(i * step)] for i in range(3)]
        for tt in chosen:
            candidates.append((trans_soft, tt, -25))

    scheduled: list[tuple[Path, float, int]] = []
    for path, t_sec, vol_db in sorted(candidates, key=lambda x: x[1]):
        clamped = min(max(0.02, t_sec), duration_s - 0.5)
        if any(abs(clamped - prev_t) < 1.1 and not (prev_t < 0.2 and clamped >= 1.0) for _, prev_t, _ in scheduled):
            continue
        scheduled.append((path, clamped, vol_db))
        if len(scheduled) >= 8:
            break
    return scheduled


def _run_sound_mix(
    narration_path: Path,
    music_track: Path,
    output_path: Path,
    duration_s: float,
    sfx_events: list[tuple[Path, float, int]],
) -> tuple[bool, str]:
    music_db = float(getattr(settings, "MUSIC_VOLUME_DB", -22.0))
    fade_out_start = max(0.1, duration_s - 2.2)

    cmd = ["ffmpeg", "-y", "-i", str(narration_path), "-stream_loop", "-1", "-i", str(music_track)]
    for sfx_path, _, _ in sfx_events:
        cmd.extend(["-i", str(sfx_path)])

    filter_parts = [
        "[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,asplit=2[voice_main][voice_sc]",
        (
            f"[1:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"atrim=0:{duration_s:.3f},asetpts=PTS-STARTPTS,"
            f"volume={music_db:.1f}dB,afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.3f}:d=2.2[mus_fade]"
        ),
        "[mus_fade][voice_sc]sidechaincompress=threshold=0.025:ratio=3.5:attack=25:release=280[mus_ducked]",
    ]
    mix_inputs = ["[voice_main]", "[mus_ducked]"]
    for idx, (_sfx_path, t_sec, vol_db) in enumerate(sfx_events, start=2):
        delay_ms = max(0, int(round(t_sec * 1000)))
        lbl = f"sfx{idx}"
        filter_parts.append(
            f"[{idx}:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,"
            f"volume={vol_db}dB,adelay={delay_ms}|{delay_ms}[{lbl}]"
        )
        mix_inputs.append(f"[{lbl}]")

    # duration=first conserva la voz completa. -t tras loudnorm cortaría el último bloque parcial.
    filter_parts.append(
        f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:dropout_transition=2:normalize=0,"
        "loudnorm=I=-14:LRA=7:TP=-2.5,aresample=48000,asetpts=N/SR/TB[aout]"
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # El montaje usa WAV sin pérdidas. Conservar exportación directa para otros consumidores.
    suffix = output_path.suffix.lower()
    codec = {".wav": "pcm_s24le", ".mp3": "libmp3lame"}.get(suffix, "aac")
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[aout]",
        "-ar", "48000", "-c:a", codec,
        *([] if suffix == ".wav" else ["-b:a", "192k"]),
        str(output_path),
    ])

    res = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace",
                         timeout=max(60, duration_s * 2))
    ok = res.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    return ok, res.stderr[-250:]


def mix_narration_with_sound_design(
    narration_path: Path,
    output_path: Path,
    mood: str = "epic_history",
    quick_open_at: Optional[float] = 1.15,
    chapter_times: Optional[list[float]] = None,
    transition_times: Optional[list[float]] = None,
    closing_at: Optional[float] = None,
    callout_times: Optional[list[float]] = None,
) -> Path:
    """
    Mezcla la narración con cama musical evolutiva, micro-SFX cinematográficos y ducking automático
    (sidechaincompress) manteniendo la normalización a -14 LUFS.
    """
    if not getattr(settings, "ENABLE_BACKGROUND_MUSIC", True):
        return narration_path
    if not narration_path.exists():
        return narration_path

    ensure_default_sound_assets()
    music_track = _select_music_track(mood)
    if not music_track or not music_track.exists():
        return narration_path

    duration_s = _probe_duration(narration_path)
    if duration_s <= 0.5:
        return narration_path

    sfx_events = _collect_sfx_events(
        duration_s, quick_open_at, chapter_times, transition_times, closing_at, callout_times=callout_times
    )
    music_db = float(getattr(settings, "MUSIC_VOLUME_DB", -22.0))
    try:
        ok, err_tail = _run_sound_mix(narration_path, music_track, output_path, duration_s, sfx_events)
        if not ok and sfx_events:
            logger.warning("Reintentando mezcla sonora sin micro-SFX ({})...", err_tail)
            ok, err_tail = _run_sound_mix(narration_path, music_track, output_path, duration_s, [])
        if ok:
            logger.info(
                "Diseño sonoro aplicado (mood='{}', música={:.0f} dB, {} micro-SFX, sidechain ducking).",
                mood, music_db, len(sfx_events),
            )
            return output_path
        logger.warning("No se pudo mezclar música ambiental (usando narración pura): {}", err_tail)
    except Exception as e:
        logger.warning("Error en diseño sonoro (usando narración pura): {}", e)
    return narration_path

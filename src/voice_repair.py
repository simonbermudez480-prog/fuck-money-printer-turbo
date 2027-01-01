"""Regraba solo el pasaje que la voz omitió o alteró y lo inserta en la toma original."""
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from typing import Callable, List, Sequence

from pydub import AudioSegment
from pydub.silence import detect_silence

from src.audio_processor import NarrationError, Passage, transcribe_audio_with_whisper, validate_narration
from src.logger import logger
from src.script_generator import Scene

SILENCE_DB = -45
PAUSE_MS = 450  # pausa habitual de la voz entre dos frases


def _trim(clip: AudioSegment, start: bool = True, end: bool = True) -> AudioSegment:
    """Quita el silencio de los extremos indicados."""
    quiet = detect_silence(clip, min_silence_len=60, silence_thresh=SILENCE_DB, seek_step=5)
    a = quiet[0][1] if start and quiet and quiet[0][0] == 0 else 0
    b = quiet[-1][0] if end and quiet and quiet[-1][1] >= len(clip) - 5 else len(clip)
    return clip[a:b] if b > a else clip[:0]


def _level(clip: AudioSegment) -> float:
    """Nivel habitual de la voz, sin contar las pausas."""
    voiced = [db for i in range(0, len(clip), 200) if (db := clip[i:i + 200].dBFS) > SILENCE_DB]
    return median(voiced) if voiced else clip.dBFS


def _join(clips: Sequence[AudioSegment], rate: int) -> AudioSegment:
    joined = AudioSegment.empty()
    for clip in filter(len, clips):
        if len(joined):
            joined += AudioSegment.silent(PAUSE_MS, frame_rate=rate)
        joined += clip.fade_in(8).fade_out(8)
    return joined


def _cut_point(take: AudioSegment, pause: tuple[float, float]) -> int:
    """Centro de la pausa real más próxima; las marcas de Whisper se desvían unas décimas."""
    target = round(sum(pause) * 500)
    lo = max(0, target - 700)
    quiet = detect_silence(take[lo:target + 700], min_silence_len=120, silence_thresh=SILENCE_DB, seek_step=5)
    return min((lo + (a + b) // 2 for a, b in quiet), key=lambda ms: abs(ms - target), default=target)


def add_pauses(audio_path: Path, scenes: Sequence[Scene], after: Sequence[int], ms: int) -> None:
    """Alarga el silencio al final de esas escenas ya alineadas (índices desde 0), sin tocar la voz."""
    take = AudioSegment.from_file(audio_path)
    for n in sorted(after, reverse=True):  # de atrás hacia delante, para que las marcas anteriores sigan valiendo
        cut = _cut_point(take, (scenes[n].end_time, scenes[n].end_time))
        take = take[:cut] + AudioSegment.silent(ms, frame_rate=take.frame_rate) + take[cut:]
    longer = audio_path.with_name("con_pausas.mp3")
    take.export(longer, format="mp3", bitrate="192k", parameters=["-ar", "48000"]).close()
    longer.replace(audio_path)


def _record_passage(scenes: List[Scene], record: Callable[[List[Scene], Path], object], folder: Path) -> AudioSegment:
    """Graba el pasaje completo y, si vuelve a fallar, frase a frase: así la voz no puede saltar de una a otra."""
    error: Exception = NarrationError("Pasaje sin grabar.")
    for parts in ([scenes], [[scene] for scene in scenes]):
        try:
            clips = []
            for n, part in enumerate(parts):
                path = folder / f"passage_{len(parts)}_{n}.mp3"
                record(part, path)
                # Un nombre mal oído pesa mucho en una frase corta; las omisiones se siguen rechazando.
                validate_narration(part, transcribe_audio_with_whisper(path), min_ratio=0.5)
                clips.append(_trim(AudioSegment.from_file(path)))
            return _join(clips, clips[0].frame_rate)
        except NarrationError as exc:
            error = exc
            logger.warning("El pasaje regrabado tampoco es válido: {}", exc)
    raise error


def repair_narration(audio_path: Path, scenes: List[Scene], passages: Sequence[Passage],
                     record: Callable[[List[Scene], Path], object]) -> None:
    """
    Sustituye en `audio_path` los pasajes dañados. `record(escenas, destino)` debe usar la misma voz de la toma.
    Si algo falla, la toma original queda intacta.
    """
    take = AudioSegment.from_file(audio_path)
    with TemporaryDirectory(dir=audio_path.parent) as tmp:
        # De atrás hacia delante, para que las marcas anteriores sigan siendo válidas.
        for passage in sorted(passages, reverse=True, key=lambda p: p.first):
            patch = _record_passage(scenes[passage.first:passage.last + 1], record, Path(tmp))
            before = take[:_cut_point(take, passage.start)] if passage.first else take[:0]
            after = take[_cut_point(take, passage.end):] if passage.end else take[:0]
            patch = patch.set_frame_rate(take.frame_rate).set_channels(take.channels)
            gain = _level(take) - _level(patch)
            patch = patch.apply_gain(min(gain, -1.0 - patch.max_dBFS))
            take = _join([_trim(before, start=False), patch, _trim(after, end=False)], take.frame_rate)
        repaired = Path(tmp) / "narration.mp3"
        take.export(repaired, format="mp3", bitrate="192k", parameters=["-ar", "48000"]).close()
        repaired.replace(audio_path)

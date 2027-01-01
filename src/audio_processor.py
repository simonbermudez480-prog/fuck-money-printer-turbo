"""
Módulo de Procesamiento de Audio, Detección de Silencios y Alineación Temporal.
Utiliza:
1. faster-whisper para transcripción local con timestamps por palabra y segmento.
2. pydub para análisis de duración y detección de pausas/silencios naturales.
3. Alineación léxica global entre el guion original y Whisper (sin deriva por números).
4. Exportación de subtítulos sin solapamientos en .srt y .ass karaoke dinámico.
"""
import difflib
import json
import math
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from pydub import AudioSegment
from pydub.exceptions import CouldntDecodeError
from pydub.silence import detect_silence

from src.config import settings
from src.logger import logger
from src.script_generator import Scene

_SENTENCE_ENDINGS = (".", "!", "?", ":", ";", "—", "...")
_NO_BREAK_AFTER = {
    "el", "la", "los", "las", "un", "una", "unos", "unas",
    "de", "del", "al", "a", "en", "con", "por", "para",
    "sin", "sobre", "entre", "hacia", "desde", "y", "e",
    "o", "u", "ni", "que", "su", "sus", "mi", "mis", "tu",
    "tus", "se", "le", "les", "lo", "nos", "no", "muy",
    "mas", "como", "pero",
}
_LIGHT_CONNECTORS = {
    "el", "la", "los", "las", "un", "una", "de", "del", "al", "a",
    "en", "con", "por", "para", "pero", "que", "y", "e", "o", "u",
    "su", "sus", "se", "le", "lo", "es", "fue", "son", "sin", "como", "no",
}


def format_timestamp_srt(seconds: float) -> str:
    """Convierte segundos a formato estándar SRT: HH:MM:SS,mmm."""
    if seconds < 0:
        seconds = 0
    minutes, ms = divmod(round(seconds * 1000), 60000)
    hrs, mins = divmod(minutes, 60)
    secs, millis = divmod(ms, 1000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"


def _format_timestamp_ass(seconds: float) -> str:
    """Convierte segundos a formato ASS H:MM:SS.cc."""
    seconds = max(0.0, seconds)
    minutes, cs = divmod(round(seconds * 100), 6000)
    hrs, mins = divmod(minutes, 60)
    secs, fraction = divmod(cs, 100)
    return f"{hrs}:{mins:02d}:{secs:02d}.{fraction:02d}"


def get_audio_info_and_silences(
    audio_path: Path,
    min_silence_len_ms: int = 250,
    silence_thresh_offset_db: float = 14.0,
) -> Tuple[float, List[Tuple[float, float]]]:
    """
    Analiza el archivo de audio con pydub.
    Devuelve la duración total en segundos y la lista de intervalos de silencio [(start_s, end_s)].
    """
    logger.info("Analizando propiedades acústicas y silencios de: {}", audio_path)
    audio = AudioSegment.from_file(str(audio_path))
    total_duration_s = len(audio) / 1000.0

    silence_thresh = audio.dBFS - silence_thresh_offset_db
    silence_thresh = max(silence_thresh, -50.0)

    silences_ms = detect_silence(
        audio,
        min_silence_len=min_silence_len_ms,
        silence_thresh=silence_thresh,
        seek_step=5,
    )

    silences_s = [(start / 1000.0, end / 1000.0) for start, end in silences_ms]
    logger.info(
        "Duración total del audio: {:.2f}s | Silencios/pausas detectadas: {}",
        total_duration_s,
        len(silences_s),
    )
    return total_duration_s, silences_s


def transcribe_audio_with_whisper(audio_path: Path) -> List[Dict[str, Any]]:
    """
    Ejecuta transcripción local rápida usando faster-whisper con marcas por palabra.
    """
    beam_size = getattr(settings, "WHISPER_BEAM_SIZE", 1)
    logger.info(
        "Iniciando transcripción con faster-whisper (Modelo: {}, Device: {}, Beam: {})...",
        settings.WHISPER_MODEL,
        settings.WHISPER_DEVICE,
        beam_size,
    )
    from faster_whisper import WhisperModel

    compute_type = "int8" if settings.WHISPER_DEVICE == "cpu" else "float16"
    model = WhisperModel(
        settings.WHISPER_MODEL,
        device=settings.WHISPER_DEVICE,
        compute_type=compute_type,
    )

    segments, info = model.transcribe(
        str(audio_path),
        language="es",
        word_timestamps=True,
        beam_size=beam_size,
        condition_on_previous_text=False,
        vad_filter=True,
    )

    extracted_segments = []
    for seg in segments:
        words = []
        if seg.words:
            for w in seg.words:
                words.append({
                    "word": w.word.strip(),
                    "start": float(w.start),
                    "end": float(w.end),
                    "probability": float(w.probability or 0),
                })
        extracted_segments.append({
            "text": seg.text.strip(),
            "start": float(seg.start),
            "end": float(seg.end),
            "words": words,
        })

    logger.success(
        "Transcripción finalizada (Idioma detectado: {}, confianza: {:.2f}, segmentos: {})",
        info.language,
        info.language_probability,
        len(extracted_segments),
    )
    return extracted_segments


def _clean_word(word: str) -> str:
    """Normaliza a minúsculas, sin tildes ni puntuación, para matching léxico robusto."""
    decomposed = unicodedata.normalize("NFKD", word or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^\w]", "", stripped.lower())


def _extract_whisper_words(whisper_segments: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    all_words: List[Dict[str, Any]] = []
    for seg in whisper_segments:
        if seg.get("words"):
            all_words.extend(seg["words"])
    return all_words


class Passage(NamedTuple):
    """Escenas (índices desde 0) que hay que regrabar y las pausas de la toma donde se puede cortar, en segundos."""
    first: int
    last: int
    start: Tuple[float, float]
    end: Optional[Tuple[float, float]]  # None: hasta el final de la toma


class NarrationError(ValueError):
    """Audio no apto para interpolar marcas sobre el guion. Con `passages`, el daño está localizado y es reparable."""

    def __init__(self, message: str, passages=()):
        super().__init__(message)
        self.passages: Tuple[Passage, ...] = tuple(passages)


_NUMBER_WORD = re.compile(
    r"cero|uno|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|trece|catorce|quince|"
    r"dieci(?:seis|siete|ocho|nueve)|veinte|veinti(?:un[oa]?|dos|tres|cuatro|cinco|seis|siete|ocho|nueve)|"
    r"treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|cien|ciento|quinient[oa]s|"
    r"(?:dos|tres|cuatro|seis|sete|ocho|nove)cient[oa]s|mil|millon(?:es)?"
)


def _fold_numbers(tokens: list[str]) -> list[tuple[str, int]]:
    """Comparar cifras con su locución sin eximir el resto. Cada elemento conserva la posición de su primera palabra."""
    result: list[tuple[str, int]] = []
    for i, word in enumerate(tokens):
        in_number = bool(result) and result[-1][0] == "#"
        if word.isdigit():
            result.append(("#", i))
        elif _NUMBER_WORD.fullmatch(word):
            if not in_number:
                result.append(("#", i))
        elif not (word == "y" and in_number and i + 1 < len(tokens) and _NUMBER_WORD.fullmatch(tokens[i + 1])):
            result.append((word, i))
    return result


_NEGATIONS = {"no", "nunca", "ni", "sin", "jamas", "tampoco"}


def _suspects(opcodes: list[tuple], expected: list[str], actual: list[str], raw: list[tuple], script_at: list[int], words: list[dict], voice_at: list[int]) -> list[dict]:
    """
    Palabras sueltas que no se parecen a las del guion, o una negación que falta. Whisper también oye mal: no se rechaza la toma,
    se señala el segundo para que alguien lo escuche.
    """
    found = []
    for op, i, end_i, j, end_j in opcodes:
        if op == "replace" and end_i - i == end_j - j:
            # Con la palabra anterior: «el lago» y «el agua» se oyen casi igual, y no es un error de la voz.
            near = lambda said, k: "".join(said[max(0, k - 1):k + 1])
            pairs = [(i + k, j + k) for k in range(end_i - i) if min(len(expected[i + k]), len(actual[j + k])) >= 4
                     and difflib.SequenceMatcher(None, near(expected, i + k), near(actual, j + k)).ratio() < 0.6]
        else:
            pairs = [(k, None) for k in range(i, end_i) if expected[k] in _NEGATIONS] if op == "delete" else []
        for k, n in pairs:
            said, scene = raw[script_at[k]]
            at = words[voice_at[n if n is not None else min(j, len(actual) - 1)]]["start"]
            found.append({"scene": scene + 1, "said": said.strip(".,;:¿?¡!«»\"'()"), "heard": words[voice_at[n]]["word"].strip(" .,;:¿?¡!") if n is not None else "", "at": round(at, 2)})
    return found


def _damaged_passages(faults: list[tuple], opcodes: list[tuple], owner: list[int], spans: list[tuple]) -> list[Passage]:
    """
    Amplía cada fallo a frases completas y busca las pausas que lo separan de las frases sanas.
    `owner` es la escena de cada palabra del guion; `spans`, el inicio y el fin de cada palabra oída.
    """
    heard: list[Optional[int]] = [None] * len(owner)
    for op, i, end_i, j, end_j in opcodes:
        for k in range(i, end_i) if end_j > j else ():
            heard[k] = j + (k - i if op == "equal" else (k - i) * (end_j - j) // (end_i - i))

    ranges: list[list[int]] = []
    for _, i, end_i, _, _ in faults:
        first = owner[min(i, len(owner) - 1)]
        last = owner[end_i - 1] if end_i > i else first
        if ranges and first <= ranges[-1][1] + 1:
            ranges[-1][1] = max(ranges[-1][1], last)
        else:
            ranges.append([first, last])

    passages = []
    for first, last in ranges:
        before = max((heard[k] for k, s in enumerate(owner) if s < first and heard[k] is not None), default=None)
        after = min((heard[k] for k, s in enumerate(owner) if s > last and heard[k] is not None), default=None)
        passages.append(Passage(
            first, last,
            (0.0, 0.0) if before is None else (spans[before][1], spans[min(before + 1, len(spans) - 1)][0]),
            None if after is None else (spans[max(after - 1, 0)][1], spans[after][0]),
        ))
    return passages


def validate_narration(scenes: List[Scene], segments: list[dict], min_ratio: float = 0.68) -> dict:
    raw = [(w, n) for n, s in enumerate(scenes) for w in s.narration_text.split() if _clean_word(w)]
    expected = [_clean_word(w) for w, _ in raw]
    words = []
    actual = []
    try:
        for segment in segments:
            if segment.get("text", "").strip() and not segment.get("words"):
                raise NarrationError("Segmento de voz sin marcas de palabra.")
            for w in segment.get("words") or []:
                token = _clean_word(w["word"])
                if not token:
                    continue
                start, end = w["start"], w["end"]
                if not (math.isfinite(start) and math.isfinite(end) and 0 <= start <= end):
                    raise NarrationError("Marcas temporales de voz inválidas.")
                if words and (start < words[-1]["start"] or end < words[-1]["end"]
                              or start - words[-1]["end"] > 3):
                    raise NarrationError("Transcripción desordenada o con una pausa excesiva.")
                words.append(w)
                actual.append(token)
    except (AttributeError, KeyError, TypeError, OverflowError) as exc:
        raise NarrationError("Formato de transcripción no verificable.") from exc
    if not expected or not actual or words[-1]["end"] <= words[0]["start"]:
        raise NarrationError("Sin guion o transcripción verificable.")
    # Whisper puede devolver cifras aunque el guion las escriba con letras, y al revés.
    folded = any(w.isdigit() for w in expected + actual)
    script_items = _fold_numbers(expected) if folded else [(w, k) for k, w in enumerate(expected)]
    voice_items = _fold_numbers(actual) if folded else [(w, k) for k, w in enumerate(actual)]
    expected, actual = [w for w, _ in script_items], [w for w, _ in voice_items]
    script_at = [k for _, k in script_items] + [len(raw)]
    voice_at = [k for _, k in voice_items] + [len(words)]
    matcher = difflib.SequenceMatcher(None, expected, actual, autojunk=False)
    # No usar la alineación interpolada: ya habría ocultado la voz ajena al guion.
    if matcher.ratio() < min_ratio:
        raise NarrationError("La transcripción difiere demasiado del guion.")
    faults = []
    for op, i, end_i, j, end_j in matcher.get_opcodes():
        if op == "equal":
            continue
        missing = " ".join(w for w, _ in raw[script_at[i]:script_at[end_i]])
        added = " ".join(w["word"] for w in words[voice_at[j]:voice_at[end_j]])
        extra = end_j - j - (end_i - i)
        boundary = i == 0 or end_i == len(expected)
        question = end_i == len(expected) and scenes[-1].narration_text.rstrip().endswith("?")
        if question and op == "delete" and end_i - i >= 2:
            problem = f"Falta la pregunta de cierre: «{missing}»"
        elif question and op == "insert" and end_j - j >= 2 and actual[j:end_j] == expected[-(end_j - j):]:
            problem = f"Pregunta de cierre repetida: «{added}»"
        elif extra >= (3 if boundary else 8):
            problem = f"Locución con instrucciones, repeticiones o palabras añadidas: «{added}»"
        elif -extra >= (3 if boundary else 7):
            problem = f"Falta un fragmento de la narración: «{missing}»"
        elif boundary and max(end_i - i, end_j - j) >= 5:
            problem = f"El inicio o cierre de la locución no corresponde al guion: «{added}»"
        else:
            continue
        faults.append((problem, i, end_i, j, end_j))
    if faults:
        spans = [(words[a]["start"], words[b - 1]["end"]) for a, b in zip(voice_at, voice_at[1:])]
        passages = _damaged_passages(faults, matcher.get_opcodes(), [raw[k][1] for k in script_at[:-1]], spans)
        where = ", ".join(f"{p.first + 1}-{p.last + 1}" if p.last > p.first else str(p.first + 1) for p in passages)
        label = "escena" if len(passages) == 1 and passages[0].first == passages[0].last else "escenas"
        raise NarrationError(f"{'; '.join(f[0] for f in faults)} ({label} {where}).", passages)
    if words[0]["start"] > 2.0:
        raise NarrationError("La primera frase empieza demasiado tarde.")
    return {"similarity": round(matcher.ratio(), 3), "first_word_s": words[0]["start"],
            "last_word_s": words[-1]["end"], "words": len(words),
            "suspects": _suspects(matcher.get_opcodes(), expected, actual, raw, script_at, words, voice_at)}


def _align_all_script_words(
    scenes: List[Scene],
    whisper_segments: List[Dict[str, Any]],
    total_duration: float,
) -> List[List[Dict[str, Any]]]:
    """
    Alinea globalmente todas las palabras del guion contra las marcas temporales de Whisper.
    Evita la deriva acumulada cuando hay años/números (ej. '1823' -> varias palabras habladas)
    y evita fugas entre fronteras de escena.
    """
    all_whisper = _extract_whisper_words(whisper_segments)
    flat_items: List[Dict[str, Any]] = []
    per_scene_counts: List[int] = []

    for s_idx, sc in enumerate(scenes):
        raw_words = (sc.narration_text or "").strip().split()
        per_scene_counts.append(len(raw_words))
        for w in raw_words:
            flat_items.append({
                "scene_idx": s_idx,
                "text": w,
                "norm": _clean_word(w),
                "start": None,
                "end": None,
            })

    if not flat_items:
        return [[] for _ in scenes]

    if all_whisper:
        norm_script = [item["norm"] for item in flat_items]
        norm_wh = [_clean_word(w.get("word", "")) for w in all_whisper]
        matcher = difflib.SequenceMatcher(None, norm_script, norm_wh, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    flat_items[i]["start"] = float(all_whisper[j]["start"])
                    flat_items[i]["end"] = float(all_whisper[j]["end"])
            elif tag == "replace" and j2 > j1 and i2 > i1:
                span_start = float(all_whisper[j1]["start"])
                span_end = max(span_start + 0.12, float(all_whisper[j2 - 1]["end"]))
                weights = [
                    max(len(flat_items[i]["norm"]) * (2 if flat_items[i]["norm"].isdigit() else 1), 3)
                    for i in range(i1, i2)
                ]
                total_w = max(sum(weights), 1)
                cursor = span_start
                span_dur = span_end - span_start
                for w_val, i in zip(weights, range(i1, i2)):
                    frac = w_val / total_w
                    flat_items[i]["start"] = cursor
                    cursor += frac * span_dur
                    flat_items[i]["end"] = cursor

    # Interpolación monótona para huecos sin timestamp (ej. delete en SequenceMatcher o sin Whisper)
    safe_total = max(total_duration, 0.5)
    n_items = len(flat_items)
    idx = 0
    while idx < n_items:
        if flat_items[idx]["start"] is not None:
            idx += 1
            continue
        gap_start = idx
        while idx < n_items and flat_items[idx]["start"] is None:
            idx += 1
        gap_end = idx  # exclusivo

        left_t = flat_items[gap_start - 1]["end"] if gap_start > 0 else 0.0
        right_t = flat_items[gap_end]["start"] if gap_end < n_items else safe_total
        if right_t <= left_t:
            right_t = min(safe_total, left_t + 0.25 * (gap_end - gap_start))

        weights = [
            max(len(flat_items[k]["norm"]) * (2 if flat_items[k]["norm"].isdigit() else 1), 3)
            for k in range(gap_start, gap_end)
        ]
        total_w = max(sum(weights), 1)
        span = max(0.08 * (gap_end - gap_start), right_t - left_t)
        cursor = left_t
        for w_val, k in zip(weights, range(gap_start, gap_end)):
            step = (w_val / total_w) * span
            flat_items[k]["start"] = cursor
            cursor += step
            flat_items[k]["end"] = cursor

    # Garantizar monotonicidad estricta y límites dentro de [0, safe_total]
    prev_end = 0.0
    for item in flat_items:
        s = max(prev_end, float(item["start"] or 0.0))
        e = max(s + 0.06, float(item["end"] or (s + 0.15)))
        if e > safe_total:
            e = safe_total
            s = min(s, max(0.0, e - 0.04))
        item["start"] = round(s, 3)
        item["end"] = round(e, 3)
        prev_end = e

    grouped: List[List[Dict[str, Any]]] = [[] for _ in scenes]
    for item in flat_items:
        grouped[item["scene_idx"]].append({"text": item["text"], "start": item["start"], "end": item["end"]})
    return grouped


def _find_best_silence_cut(
    target_time: float,
    silences: List[Tuple[float, float]],
    min_bound: float,
    max_bound: float,
    window: float = 0.45,
) -> float:
    """Busca un silencio cercano al corte ideal respetando los límites válidos de la escena."""
    best_cut = target_time
    best_dist = float("inf")
    for start, end in silences:
        mid = (start + end) / 2.0
        if (target_time - window) <= mid <= (target_time + window) and min_bound <= mid <= max_bound:
            dist = abs(mid - target_time)
            if dist < best_dist:
                best_dist = dist
                best_cut = mid
    return min(max(best_cut, min_bound), max_bound)


def align_scenes(
    scenes: List[Scene],
    whisper_segments: List[Dict[str, Any]],
    silences: List[Tuple[float, float]],
    total_duration: float,
) -> List[Scene]:
    """
    Sincroniza la lista de escenas del guion con los timestamps globales de Whisper y silencios de pydub.
    Calcula start_time, end_time y duration exactos para cada escena sin deriva por números.
    """
    logger.info("Alineando {} escenas con alineación léxica global...", len(scenes))
    if not scenes:
        return []

    num_scenes = len(scenes)
    all_words = _extract_whisper_words(whisper_segments)

    if not all_words:
        logger.warning("No se obtuvieron palabras individuales de Whisper. Usando alineación proporcional.")
        total_chars = sum(max(len(s.narration_text), 1) for s in scenes)
        current_time = 0.0
        for idx, scene in enumerate(scenes):
            ratio = max(len(scene.narration_text), 1) / max(total_chars, 1)
            duration = ratio * total_duration
            scene.start_time = round(current_time, 3)
            scene.end_time = round(total_duration if idx == num_scenes - 1 else current_time + duration, 3)
            scene.duration = round(scene.end_time - scene.start_time, 3)
            current_time = scene.end_time
        return scenes

    grouped_words = _align_all_script_words(scenes, whisper_segments, total_duration)
    current_start = 0.0

    for idx, scene in enumerate(scenes):
        scene.start_time = round(current_start, 3)
        if idx == num_scenes - 1:
            scene.end_time = round(total_duration, 3)
            scene.duration = round(scene.end_time - scene.start_time, 3)
            break

        curr_words = grouped_words[idx]
        next_words = grouped_words[idx + 1]
        if curr_words and next_words:
            last_end = curr_words[-1]["end"]
            next_start = next_words[0]["start"]
            raw_cut = (last_end + next_start) / 2.0 if next_start >= last_end else last_end
        elif curr_words:
            raw_cut = curr_words[-1]["end"]
        else:
            raw_cut = ((idx + 1) / num_scenes) * total_duration

        min_allowed = current_start + 1.0
        max_allowed = max(min_allowed, total_duration - (num_scenes - idx - 1) * 1.0)
        actual_cut = _find_best_silence_cut(raw_cut, silences, min_allowed, max_allowed)

        scene.end_time = round(actual_cut, 3)
        scene.duration = round(scene.end_time - scene.start_time, 3)
        current_start = scene.end_time

    for sc in scenes:
        logger.info(
            "Escena #{:02d}: [{:6.2f}s -> {:6.2f}s] (Duración: {:5.2f}s) | '{}...'",
            sc.scene_id,
            sc.start_time or 0.0,
            sc.end_time or 0.0,
            sc.duration or 0.0,
            sc.narration_text[:35],
        )

    return scenes


def align_scene_script_words(
    narration_text: str,
    scene_start: float,
    scene_end: float,
    whisper_words: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Alinea las palabras de una escena contra palabras de Whisper dentro de su ventana temporal.
    Conservada por compatibilidad con llamadas directas y pruebas unitarias.
    """
    fake_scene = Scene(
        scene_id=1,
        narration_text=narration_text,
        visual_prompt="",
        start_time=scene_start,
        end_time=scene_end,
        duration=max(0.5, scene_end - scene_start),
    )
    shifted = [
        {
            "word": w.get("word", ""),
            "start": max(0.0, float(w.get("start", scene_start)) - scene_start),
            "end": max(0.05, float(w.get("end", scene_start + 0.2)) - scene_start),
        }
        for w in whisper_words
    ]
    aligned = _align_all_script_words([fake_scene], [{"words": shifted}], max(0.5, scene_end - scene_start))[0]
    for item in aligned:
        item["start"] = round(scene_start + item["start"], 3)
        item["end"] = round(scene_start + item["end"], 3)
    return aligned


def curly(token: str) -> str:
    """Comillas tipográficas: 'Ifigenia' se escribe “Ifigenia”."""
    return re.sub(r"(?<=[^\W_])[\"'](?=\W*$)|(?<=[^\W_][.,;:!?])[\"'](?=\W*$)", "”", re.sub(r"^([¿¡(]*)[\"'](?=\w)", r"\1“", token))


def _clean_display_chunk(words: List[Dict[str, Any]]) -> List[str]:
    """
    Limpia comas o punto y coma colgantes al final de un bloque visual en .ass
    sin alterar nunca el .srt Ground-Truth ni la puntuación interna (ej. '3,5').
    """
    texts = [curly(str(w.get("text", "")).strip()) for w in words]
    if texts and texts[-1].endswith((",", ";")) and len(texts[-1]) > 1:
        texts[-1] = texts[-1].rstrip(",;")
    return texts


def _chunk_aligned_words(aligned_words: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """
    Agrupa palabras en bloques ágiles de 2–4 palabras para lectura móvil sin solapamientos
    ni preposiciones/artículos colgados al final.
    """
    chunks: List[List[Dict[str, Any]]] = []
    current_chunk: List[Dict[str, Any]] = []
    total = len(aligned_words)

    for idx, w_info in enumerate(aligned_words):
        current_chunk.append(w_info)
        txt = w_info["text"].strip()
        norm_txt = _clean_word(txt)
        next_norm = _clean_word(aligned_words[idx + 1]["text"]) if idx + 1 < total else ""

        ends_sentence = txt.endswith(_SENTENCE_ENDINGS)
        ends_comma = txt.endswith(",")
        char_len = sum(len(w["text"]) for w in current_chunk)

        should_break = False
        if ends_sentence:
            should_break = True
        elif ends_comma and len(current_chunk) >= 2:
            should_break = True
        elif len(current_chunk) >= 4:
            should_break = True
        elif (
            len(current_chunk) == 3
            and norm_txt not in _NO_BREAK_AFTER
            and (char_len >= 17 or next_norm in _NO_BREAK_AFTER)
        ):
            should_break = True

        if should_break:
            chunks.append(current_chunk)
            current_chunk = []

    if current_chunk:
        chunks.append(current_chunk)
    return chunks


def _build_non_overlapping_blocks(
    scenes: List[Scene],
    whisper_segments: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Construye bloques cronológicos de subtítulos a partir de la alineación global del guion,
    garantizando cero solapamientos tanto entre bloques como entre palabras internas.
    """
    if not scenes:
        return []

    all_wh = _extract_whisper_words(whisper_segments)
    est_total = max(
        scenes[-1].end_time or 0.0,
        max((float(w.get("end", 0.0)) for w in all_wh), default=0.0),
        sum(sc.duration or 5.0 for sc in scenes),
    )

    if all_wh:
        grouped = _align_all_script_words(scenes, whisper_segments, est_total)
    else:
        grouped = []
        cursor = 0.0
        for sc in scenes:
            s_start = sc.start_time if sc.start_time is not None else cursor
            s_end = sc.end_time if sc.end_time is not None else (s_start + (sc.duration or 5.0))
            grouped.append(align_scene_script_words(sc.narration_text, s_start, s_end, []))
            cursor = s_end

    raw_blocks: List[Dict[str, Any]] = []
    for sc, scene_words in zip(scenes, grouped):
        if not scene_words:
            continue
        highlight_norm = " ".join(filter(None, map(_clean_word, (getattr(sc, "highlight_word", None) or "").split())))
        for chunk in _chunk_aligned_words(scene_words):
            text = " ".join(w["text"] for w in chunk).strip()
            if not text:
                continue
            raw_blocks.append({
                "start": float(chunk[0]["start"]),
                "end": float(chunk[-1]["end"]),
                "words": [dict(w) for w in chunk],
                "text": text,
                "highlight_norm": highlight_norm,
            })

    # Clamping estricto: ningún bloque puede solaparse con el siguiente
    gap = 0.02
    for i, blk in enumerate(raw_blocks):
        blk["start"] = max(0.0, round(blk["start"], 3))
        if i > 0 and blk["start"] < raw_blocks[i - 1]["end"] + gap:
            blk["start"] = round(raw_blocks[i - 1]["end"] + gap, 3)

        min_end = blk["start"] + 0.65
        desired_end = max(blk["end"], min_end)
        if i + 1 < len(raw_blocks):
            next_start = max(blk["start"] + 0.14, float(raw_blocks[i + 1]["start"]))
            max_allowed = round(next_start - gap, 3)
            blk["end"] = round(min(desired_end, max_allowed), 3)
            if blk["end"] <= blk["start"]:
                blk["end"] = round(blk["start"] + 0.12, 3)
        else:
            blk["end"] = round(min(desired_end, est_total), 3)
            if blk["end"] <= blk["start"]:
                raise NarrationError("La locución termina antes de los subtítulos.")

        # Ajustar marcas internas de cada palabra para que sean contiguas dentro de [blk.start, blk.end]
        words = blk["words"]
        b_start, b_end = blk["start"], blk["end"]
        b_span = max(0.08 * len(words), b_end - b_start)
        w_cur = b_start
        raw_durs = [max(0.06, float(w["end"]) - float(w["start"])) for w in words]
        raw_sum = max(sum(raw_durs), 0.01)
        for k, (w, r_dur) in enumerate(zip(words, raw_durs)):
            w["start"] = round(w_cur, 3)
            if k == len(words) - 1:
                w["end"] = round(b_end, 3)
            else:
                w_cur = min(b_end - 0.05 * (len(words) - 1 - k), w_cur + (r_dur / raw_sum) * b_span)
                w["end"] = round(max(w["start"] + 0.05, w_cur), 3)

    return raw_blocks


def generate_ground_truth_subtitles_srt(
    scenes: List[Scene],
    whisper_segments: List[Dict[str, Any]],
    output_path: Path,
) -> Path:
    """
    Genera subtítulos .srt desde el guion original alineado con Whisper, sin solapamientos.
    """
    logger.info("Generando subtítulos Ground-Truth desde guion original: {}", output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    blocks = _build_non_overlapping_blocks(scenes, whisper_segments)
    srt_entries = [
        f"{idx}\n{format_timestamp_srt(blk['start'])} --> {format_timestamp_srt(blk['end'])}\n{blk['text']}\n"
        for idx, blk in enumerate(blocks, start=1)
    ]

    output_path.write_text("\n".join(srt_entries), encoding="utf-8")
    logger.success("Subtítulos Ground-Truth .srt exportados exitosamente ({} bloques).", len(srt_entries))
    return output_path


def _escape_ass(text: str) -> str:
    return (text or "").replace("\\", "").replace("{", "(").replace("}", ")")


def generate_karaoke_subtitles_ass(
    scenes: List[Scene],
    whisper_segments: List[Dict[str, Any]],
    output_path: Path,
    aspect_ratio: str = "9:16",
) -> Path:
    """
    Genera subtítulos .ass que se leen con la voz: lo pronunciado, en marfil pleno; lo que falta, atenuado. El oro
    queda para la palabra clave y los años. Sin saltos de tamaño, con márgenes seguros en móvil y sin solapamientos.
    """
    logger.info("Generando subtítulos karaoke cinéticos .ass: {}", output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    is_vertical = aspect_ratio == "9:16"
    play_x, play_y = (1080, 1920) if is_vertical else (1920, 1080)
    if is_vertical:
        font_size, margin_v, margin_l, margin_r = 76, 450, 100, 100
    else:
        font_size, margin_v, margin_l, margin_r = 58, 85, 140, 140

    header = (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {play_x}\nPlayResY: {play_y}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Caption,Bahnschrift,{font_size},&H00EEF6FA,&H0062D4FF,&H000A0E12,&H88000000,-1,0,0,0,100,100,0.4,0,1,3.4,3.0,2,{margin_l},{margin_r},{margin_v},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    blocks = _build_non_overlapping_blocks(scenes, whisper_segments)
    events: List[str] = []
    for blk in blocks:
        words = blk["words"]
        keys = set((blk.get("highlight_norm") or "").split()) - _LIGHT_CONNECTORS
        display_texts = [_escape_ass(text) for text in _clean_display_chunk(words)]
        for active_idx, active_word in enumerate(words):
            parts = []
            for j, txt in enumerate(display_texts):
                if not txt:
                    continue
                norm = _clean_word(txt)
                color = "89CEF3" if norm in keys or re.fullmatch(r"\d{3,4}", norm) else "E9F8FF"
                parts.append(f"{{\\1c&H{color}&\\1a&H{'00' if j <= active_idx else '78'}&}}{txt}")
            halo = r"{\bord5\blur7\shad0\3c&H000000&\3a&H48&" + (r"\fad(80,0)}" if active_idx == 0 else "}")
            events.append(
                f"Dialogue: 0,{_format_timestamp_ass(active_word['start'])},{_format_timestamp_ass(active_word['end'])},"
                f"Caption,,0,0,0,,{halo}{' '.join(parts)}"
            )

    output_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    try:
        output_path.with_suffix(".blocks.json").write_text(
            json.dumps(blocks, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("No se pudo guardar el sidecar .blocks.json: {}", exc)
    logger.success("Subtítulos karaoke .ass exportados exitosamente ({} eventos).", len(events))
    return output_path


def generate_subtitles_srt(
    whisper_segments: List[Dict[str, Any]],
    output_path: Path,
    scenes: Optional[List[Scene]] = None,
) -> Path:
    """
    Genera el archivo de subtítulos .srt. Si se proporcionan las escenas del guion,
    utiliza alineación Ground-Truth (100% fiel al guion original y sin solapamientos).
    """
    if scenes:
        return generate_ground_truth_subtitles_srt(scenes, whisper_segments, output_path)

    logger.info("Generando archivo de subtítulos desde Whisper (fallback): {}", output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    raw_blocks = []
    for seg in whisper_segments:
        text = seg["text"].strip()
        words = seg.get("words", [])
        if words and len(words) > 5:
            for i in range(0, len(words), 4):
                chunk = words[i : i + 4]
                raw_blocks.append((float(chunk[0]["start"]), float(chunk[-1]["end"]), " ".join(w["word"] for w in chunk).strip()))
        else:
            raw_blocks.append((float(seg["start"]), float(seg["end"]), text))

    srt_entries = []
    prev_end = 0.0
    for idx, (c_start, c_end, c_text) in enumerate(raw_blocks, start=1):
        c_start = max(prev_end + 0.02 if idx > 1 else 0.0, c_start)
        c_end = max(c_start + 0.6, c_end)
        if idx < len(raw_blocks):
            next_s = float(raw_blocks[idx][0])
            if next_s > c_start + 0.14:
                c_end = min(c_end, next_s - 0.02)
        prev_end = c_end
        srt_entries.append(
            f"{idx}\n{format_timestamp_srt(c_start)} --> {format_timestamp_srt(c_end)}\n{c_text}\n"
        )

    output_path.write_text("\n".join(srt_entries), encoding="utf-8")
    logger.success("Subtítulos .srt exportados exitosamente ({} bloques).", len(srt_entries))
    return output_path


def process_audio_and_align(
    audio_path: Path,
    scenes: List[Scene],
    srt_output_path: Path = None,
    aspect_ratio: str = "9:16",
) -> Tuple[List[Scene], Path]:
    """
    Orquesta la extracción de timestamps, detección de silencios,
    alineación de escenas y generación de subtítulos .srt y .ass karaoke.
    """
    srt_dest = srt_output_path or settings.SUBTITLES_SRT_PATH

    try:
        total_duration, silences = get_audio_info_and_silences(audio_path)
    except CouldntDecodeError as exc:
        raise NarrationError("La locución no es un archivo de audio decodificable.") from exc
    if not math.isfinite(total_duration) or total_duration < max(1, len(scenes)):
        raise NarrationError("Duración de voz insuficiente.")
    # Whisper puede extender la primera/última marca sobre silencio o alucinar texto.
    if any(end - start > (2 if start <= 0.05 else 3)
           or (start == 0 and end >= total_duration) for start, end in silences):
        raise NarrationError("Silencio excesivo en la locución.")
    try:
        whisper_segments = transcribe_audio_with_whisper(audio_path)
    except (ValueError, TypeError, AttributeError) as exc:
        raise NarrationError("Whisper no pudo transcribir la locución.") from exc
    metrics = validate_narration(scenes, whisper_segments)
    if not -0.5 <= total_duration - metrics["last_word_s"] <= 3:
        raise NarrationError("El final de la transcripción no coincide con el audio.")
    srt_dest.parent.mkdir(parents=True, exist_ok=True)
    srt_dest.with_suffix(".voice.json").write_text(json.dumps(metrics), encoding="utf-8")

    aligned_scenes = align_scenes(scenes, whisper_segments, silences, total_duration)
    srt_file = generate_subtitles_srt(whisper_segments, srt_dest, scenes=aligned_scenes)
    if getattr(settings, "ENABLE_KARAOKE_SUBTITLES", True):
        generate_karaoke_subtitles_ass(
            aligned_scenes,
            whisper_segments,
            srt_dest.with_suffix(".ass"),
            aspect_ratio=aspect_ratio,
        )

    return aligned_scenes, srt_file

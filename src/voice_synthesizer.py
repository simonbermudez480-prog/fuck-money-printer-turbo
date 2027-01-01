"""
Módulo de Síntesis de Voz (TTS).
Soporta:
1. ElevenLabs API (voces ultra-realistas con eleven_multilingual_v2).
2. Fallback automático a Microsoft Edge-TTS (100% gratuito, sin API key, calidad neural en español).
"""
import asyncio
import re
import subprocess
import wave
from pathlib import Path
from typing import Optional, Dict
import requests

from pydub import AudioSegment

from src.config import settings
from src.logger import logger
from src.network import back_online

# Diccionario fonético especializado para narración documental en español
# Permite que las voces neurales pronuncien términos anglosajones, alemanes y científicos de forma natural
PHONETIC_DICTIONARY: Dict[str, str] = {
    # Segunda Guerra Mundial / Militar
    r"\bPearl\s+Harbor\b": "Pörl Járbor",
    r"\bBlitzkrieg\b": "Blitskrig",
    r"\bLuftwaffe\b": "Luftvafe",
    r"\bWehrmacht\b": "Vermajt",
    r"\bWinston\s+Churchill\b": "Uinston Chérchil",
    r"\bChurchill\b": "Chérchil",
    r"\bFranklin\s+(?:D\.\s+)?Roosevelt\b": "Franklin Rúsevelt",
    r"\bRoosevelt\b": "Rósevelt",
    r"\bOppenheimer\b": "Openjáimer",
    r"\bJ\.\s*Robert\s+Oppenheimer\b": "Robert Openjáimer",
    r"\bManhattan\s+Project\b": "Manjatan Proyekt",
    r"\bProyecto\s+Manhattan\b": "Proyecto Manjatan",
    r"\bAuschwitz\b": "Áushvits",
    r"\bD-Day\b": "Di-Dei",
    r"\bSpitfire\b": "Spitfáier",
    r"\bU-Boat\b": "U-Bot",
    r"\bReich\b": "Ráij",
    r"\bFührer\b": "Fíurer",
    r"\bStuka\b": "Stúka",
    r"\bPanzer\b": "Pánzer",
    # Ciencia / Multiverso / Cosmología
    r"\bBig\s+Bang\b": "Big Beng",
    r"\bQuantum\b": "Kuantum",
    r"\bSchrödinger\b": "Shrodinger",
    r"\bStephen\s+Hawking\b": "Stiven Jóquin",
    r"\bHawking\b": "Jóquin",
    r"\bAlbert\s+Einstein\b": "Albert Áinstain",
    r"\bEinstein\b": "Áinstain",
    r"\bHeisenberg\b": "Jaisenberg",
    r"\bNiels\s+Bohr\b": "Nils Bor",
    r"\bRichard\s+Feynman\b": "Ríchard Fáinman",
    r"\bFeynman\b": "Fáinman",
    r"\bHubble\b": "Jábol",
    r"\bJames\s+Webb\b": "Yeims Ueb",
    r"\bSpaceX\b": "Speis Eks",
    # Tecnología y términos universales
    r"\bHigh-tech\b": "Jai-tek",
    r"\bShockwave\b": "Shokueiv",
    r"\bStreaming\b": "Striming",
    r"\bSoftware\b": "Softuer",
    r"\bHardware\b": "Jarduer",
    # Nombres frecuentes en crónicas históricas
    r"\bWayuu\b": "Uayú",
    r"\bPoyais\b": "Poyáis",
    r"\bKoenigsegg\b": "Kénigseg",
    r"\bMacGregor\b": "MakGrégor",
    r"\bD\.?\s*B\.?\s*Cooper\b": "Di Bi Cúper",
    r"\bHollywood\b": "Jóliud",
    r"\bWaterloo\b": "Uáterlu",
    r"\bTuring\b": "Túring",
    r"\bLustig\b": "Lústig",
}


def _apply_phonetic_normalization(text: str) -> str:
    """
    Aplica adaptaciones fonéticas sutiles exclusivamente al flujo enviado al TTS
    para evitar que los términos en inglés/alemán suenen forzados o deformados.
    El texto original del guion y los subtítulos se conservan 100% intactos.
    """
    modified_text = text
    applied = []
    for pattern, replacement in PHONETIC_DICTIONARY.items():
        if re.search(pattern, modified_text, flags=re.IGNORECASE):
            modified_text = re.sub(pattern, replacement, modified_text, flags=re.IGNORECASE)
            applied.append(replacement)
    if applied:
        logger.info("Adaptación fonética aplicada a {} términos para dicción natural: {}", len(applied), applied[:4])
    return modified_text


_WARMTH = "highpass=f=80,equalizer=f=160:t=q:w=1.2:g=1.5,equalizer=f=3500:t=q:w=1:g=2.5"
VOICE_LUFS = -16
MAX_TEMPO = 1.12  # más deprisa empieza a notarse


def _tempo(words: int, seconds: float, pace: Optional[int]) -> float:
    """Cuánto acelerar una toma interpretada para que dure lo previsto: con tonos, la voz hace más pausas."""
    if not pace or words < 40 or seconds <= 0:
        return 1.0
    return round(min(MAX_TEMPO, max(1.0, pace / (words / seconds * 60))), 3)


def _loudness(path: Path, filters: str) -> float:
    """Sonoridad integrada tras aplicar esos filtros, en LUFS."""
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "0:a:0", "-af", f"{filters},ebur128=framelog=quiet", "-f", "null", "-"],
                         capture_output=True, timeout=120).stderr.decode(errors="replace")
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", log)
    if not found:
        raise RuntimeError("No se pudo medir el volumen de la locución.")
    return float(found[-1])


def _master_audio(input_path: Path, output_path: Path, gentle: bool = False, tempo: float = 1.0) -> bool:
    """
    Voz lista para el móvil: sin retumbos, con calidez y presencia, y al volumen de las redes. Con `gentle` no se iguala lo que la
    voz dijo más bajo a propósito: solo se acercan un poco los extremos y se sube todo a la vez.
    """
    mastering = settings.ENABLE_AUDIO_MASTERING
    temp_mastered = output_path.parent / f"mastered_{output_path.name}"
    if gentle and mastering:
        soft = f"{f'atempo={tempo},' if tempo != 1 else ''}{_WARMTH},acompressor=threshold=-24dB:ratio=1.5:attack=12:release=180"
        filter_chain = f"{soft},volume={VOICE_LUFS - _loudness(input_path, soft):.2f}dB,alimiter=limit=0.82:attack=4:release=60:level=disabled"
    else:
        filter_chain = f"{_WARMTH},acompressor=threshold=-18dB:ratio=3:attack=15:release=100,loudnorm=I=-14:LRA=7:TP=-1.5"

    # Sin masterización, remultiplexar MP3 para no recomprimirlo. Nunca
    # copiar a ciegas la respuesta del proveedor o renombrar un WAV a MP3.
    cmd = ["ffmpeg", "-y", "-v", "error", "-xerror", "-abort_on", "empty_output",
           "-i", str(input_path), "-map", "0:a:0"]
    if not mastering and input_path.suffix.lower() == ".mp3":
        cmd += ["-c:a", "copy"]
    else:
        if mastering:
            cmd += ["-af", filter_chain]
        cmd += ["-ar", "48000", "-c:a", "libmp3lame", "-b:a", "192k"]
    cmd += ["-f", "mp3", str(temp_mastered)]

    try:
        res = subprocess.run(cmd, capture_output=True, timeout=120)
        if res.returncode or not temp_mastered.is_file() or not temp_mastered.stat().st_size:
            raise RuntimeError("No se pudo convertir la locución a MP3: " + res.stderr.decode(errors="replace")[:250])
        temp_mastered.replace(output_path)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("No se pudo generar la locución MP3.") from exc
    finally:
        temp_mastered.unlink(missing_ok=True)
    return True


def _contents(text: str, turns: Optional[list[tuple[str, str]]], model_name: str):
    """
    Lo que se le manda a la voz. El tono va aparte del texto, tramo a tramo: dentro de él lo leería en voz alta. Los modelos
    anteriores a 3.8 no lo admiten y reciben solo el texto.
    """
    from google.genai import types

    version = re.match(r"gemini-(\d+)(?:\.(\d+))?", model_name)
    if not turns or not version or (int(version[1]), int(version[2] or 0)) < (3, 8):
        return text
    return [types.Content(role="user", parts=[types.Part(text=words, speech_metadata=types.SpeechMetadata(style=style) if style else None) for words, style in turns])]


def _synthesize_gemini_tts(text: str, output_path: Path, voice_name: str, model_name: str, turns: Optional[list[tuple[str, str]]] = None,
                          pace: Optional[int] = None, tempo: Optional[float] = None, info: Optional[dict] = None) -> bool:
    """Genera locución humana y expresiva utilizando Google Gemini TTS nativo."""
    logger.info("Iniciando síntesis de voz con Google Gemini TTS ({}, Voz: '{}')...", model_name, voice_name)
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options={"timeout": 120000 if turns else 60000})
    response = client.models.generate_content(
        model=model_name,
        contents=_contents(text, turns, model_name),
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                )
            ),
        ),
    )

    audio_bytes = None
    if response.parts:
        for p in response.parts:
            if p.inline_data and p.inline_data.data:
                audio_bytes = p.inline_data.data
                break

    if not audio_bytes:
        logger.error("Gemini TTS ({}) no devolvió datos de audio en la respuesta.", model_name)
        return False

    mime = (p.inline_data.mime_type or "").lower()
    mp3 = mime.startswith(("audio/mpeg", "audio/mp3")) or audio_bytes.startswith(b"ID3")
    raw = output_path.parent / f"gemini_raw_{output_path.stem}{'.mp3' if mp3 else '.wav'}"
    raw.parent.mkdir(parents=True, exist_ok=True)
    try:
        if mp3 or audio_bytes.startswith(b"RIFF"):
            raw.write_bytes(audio_bytes)
        else:
            # Gemini puede devolver PCM lineal sin cabecera, según la versión del SDK.
            if len(audio_bytes) % 2 or (mime and not mime.startswith(("audio/l16", "audio/pcm"))):
                raise ValueError("Formato de audio Gemini inesperado o PCM incompleto.")
            rate = re.search(r"rate=(\d+)", mime)
            with wave.open(str(raw), "wb") as f:
                f.setparams((1, 2, int(rate[1]) if rate else 24000, 0, "NONE", ""))
                f.writeframes(audio_bytes)
        if tempo is None:
            tempo = _tempo(len(text.split()), len(AudioSegment.from_file(raw)) / 1000, pace) if turns else 1.0
        if info is not None:
            info["tempo"] = tempo
        _master_audio(raw, output_path, gentle=True, tempo=tempo)
    finally:
        raw.unlink(missing_ok=True)

    logger.success("Voz humana de Gemini TTS generada y masterizada con éxito en: {}", output_path)
    return True


def _synthesize_gemini_tts_cascade(text: str, output_path: Path, voice_name: str, turns: Optional[list[tuple[str, str]]] = None,
                                   info: Optional[dict] = None, **pace) -> bool:
    """
    Ejecuta cascada de modelos Gemini TTS (gemini-3.8-flash-tts, gemini-3.8-flash-lite-tts, etc.)
    para sortear rate limits temporales.
    """
    candidates = settings.get_gemini_tts_candidates()
    for idx, model in enumerate(candidates, 1):
        try:
            logger.info("Cascada Gemini TTS [{}/{}]: Probando modelo '{}'...", idx, len(candidates), model)
            if _synthesize_gemini_tts(text, output_path, voice_name, model, turns=turns, info=info, **pace):
                if info is not None:
                    info["model"] = model
                return True
        except Exception as e:
            err_msg = str(e)
            if back_online(e):
                candidates.insert(idx, model)
                continue
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg or "quota" in err_msg.lower():
                logger.warning("Cuota / Rate Limit agotado para Gemini TTS '{}' (429). Probando siguiente...", model)
            elif "503" in err_msg or "UNAVAILABLE" in err_msg:
                logger.warning("Alta demanda en Gemini TTS '{}' (503). Probando siguiente...", model)
            else:
                logger.warning("Fallo en Gemini TTS '{}': {}. Probando siguiente...", model, err_msg)

    return False


def _synthesize_elevenlabs(text: str, output_path: Path, voice_id: str, api_key: str) -> bool:
    """Genera locución utilizando la API de ElevenLabs."""
    logger.info("Iniciando síntesis de voz con ElevenLabs (Voice ID: {})...", voice_id)
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    
    headers = {
        "Accept": "audio/mpeg",
        "Content-Type": "application/json",
        "xi-api-key": api_key,
    }
    
    data = {
        "text": text,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {
            "stability": 0.40,
            "similarity_boost": 0.85,
            "style": 0.35,
            "use_speaker_boost": True,
        },
    }

    response = requests.post(url, json=data, headers=headers, timeout=60, stream=True)
    if response.status_code != 200:
        logger.error(
            "ElevenLabs API error [HTTP {}]: {}",
            response.status_code,
            response.text[:250],
        )
        return False

    temp_eleven = output_path.parent / f"eleven_raw_{output_path.name}"
    temp_eleven.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(temp_eleven, "wb") as f:
            for chunk in response.iter_content(chunk_size=4096):
                if chunk:
                    f.write(chunk)
        _master_audio(temp_eleven, output_path)
    finally:
        temp_eleven.unlink(missing_ok=True)

    logger.success("Voz de ElevenLabs generada y masterizada en: {}", output_path)
    return True


async def _synthesize_edge_tts_async(text: str, output_path: Path, voice: str, rate: str = "+10%") -> None:
    """Función asíncrona interna para sintetizar con Edge-TTS con velocidad acelerada."""
    import edge_tts

    temp_edge = output_path.parent / f"edge_raw_{output_path.name}"
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        await communicate.save(str(temp_edge))
        _master_audio(temp_edge, output_path)
    finally:
        temp_edge.unlink(missing_ok=True)


def _synthesize_edge_tts(text: str, output_path: Path, voice: str, rate: str = "+10%") -> bool:
    """Genera locución utilizando Microsoft Edge-TTS (Red neural de alta calidad con modulación)."""
    logger.info("Iniciando síntesis de voz con Edge-TTS (Voz: {}, Velocidad: {})...", voice, rate)
    try:
        asyncio.run(_synthesize_edge_tts_async(text, output_path, voice, rate=rate))
        logger.success("Voz de Edge-TTS generada y masterizada exitosamente en: {}", output_path)
        return True
    except Exception as e:
        logger.error("Error al sintetizar con Edge-TTS: {}", e)
        return False


def synthesize_voice(
    text: str,
    output_path: Optional[Path] = None,
    provider: Optional[str] = None,
    voice: Optional[str] = None,
    turns: Optional[list[tuple[str, str]]] = None,
    pace: Optional[int] = None,
    tempo: Optional[float] = None,
    fallback: bool = True,
    info: Optional[dict] = None,
) -> Path:
    """
    Punto de entrada principal para síntesis de voz.
    1. Gemini 3.8 Flash TTS nativo (ultra-humano, expresivo, sin costo adicional).
    2. ElevenLabs (si está configurado con clave válida).
    3. Microsoft Edge-TTS con aceleración TikTok (+10%) y masterización sonora.
    `turns`: el mismo texto en tramos, cada uno con su tono (src/direction.py). Solo lo entiende Gemini. `pace`: palabras por minuto
    a las que debe quedar una toma con tonos; `tempo`: la aceleración exacta, para regrabar un pasaje como el resto de su toma.
    Con fallback=False solo se usa el proveedor pedido. `info` recibe el proveedor, el modelo y la voz reales.
    """
    info = {} if info is None else info
    dest = output_path or settings.NARRATION_AUDIO_PATH
    selected_provider = (provider or settings.TTS_PROVIDER).lower()

    # Sanitizar texto para mejorar pausas y entonación
    clean_text = text.strip()
    if not clean_text:
        raise ValueError("El texto de narración está vacío.")

    spoken_text = clean_text
    if getattr(settings, "ENABLE_PHONETIC_CORRECTION", True):
        spoken_text = _apply_phonetic_normalization(clean_text)
        turns = turns and [(_apply_phonetic_normalization(words), style) for words, style in turns]

    # Definir orden de intentos según el proveedor seleccionado
    providers_order = [selected_provider]
    if fallback:
        providers_order += [p for p in ("gemini", "elevenlabs", "edge-tts") if p != selected_provider]

    for prov in providers_order:
        if prov == "gemini":
            if settings.GEMINI_API_KEY and settings.GEMINI_API_KEY != "tu_clave_gemini_aqui":
                gemini_voice = voice if selected_provider == "gemini" and voice else settings.GEMINI_TTS_VOICE
                try:
                    success = _synthesize_gemini_tts_cascade(spoken_text, dest, gemini_voice, turns=turns, info=info, pace=pace, tempo=tempo)
                    if success and dest.exists() and dest.stat().st_size > 0:
                        info.update(provider=prov, voice=gemini_voice)
                        return dest
                except ConnectionError:
                    raise
                except Exception as e:
                    logger.warning("Error en cascada Gemini TTS: {}", e)
                logger.warning("Gemini TTS no completó la síntesis. Pasando a siguiente proveedor...")
        elif prov == "elevenlabs":
            if settings.ELEVENLABS_API_KEY and settings.ELEVENLABS_API_KEY != "tu_clave_elevenlabs_aqui":
                eleven_voice = voice if selected_provider == "elevenlabs" and voice else settings.ELEVENLABS_VOICE_ID
                try:
                    success = _synthesize_elevenlabs(
                        spoken_text,
                        dest,
                        eleven_voice,
                        settings.ELEVENLABS_API_KEY,
                    )
                    if success and dest.exists() and dest.stat().st_size > 0:
                        info.update(provider=prov, voice=eleven_voice)
                        return dest
                except Exception as e:
                    logger.warning("Error en ElevenLabs: {}", e)
                logger.warning("ElevenLabs no completó la síntesis. Pasando a siguiente proveedor...")
        elif prov == "edge-tts":
            edge_voice = voice if selected_provider == "edge-tts" and voice else settings.EDGE_TTS_VOICE
            edge_rate = settings.EDGE_TTS_RATE
            try:
                success = _synthesize_edge_tts(spoken_text, dest, edge_voice, rate=edge_rate)
                if success and dest.exists() and dest.stat().st_size > 0:
                    info.update(provider=prov, voice=edge_voice)
                    return dest
            except Exception as e:
                logger.warning("Error en Edge-TTS: {}", e)
            logger.warning("Edge-TTS no completó la síntesis. Pasando a siguiente proveedor...")

    raise RuntimeError("No se pudo sintetizar el audio con ningún proveedor disponible.")

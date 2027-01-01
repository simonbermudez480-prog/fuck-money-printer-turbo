"""
Módulo Generador de Copies y Hashtags Especializados para Redes Sociales.
Utiliza IA (Gemini / DeepSeek) con esquemas estructurados Pydantic para producir:
1. YouTube Shorts: Título de alto impacto (<60 chars + #Shorts), descripción SEO, tags y comentario fijado.
2. Instagram Reels: Gancho de primera línea (hook con emoji), cuerpo explicativo limpio, CTA y 18 hashtags.
3. TikTok: Texto viral ultra-conciso (<220 chars) y 6 hashtags de tendencia (#fyp, #parati, #aprendecontiktok).

Incluye respaldo algorítmico determinista para garantizar disponibilidad 100%.
"""
import json
import re
from typing import List, Optional
from pydantic import BaseModel, Field

from src.config import mark_model_unhealthy, settings, thinking_for
from src.logger import logger
from src.wiki_media import gives_away

# Origen de los últimos textos generados: "ia" o "plantilla" (si fallaron todos los modelos), para avisar en la interfaz
LAST_COPY_SOURCE = "ia"


class YouTubeShortsPost(BaseModel):
    title: str = Field(description="Título irresistible de menos de 60 caracteres que incluye al final '#Shorts'")
    description: str = Field(description="Descripción estructurada para YouTube Shorts con llamada a la acción y pregunta para debate")
    tags: List[str] = Field(description="Lista de 8 a 15 etiquetas clave optimizadas para el algoritmo de YouTube")
    pinned_comment: str = Field(description="Pregunta intrigante para fijar en el primer comentario y disparar retención y comentarios")


class InstagramReelsPost(BaseModel):
    hook_line: str = Field(description="Primera línea potente con emoji para atrapar la atención antes del botón '...más'")
    caption: str = Field(description="Texto completo del post con párrafos limpios, curiosidad y llamada a la acción ('Guarda este video')")
    hashtags: List[str] = Field(description="Lista de 15 a 20 hashtags estratégicos combinando nicho, temáticos y alto alcance")


class TikTokPost(BaseModel):
    hook: str = Field(description="Frase de gancho directo para el espectador")
    caption: str = Field(description="Texto ultra-conciso de menos de 200 caracteres para acompañar el video sin estorbar la pantalla")
    hashtags: List[str] = Field(description="Lista de 5 a 7 hashtags de alto rendimiento viral (#fyp, #parati, #aprendecontiktok, etc.)")


class SocialBundle(BaseModel):
    topic: str = Field(description="Tema central del video")
    youtube_shorts: YouTubeShortsPost
    instagram_reels: InstagramReelsPost
    tiktok: TikTokPost


def youtube_description(post: YouTubeShortsPost) -> str:
    """La descripción con la invitación a suscribirse y las primeras etiquetas, igual por Buffer que directamente."""
    tags = " ".join(f"#{tag.replace(' ', '')}" for tag in post.tags[:6])
    return f"{post.description}\n\n🔔 Suscríbete para más contenido diario.\n{tags}"


_BAIT = re.compile(
    r"(?:^|(?<=[.!?…\n]))[ \t]*¡?(?i:comenta|escribe|pon|deja|déjanos|envía)\s+(?i:abajo\s+|en (?:los )?comentarios\s+)?(?i:la palabra\s+)?"
    r"(?:[\"“«'][^\"”»'\n]{2,30}[\"”»']|[A-ZÁÉÍÓÚÑ]{4,}\b)[^.!?\n]*[.!?…]*", re.M)


def without_bait(text: str) -> str:
    """Quita «Comenta "MOTOR" para recibir la historia»: el canal no tiene nada que enviar, y quien lo escribe se queda esperando."""
    lines = (" ".join(_BAIT.sub("", line).split()) for line in (text or "").split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _build_social_prompt(
    topic: str,
    narration_summary: str,
    duration_seconds: float,
    note: str = "",
) -> str:
    return f"""Eres el estratega de crecimiento y viralidad en redes sociales de mayor rendimiento para canales de divulgación histórica, científica y cultural en español.
Tu objetivo es redactar los copies (textos), ganchos (hooks) y hashtags definitivos para maximizar retención, comentarios, guardados y nuevos seguidores en un video vertical sobre:
TEMA: '{topic}'
DURACIÓN: ~{duration_seconds:.0f} segundos.
RESUMEN DEL GUION:
"{narration_summary[:1800]}"

REGLAS ESTRICTAS (CERO CLICKBAIT BARATO O SPAM):

0. HECHOS: usa solo los del guion, sin exagerarlos, sin añadir causas ni detalles y sin «cambió el mundo» ni «para siempre». Si el guion dice que alguien dejó de tocar, no escribas que se negó a tocar.

1. YOUTUBE SHORTS:
   - Título: Máximo 58 caracteres. Usa una brecha de curiosidad específica del hecho (sin frases genéricas como "¿Lo sabías?"). Terminar OBLIGATORIAMENTE con "#Shorts".
   - Descripción: 2 oraciones claras aportando contexto + invitación natural a suscribirse para crónicas diarias.
   - Tags: 8 a 12 palabras clave precisas de búsqueda en YouTube (sin relleno).
   - Pinned Comment: Pregunta polarizante directa (2 posturas claras) para detonar debate en los comentarios.

2. INSTAGRAM REELS:
   - Hook line: Una primera línea editorial potente (máx 12 palabras, 1 emoji discreto) que frene el scroll antes de "...más".
   - Caption: 2 párrafos breves con 1 dato poco conocido del tema + CTA claro de guardado y seguimiento ("Guarda este Reel y síguenos para la próxima crónica.").
   - Hashtags: Entre 10 y 15 hashtags limpios, temáticos y de nicho en español (NUNCA uses hashtags basura como #viralreels, #reelsviral, #viral o #parati en Instagram).

3. TIKTOK:
   - Caption: Máximo 165 caracteres totales, directo y conversacional, con un micro-gancho y una invitación breve a debatir en comentarios o seguir la serie.
   - Hook: Frase corta directa sobre la tensión de la historia.
   - Hashtags: Exactamente 5 hashtags limpios combinando #historia / #aprendecontiktok con 3–4 términos específicos del tema (evita relleno genérico).

No pidas que escriban una palabra en los comentarios ni prometas enviar nada: el canal no tiene nada que mandar. Si invitas a comentar, que sea con una pregunta que se conteste con una opinión o un recuerdo.
Todos los textos deben redactarse en español neutro, culto, cercano y magnético.
{f'TIPO DE VIDEO, manda sobre todo lo anterior: {note}' if note else ''}
"""


def _generate_with_gemini(
    topic: str,
    narration_summary: str,
    duration_seconds: float,
    model_name: Optional[str] = None,
    note: str = "",
) -> SocialBundle:
    """Genera el paquete de copies con Google Gemini."""
    target_model = model_name or settings.GEMINI_MODEL
    logger.info("Generando copies y hashtags para redes sociales con Google Gemini ({})...", target_model)
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=settings.GEMINI_API_KEY,
        http_options={"timeout": settings.gemini_timeout_ms(target_model)},
    )
    prompt = _build_social_prompt(topic, narration_summary, duration_seconds, note=note)

    response = client.models.generate_content(
        model=target_model,
        contents=[f"Genera los copies para: '{topic}'\n{prompt}"],
        config=types.GenerateContentConfig(
            temperature=0.7,
            response_mime_type="application/json",
            response_schema=SocialBundle,
            thinking_config=thinking_for(target_model),
        ),
    )

    if not response.text:
        raise ValueError(f"Google Gemini ({target_model}) devolvió una respuesta vacía al generar copies sociales.")

    data = json.loads(response.text)
    return SocialBundle.model_validate(data)


def _generate_with_gemini_cascade(
    topic: str,
    narration_summary: str,
    duration_seconds: float,
    note: str = "",
) -> SocialBundle:
    """
    Ejecuta una cascada ordenada de modelos Gemini para generar copies sociales,
    sorteando rate limits (429) y picos de carga (503).
    """
    candidate_models = settings.get_gemini_model_candidates()
    last_error: Optional[Exception] = None

    for idx, model in enumerate(candidate_models, 1):
        try:
            logger.info("Cascada Gemini Copies [{}/{}]: Intentando modelo '{}'...", idx, len(candidate_models), model)
            bundle = _generate_with_gemini(
                topic=topic,
                narration_summary=narration_summary,
                duration_seconds=duration_seconds,
                model_name=model,
                note=note,
            )
            logger.success("Copies sociales generados con éxito por Gemini modelo '{}'", model)
            return bundle
        except Exception as e:
            last_error = e
            err_msg = str(e)
            if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg or "quota" in err_msg.lower():
                permanent = "PerDay" in err_msg or "per_day" in err_msg.lower() or "limit: 0" in err_msg
                mark_model_unhealthy(model, permanent=permanent)
                logger.warning("Cuota agotada en Gemini '{}' (429). Saltando al siguiente modelo en cascada...", model)
            elif "503" in err_msg or "UNAVAILABLE" in err_msg or "timeout" in err_msg.lower():
                mark_model_unhealthy(model, permanent=False)
                logger.warning("Alta demanda o timeout en Gemini '{}' (503). Saltando al siguiente modelo en cascada...", model)
            else:
                logger.warning("Error en Gemini '{}' al generar copies: {}. Probando siguiente...", model, err_msg)

    raise RuntimeError(
        f"Todos los modelos de la cascada Gemini ({candidate_models}) fallaron al generar copies. Último error: {last_error}"
    )


def _generate_with_deepseek(
    topic: str,
    narration_summary: str,
    duration_seconds: float,
    note: str = "",
) -> SocialBundle:
    """Genera el paquete de copies con DeepSeek."""
    logger.info("Generando copies y hashtags para redes sociales con DeepSeek ({})...", settings.DEEPSEEK_MODEL)
    from openai import OpenAI

    client = OpenAI(
        api_key=settings.DEEPSEEK_API_KEY,
        base_url=settings.DEEPSEEK_BASE_URL,
    )
    prompt = _build_social_prompt(topic, narration_summary, duration_seconds, note=note)

    response = client.chat.completions.create(
        model=settings.DEEPSEEK_MODEL,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"Genera los copies en formato JSON para el tema: '{topic}'"},
        ],
        response_format={"type": "json_object"},
        temperature=0.7,
    )

    content = response.choices[0].message.content
    if not content:
        raise ValueError("DeepSeek devolvió una respuesta vacía.")

    data = json.loads(content)
    return SocialBundle.model_validate(data)


def _generate_deterministic_social_fallback(
    topic: str,
    narration_summary: str,
    secret: Optional[str] = None,
) -> SocialBundle:
    """Genera copys editoriales y hashtags limpios mediante plantillas analíticas sin consumo de API."""
    clean_topic = topic.strip()
    if secret:
        tags = ["#adivinanza", "#quiensoy", "#historia", "#aprendecontiktok", "#culturageneral"]
        text = "Una vida real en pistas, de la más difícil a la más fácil. ¿Con cuál lo adivinas? Escríbelo antes de ver el final."
        return SocialBundle(
            topic=clean_topic,
            youtube_shorts=YouTubeShortsPost(title="¿Quién soy? Adivínalo antes del final #Shorts", description=text,
                                             tags=["adivinanza", "quién soy", "historia", "cultura general", "Shorts"], pinned_comment="¿Con qué pista lo supiste?"),
            instagram_reels=InstagramReelsPost(hook_line="¿Quién soy? 🕵️", caption=f"¿Quién soy?\n\n{text}\n\nGuárdalo para poner a prueba a alguien.", hashtags=tags),
            tiktok=TikTokPost(hook="¿Quién soy?", caption=text, hashtags=tags))
    slug_tag = re.sub(r"[^\w]", "", clean_topic) or "historia"

    # 1. YouTube Shorts
    yt_title = f"La verdad oculta tras {clean_topic} #Shorts"[:58]
    if not yt_title.endswith("#Shorts"):
        yt_title = yt_title[:50].rstrip() + " #Shorts"

    yt_desc = (
        f"La crónica detrás de {clean_topic}, contada con datos reales y contexto histórico.\n\n"
        "Suscríbete para descubrir una nueva historia cada día.\n"
        f"#{slug_tag} #HistoriaReal #Documental #Shorts"
    )
    yt_tags = [
        clean_topic,
        "Shorts",
        "Historia Real",
        "Documental Corto",
        "Cultura General",
        "Divulgacion",
        "Historia Universal",
        "Curiosidades Historicas",
    ]
    yt_pinned = f"¿Tú qué postura tomarías frente a lo que ocurrió en {clean_topic}? Te leo abajo."

    # 2. Instagram Reels
    ig_hook = f"📜 El detalle de {clean_topic} que casi nadie recuerda:"
    ig_cta_line = "Guarda este Reel para volver a verlo y síguenos para más historia documentada."
    ig_caption = (
        f"{ig_hook}\n\n"
        f"Detrás de {clean_topic} hubo decisiones que cambiaron el rumbo de su época y siguen generando debate hoy.\n\n"
        f"{ig_cta_line}"
    )
    ig_hashtags = [
        f"#{slug_tag.lower()}",
        "#historiareal",
        "#documentalcorto",
        "#culturageneral",
        "#historiadelmundo",
        "#aprenderhistoria",
        "#datosreales",
        "#cronicashistoricas",
        "#educacion",
        "#mentescuriosas",
    ]

    # 3. TikTok
    tk_hook = f"El giro inesperado detrás de {clean_topic}."
    tk_caption = f"{tk_hook} ¿Tú qué opinas? Síguenos para más crónicas reales."
    tk_hashtags = [
        "#aprendecontiktok",
        "#historia",
        f"#{slug_tag.lower()}",
        "#historiareal",
        "#culturageneral",
    ]

    return SocialBundle(
        topic=clean_topic,
        youtube_shorts=YouTubeShortsPost(
            title=yt_title,
            description=yt_desc,
            tags=yt_tags,
            pinned_comment=yt_pinned,
        ),
        instagram_reels=InstagramReelsPost(
            hook_line=ig_hook,
            caption=ig_caption,
            hashtags=ig_hashtags,
        ),
        tiktok=TikTokPost(
            hook=tk_hook,
            caption=tk_caption,
            hashtags=tk_hashtags,
        ),
    )


def generate_social_copy(
    topic: str,
    narration_summary: str = "",
    duration_seconds: float = 60.0,
    provider: Optional[str] = None,
    note: str = "",
    secret: Optional[str] = None,
) -> SocialBundle:
    """
    Punto de entrada principal para generar los copies de todas las redes sociales.
    Con 'secret', ningún texto puede llevar ese nombre: es la respuesta de un acertijo o el número 1 de un ranking.
    Intenta LLM seleccionado (Gemini o DeepSeek) y recurre automáticamente a plantilla optimizada ante cualquier eventualidad.
    """
    global LAST_COPY_SOURCE
    LAST_COPY_SOURCE = "ia"
    selected_provider = (provider or settings.LLM_PROVIDER).lower()

    if selected_provider == "deepseek" and settings.DEEPSEEK_API_KEY and settings.DEEPSEEK_API_KEY != "tu_clave_deepseek_aqui":
        try:
            return _generate_with_deepseek(topic, narration_summary, duration_seconds, note=note)
        except Exception as e:
            logger.warning("Fallo al generar copies con DeepSeek: {}. Probando cascada de Gemini...", e)

    if settings.GEMINI_API_KEY and settings.GEMINI_API_KEY != "tu_clave_gemini_aqui":
        try:
            for warning in ("", f" En el intento anterior aparecía «{secret}»: no puede salir en ningún texto, etiqueta ni hashtag."):
                bundle = _generate_with_gemini_cascade(topic, narration_summary, duration_seconds, note=note + warning)
                bundle.youtube_shorts.pinned_comment = without_bait(bundle.youtube_shorts.pinned_comment)
                for post in (bundle.instagram_reels, bundle.tiktok):
                    post.caption = without_bait(post.caption) or post.caption
                if not (secret and gives_away(secret, bundle.model_dump_json(exclude={"topic"}), loose=True)):
                    return bundle
                logger.warning("Los textos para las redes adelantaban «{}».", secret)
            LAST_COPY_SOURCE = "plantilla"
            # Si el propio tema es la respuesta, la plantilla no puede nombrarlo; en un ranking, el tema no la da.
            return _generate_deterministic_social_fallback(topic, narration_summary, secret=secret if gives_away(secret, topic) else None)
        except Exception as e:
            logger.warning("Fallo en cascada de Gemini para copies: {}. Intentando alternativa...", e)

    if selected_provider != "deepseek" and settings.DEEPSEEK_API_KEY and settings.DEEPSEEK_API_KEY != "tu_clave_deepseek_aqui":
        try:
            return _generate_with_deepseek(topic, narration_summary, duration_seconds, note=note)
        except Exception as e:
            logger.warning("Fallo alternativo con DeepSeek para copies: {}", e)

    logger.warning("Ningún modelo redactó los textos: se usa la plantilla automática para '{}'", topic)
    LAST_COPY_SOURCE = "plantilla"
    return _generate_deterministic_social_fallback(topic, narration_summary, secret=secret)

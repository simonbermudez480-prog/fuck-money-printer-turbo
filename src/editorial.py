"""Rótulos de archivo compartidos por FFmpeg y Motion HTML."""
import math
import re
from itertools import combinations
from pathlib import Path
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

from src.config import settings

AI_LABEL = "Recreación con IA"
HOOK_DURATION = 2.8
QUESTION_DURATION = 3.6
IVORY = "#fff8e9"
GOLD = "#f3ce89"
SMALL_WORDS = {"de", "del", "la", "las", "el", "los", "y", "e", "en"}
LOOSE_WORDS = {"el", "la", "los", "las", "de", "del", "en", "un", "una", "y", "a", "al", "que", "con", "por", "para", "su", "sus"}
_FILLER = {
    "el día que todo cambió", "el secreto mejor guardado", "lo que nadie te contó",
    "la historia que nadie te contó", "lo que nadie te cuenta", "la verdad oculta",
    "historia real", "giro de poder", "quiebre real", "giro inesperado", "lo impensable",
    "mano de hierro", "giro mental", "la historia oculta", "la verdad que nadie te contó",
}


def place_and_date(tag: Optional[str], narration: str) -> tuple[str, str]:
    """'CARACAS · 1900' pasa a ('Caracas', '1900'), con la grafía de la narración si la nombra."""
    place, _, date = (part.strip() for part in (tag or "").partition("·"))
    if place[:1].isdigit():
        place, date = "", place
    spoken = re.search(rf"\b{re.escape(place)}\b", narration, re.I) if place else None
    if spoken and not spoken.group().isupper():
        place = spoken.group()
    elif place.isupper():
        place = " ".join(w.lower() if i and w.lower() in SMALL_WORDS else w.capitalize() for i, w in enumerate(place.split()))
    return place, date.lower()


def _clean(text):
    value = " ".join((text or "").split())
    if value.casefold().strip("¿?¡!.…") in _FILLER:
        return ""
    return value


def _font(face, size):
    choices = {
        "title": ("SitkaB.ttc", "georgiab.ttf", "DejaVuSerif-Bold.ttf"),
        "label": ("bahnschrift.ttf", "DejaVuSans-Bold.ttf"),
    }
    for name in choices[face]:
        try:
            # Sitka reúne seis cortes; el último, Banner, es el de titulares.
            return ImageFont.truetype(name, size, index=5 if name.startswith("Sitka") else 0)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _typeset(text, width, size, limit):
    """Balancear líneas por su ancho real, sin cortar nombres ni dejar artículos colgando."""
    words = text.split()
    for pt in range(size, 43, -4):
        font = _font("title", pt)
        if font.getlength(text) <= width:
            return [text], font
        best = None
        for cuts in combinations(range(1, len(words)), min(limit, len(words)) - 1):
            lines = [" ".join(words[a:b]) for a, b in zip((0, *cuts), (*cuts, len(words)))]
            spans = [font.getlength(line) for line in lines]
            if max(spans) > width:
                continue
            loose = sum(line.split()[-1].lower() in LOOSE_WORDS for line in lines[:-1])
            cost = max(spans) - min(spans) + width * .4 * loose - width * .2 * sum(line[-1] in ",.:;" for line in lines[:-1])
            if best is None or cost < best[0]:
                best = cost, lines
        if best:
            return best[1], font
    return [], None


def _lettering(width, height, kind, title, label, above_document=False, shade=True):
    vertical = height > width
    margin = round(width * (0.078 if vertical else 0.065))
    measure = int(width * (0.85 if vertical else 0.65))
    lines, pt = [], 0
    if title:
        size = {"hook": 148, "closing": 92, "callout": 150, "timeline": 132}[kind] if vertical else {"hook": 112, "closing": 84, "callout": 120, "timeline": 104}[kind]
        for limit in (2, 3, 4):
            lines, title_font = _typeset(title, measure, size, limit)
            if lines and (title_font.size >= size * .8 or limit >= (2 if above_document else 3)):
                break
        if not lines:
            return None
        pt = title_font.size
    small = kind in ("credit", "watermark")
    label_size = 30 if small else 38
    face = _font("label", label_size)
    while face.getlength(label) > measure and label_size > 22:
        label_size -= 2
        face = _font("label", label_size)
    if face.getlength(label) > measure:
        return None

    # La sombra se desvanece sobre la propia fotografía, sin caja ni borde visible.
    leading = int(pt * .98)
    label_h = label_size + 24 if label and lines else (label_size if label else 0)
    block_h = len(lines) * leading + label_h
    top = above_document or kind in ("timeline", "callout", "credit", "watermark")
    if top:
        y = round(height * (0.098 if vertical else 0.12))
        if small:
            y = round(height * 0.065)
    else:
        y = int(height * (0.64 if vertical else 0.70)) - block_h
    pad = 40 if small else (115 if above_document else 275)
    origin = 0 if top else max(0, y - pad)
    end = min(height, y + block_h + pad)
    def feather(distance, radius):
        u = min(1, max(0, distance / radius))
        return round(255 * (1 - u*u*(3 - 2*u)))

    horizontal = Image.new("L", (width, 1))
    vertical_mask = Image.new("L", (1, end - origin))
    edge = margin + max([face.getlength(label)] + [title_font.getlength(line) for line in lines]) + 12
    horizontal.putdata([feather(x - edge, width * (.10 if small else .29)) for x in range(width)])
    if kind == "watermark":
        horizontal = horizontal.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    vertical_mask.putdata([feather(max(0 if top else y - i, i - y - block_h), pad)
                           for i in range(origin, end)])
    layer = Image.new("RGBA", (width, end - origin), (12, 12, 11))
    alpha = ImageChops.multiply(horizontal.resize(layer.size), vertical_mask.resize(layer.size))
    layer.putalpha(alpha.point(lambda v: v * .81 * (shade and not small)))
    y -= origin
    right = kind == "watermark"
    if small:
        # Un rótulo pequeño lleva la sombra pegada a las letras, no una mancha rectangular detrás.
        glow = Image.new("L", layer.size)
        ImageDraw.Draw(glow).text((width - margin if right else margin, y), label, font=face, anchor="rt" if right else "lt",
                                  fill=255, stroke_width=5)
        layer.putalpha(glow.filter(ImageFilter.GaussianBlur(7)).point(lambda v: min(200, v * 1.1)))
    draw = ImageDraw.Draw(layer)
    if label:
        draw.text((width - margin if right else margin, y), label, font=face,
                  anchor="rt" if right else "lt", fill=IVORY if small else GOLD)
        y += label_h
    for line in lines:
        draw.text((margin, y + pt * .8), line, font=title_font, anchor="ls", fill=IVORY)
        y += leading
    return layer, origin


def illustrate(photo: Image.Image, palette) -> Image.Image:
    """Una recreación se imprime en las tintas del video: no pasa por fotografía de archivo."""
    dark, _, light, middle = palette
    grey = ImageOps.autocontrast(ImageOps.grayscale(photo), cutoff=(1, 1))
    mean = max(.12, ImageStat.Stat(grey).mean[0] / 255)
    if mean < .44:  # Los generadores entregan escenas casi negras; en el móvil no se distingue nada.
        grey = grey.point(lambda v: round(255 * (v / 255) ** max(.55, math.log(.44) / math.log(mean))))
    return Image.blend(ImageOps.colorize(grey, black=dark, white=light, mid=middle), photo, .2)


def mount_print(photo: Image.Image, size: tuple[int, int], ground: str, top: int, turn: float = 1.2, rim: int = 16) -> Image.Image:
    """La foto entera como copia de papel sobre un fondo teñido: la puesta en página de la Ruta B en una imagen fija."""
    w, h = size
    grain = Image.effect_noise(size, 34)
    base = Image.new("RGB", size, ground)
    base = Image.blend(base, ImageChops.overlay(base, Image.merge("RGB", (grain,) * 3)), .35)
    left, right, foot = (56, w - 56, 1292) if h > w else (round(w * .14), round(w * .86), 850)
    k = min((right - left - rim * 2) / photo.width, (foot - top - rim * 2) / photo.height, 2.6)
    copy = ImageOps.expand(photo.resize((round(photo.width * k), round(photo.height * k)), Image.Resampling.LANCZOS), rim, "#f1eee6")
    copy = copy.convert("RGBA").rotate(turn, Image.Resampling.BICUBIC, expand=True)
    x, y = (w - copy.width) // 2, top + round((foot - top - copy.height) * .4)
    shadow = Image.new("L", size)
    shadow.paste(copy.getchannel("A"), (x + 10, y + 26))
    base.paste("#000000", mask=shadow.filter(ImageFilter.GaussianBlur(38)).point(lambda v: v * .5))
    base.paste(copy, (x, y), copy)
    return base


def render_editorial_overlays(
    temp_dir: Path, width: int, height: int, total_duration: float, is_vertical: bool,
    hook_text=None, closing_question=None, scene_tags=None, category_tag=None,
    timeline_nodes=None, stat_callouts=None, cta_keyword=None, document_opening=False, flat=(),
) -> list[dict]:
    """
    Una sola idea por intervalo. Categoría y CTA quedan en el paquete social. `flat` son los intervalos con la foto
    montada sobre papel: el título cae en el fondo liso y no necesita sombra.
    """
    temp_dir.mkdir(parents=True, exist_ok=True)
    layers = []

    def add(kind, start, end, title="", label=""):
        start, end = max(0, start), min(total_duration, end)
        if end <= start or not (title or label):
            return
        result = _lettering(width, height, kind, title, label,
                            above_document=is_vertical and document_opening and kind == "hook",
                            shade=not any(a - .3 <= start < b for a, b in flat))
        if not result:
            return
        layer, y = result
        suffix = "" if kind in ("hook", "closing") else f"_{len(layers):02d}"
        path = temp_dir / f"overlay_{kind}{suffix}.png"
        layer.save(path)
        fixed = kind in ("credit", "watermark")
        layers.append(dict(path=path, x=0, y=y, start=round(start, 3), end=round(end, 3),
                           fade_in=0 if fixed or not start else .22,
                           fade_out=0 if fixed or end == total_duration else .24))

    tags, disclosures = [], []
    for start, end, tag in scene_tags or []:
        if tag == AI_LABEL:
            disclosures.append((start, end))
        elif _clean(tag):
            tags.append((start, end, _clean(tag)))
    for node in timeline_nodes or []:
        start = node["start"]
        if not any(abs(s - start) < .5 for s, _, _ in tags):
            tags.append((start, node.get("end", start + 3), node.get("full_label") or node["label"]))
    tags.sort()
    all_tags = list(tags)
    hook = _clean(hook_text)
    cursor = 0
    if hook and total_duration > 1.2:
        add("hook", 0, HOOK_DURATION, hook)
        cursor = HOOK_DURATION + .35
    close = _clean(closing_question)
    stop = total_duration
    if close and total_duration - cursor >= 2:
        stop = max(cursor, total_duration - QUESTION_DURATION)
        add("closing", stop, total_duration, close)

    events = [(s, e, "timeline", tag) for s, e, tag in tags]
    for start, end, text, _beat in stat_callouts or []:
        value = _clean(text)
        if not value or any(value.casefold() in tag.casefold() and s < end and e > start for s, e, tag in all_tags):
            continue
        events.append((start, end, "callout", value))
    last = ""
    for start, end, kind, text in sorted(events, key=lambda ev: (round(ev[0]), ev[2] != "timeline", ev[0])):
        when = max(cursor, start + .18)
        until = min(when + (2.1 if kind == "timeline" else 2.55), stop - .15, end)
        if until - when < 1.35 or text.casefold() == last:
            continue
        if kind == "timeline":
            add(kind, when, until, ", ".join(part for part in place_and_date(text, "") if part))
        else:
            add(kind, when, until, text)
        cursor, last = until + .35, text.casefold()
    add("watermark", 0, total_duration, label=(getattr(settings, "CHANNEL_WATERMARK", "") or "").strip())
    for start, end in disclosures:
        add("credit", start, end, label=AI_LABEL)
    return layers

"""
Generación y caché del retrato oficial de «El Cronista IA» para el escenario 9:16.
Usa Cloudflare Workers AI cuando hay credenciales; si no, crea un emblema limpio en Pillow.
"""
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw, ImageFont

from src.logger import logger


DEFAULT_AVATAR_PATH = Path(__file__).resolve().parent / "static" / "avatar_host.png"

AVATAR_PROMPT = (
    "Distinguished Latin American historical narrator bust portrait, shoulders-up framing, "
    "38 years old man with warm intelligent gaze, trimmed dark beard, wearing an elegant dark "
    "obsidian navy documentary jacket with subtle antique gold lapel trim, dramatic warm Rembrandt "
    "studio rim lighting on deep obsidian background #0B0D12, painterly editorial digital illustration, "
    "ultra crisp face centered in upper middle frame, no text, no watermark, no logos"
)


def _crop_portrait_square(src_path: Path, dst_path: Path, size: int = 512) -> None:
    """Recorta centrando en el tercio superior-medio (cabeza y hombros) a 512x512 PNG."""
    with Image.open(src_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        side = min(w, h)
        left = max(0, (w - side) // 2)
        top = max(0, int((h - side) * 0.25)) if h > w else 0
        cropped = rgb.crop((left, top, left + side, top + side))
        resized = cropped.resize((size, size), Image.Resampling.LANCZOS)
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        resized.save(dst_path, format="PNG", optimize=True)


def _build_pillow_fallback(dst_path: Path, size: int = 512) -> None:
    """Genera un retrato estilizado de respaldo Obsidian & Antique Gold sin red."""
    img = Image.new("RGB", (size, size), (14, 17, 25))
    draw = ImageDraw.Draw(img)

    # Halo cálido dorado de estudio
    cx, cy = size // 2, size // 2 - 12
    for r, col in ((220, (24, 28, 40)), (175, (32, 34, 46)), (135, (48, 42, 34))):
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col)

    # Silueta elegante de hombros y cuello
    draw.pieslice((76, 300, 436, 620), start=180, end=360, fill=(24, 30, 44), outline=(212, 168, 72), width=3)
    draw.polygon([(216, 305), (256, 395), (296, 305)], fill=(235, 224, 200))
    draw.rectangle((232, 258, 280, 325), fill=(196, 152, 118))

    # Rostro ilustrado
    draw.ellipse((178, 128, 334, 294), fill=(214, 168, 132), outline=(212, 168, 72), width=2)
    # Cabello y barba estilizada
    draw.pieslice((174, 108, 338, 238), start=180, end=360, fill=(32, 26, 24))
    draw.arc((184, 198, 328, 292), start=15, end=165, fill=(36, 28, 24), width=14)
    # Ojos y gafas discretas doradas
    draw.ellipse((206, 190, 246, 218), outline=(212, 168, 72), width=3)
    draw.ellipse((266, 190, 306, 218), outline=(212, 168, 72), width=3)
    draw.line((246, 204, 266, 204), fill=(212, 168, 72), width=3)
    draw.ellipse((220, 199, 232, 210), fill=(28, 24, 24))
    draw.ellipse((280, 199, 292, 210), fill=(28, 24, 24))
    # Boca neutra cálida
    draw.arc((236, 238, 276, 258), start=10, end=170, fill=(115, 65, 58), width=4)

    # Sello sutil dorado
    draw.arc((22, 22, size - 22, size - 22), start=0, end=360, fill=(212, 168, 72), width=4)
    try:
        font = ImageFont.truetype("bahnschrift.ttf", 22)
    except Exception:
        font = ImageFont.load_default()
    draw.text((size // 2, size - 46), "EL CRONISTA IA", fill=(232, 197, 110), font=font, anchor="mm")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(dst_path, format="PNG", optimize=True)


def ensure_host_avatar(output_path: Path | None = None, force: bool = False) -> Path:
    """
    Asegura que exista el retrato del anfitrión en `output_path` (`512x512` PNG).
    Si no existe, intenta generarlo con Cloudflare Workers AI y usa respaldo Pillow si falla.
    """
    dst = Path(output_path) if output_path else DEFAULT_AVATAR_PATH
    if dst.exists() and not force and dst.stat().st_size > 2048:
        return dst

    dst.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tmp_img = Path(td) / "host_raw.png"
        try:
            from src.image_generator import _generate_with_cloudflare_ai

            ok = _generate_with_cloudflare_ai(AVATAR_PROMPT, tmp_img, aspect_ratio="9:16")
            if ok and tmp_img.exists() and tmp_img.stat().st_size > 2048:
                _crop_portrait_square(tmp_img, dst, size=512)
                logger.success("Retrato del Cronista IA generado con Cloudflare AI: {}", dst)
                return dst
        except Exception as e:
            logger.warning("No se pudo generar avatar con Cloudflare AI (se usa respaldo local): {}", e)

    _build_pillow_fallback(dst, size=512)
    logger.info("Retrato de respaldo local generado: {}", dst)
    return dst

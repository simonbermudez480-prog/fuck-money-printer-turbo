"""Lectura local de cada foto: original sin encajar, rostros y recorte de la figura. Nada sale del equipo."""
import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Optional

import requests
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from src.image_generator import raw_source_path
from src.logger import logger

# Segmentación de personas U2-Net (Apache 2.0), la misma ruta que usa rembg. Se descarga una vez.
_MATTE = Path.home() / ".u2net" / "u2net_human_seg.onnx"
_MATTE_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_human_seg.onnx"
_MATTE_MD5 = "c09ddc2e0104f800e3e1bb4652583d1f"
_session = None


def original(image: Path) -> Path:
    raw = raw_source_path(image)
    return raw if raw.is_file() and raw.stat().st_size > 10000 else image


def find_faces(paths: list[Path]) -> dict[Path, list]:
    """Rostros de frente con el detector de Windows: caja [x, y, ancho, alto] en fracciones de la imagen."""
    if os.name != "nt" or not paths:
        return {}
    script = Path(__file__).parent / "templates/find_faces.ps1"
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                                 str(script), *(str(p.resolve()) for p in paths)], capture_output=True,
                                timeout=20 + 3 * len(paths), encoding="utf-8", errors="replace", check=True)
        return dict(zip(paths, json.loads(result.stdout)))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Sin detector de rostros ({}); los títulos usan la posición general.", type(exc).__name__)
        return {}


def _matte_session():
    global _session
    if _session is None:
        import onnxruntime
        if not _MATTE.is_file():
            logger.info("Descargando el modelo de recorte de figuras (168 MB, solo la primera vez)...")
            _MATTE.parent.mkdir(parents=True, exist_ok=True)
            part = _MATTE.with_suffix(".part")
            digest = hashlib.md5()
            with requests.get(_MATTE_URL, stream=True, timeout=30) as resp, part.open("wb") as out:
                resp.raise_for_status()
                for block in resp.iter_content(1 << 20):
                    out.write(block)
                    digest.update(block)
            if digest.hexdigest() != _MATTE_MD5:
                part.unlink()
                raise RuntimeError("el modelo descargado no coincide con el original")
            part.replace(_MATTE)
        _session = onnxruntime.InferenceSession(str(_MATTE), providers=["CPUExecutionProvider"])
    return _session


def cut_figure(photo: Image.Image, faces: list, paper: str = "#ecebe4") -> Optional[tuple[Image.Image, tuple]]:
    """
    Recorte de tijera de un retrato: la figura con sus píxeles originales y un borde de papel. Devuelve también su
    caja en el original. Solo con un rostro, y None si el contorno es dudoso: esa foto se muestra entera.
    """
    if len(faces) != 1 or faces[0][2] < .08:
        return None
    try:
        import numpy as np
        session = _matte_session()
        small = np.asarray(photo.resize((320, 320), Image.Resampling.LANCZOS), np.float32) / 255
        small = ((small - (.485, .456, .406)) / (.229, .224, .225)).transpose(2, 0, 1)[None].astype(np.float32)
        field = session.run(None, {session.get_inputs()[0].name: small})[0][0, 0]
    except Exception as exc:
        logger.warning("Sin recorte de figura ({}); se usa la foto completa.", exc)
        return None
    field = (field - field.min()) / max(1e-6, field.max() - field.min())
    x, y, w, h = faces[0]
    solid = field > .5
    centre = solid[round((y + h * .2) * 320):round((y + h * .8) * 320), round((x + w * .2) * 320):round((x + w * .8) * 320)]
    if not (.12 <= solid.mean() <= .86 and ((field > .12) & (field < .88)).mean() <= .05 and centre.mean() >= .97):
        return None
    # Solo la pieza que contiene la cara, sin hilos ni restos: quedarían como confeti alrededor.
    piece = ImageOps.expand(Image.fromarray((field > .3).astype("uint8") * 255), 6).filter(ImageFilter.MinFilter(7))
    ImageDraw.floodfill(piece, (round((x + w / 2) * 320) + 6, round((y + h / 2) * 320) + 6), 128)
    piece = piece.point(lambda v: 255 * (v == 128)).filter(ImageFilter.MaxFilter(9)).crop((6, 6, 326, 326))
    field = field * (np.asarray(piece) == 255)
    # Margen para que el borde de papel rodee también los lados que cortaba la foto.
    reach = max(5, round(max(photo.size) * .0085)) // 2 * 2 + 1
    mask = Image.new("L", (photo.width + reach * 2, photo.height + reach * 2))
    mask.paste(Image.fromarray((field * 255).astype("uint8")).resize(photo.size, Image.Resampling.BICUBIC), (reach, reach))
    mask = mask.point(lambda v: min(255, max(0, round((v - 105) * 4))))
    # El borde de papel absorbe el error del contorno en el pelo, como en un recorte hecho a mano.
    edge = mask.filter(ImageFilter.MaxFilter(reach)).filter(ImageFilter.GaussianBlur(reach * .3))
    edge = edge.point(lambda v: min(255, max(0, (v - 100) * 6)))
    figure = Image.new("RGB", mask.size, paper)
    figure.paste(photo, (reach, reach), mask.crop((reach, reach, reach + photo.width, reach + photo.height)))
    figure.putalpha(ImageChops.lighter(edge, mask))
    box = figure.getchannel("A").getbbox()
    return figure.crop(box), tuple(v - reach for v in box)

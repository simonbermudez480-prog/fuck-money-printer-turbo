"""
Añade una película de dominio público a la filmoteca (src/filmoteca.json): separa sus planos, los describe y deja una hoja para
comprobarlos a ojo antes de darlos por buenos.

    python catalogar_pelicula.py ID ARCHIVO.mp4 --url https://… --year 1929 --title "Highways of Venezuela" --credit "…" --page https://…

El lugar de un plano solo se anota si lo dice la propia película, en un cartel o en la narración.
"""
import argparse
import json
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from typing import List

import numpy as np
from PIL import Image, ImageDraw
from pydantic import BaseModel, Field

from src.clips import LIBRARY
from src.config import settings, thinking_for
from src.logger import logger
from src.script_generator import _cascade

RATE, SIZE = 10, (80, 60)
SHORTEST, LONGEST = 2.8, 11.0  # segundos: menos no da para un plano; más, el plano suele cambiar de contenido
BATCH = 20


class Shot(BaseModel):
    n: int
    kind: str = Field(description="'cartel' si es texto, mapa, título o pantalla casi negra; 'plano' si se ve algo rodado")
    text: str = Field(description="Si es un cartel, su texto en inglés; si no, vacío")
    shows: str = Field(description="Qué se ve en los tres momentos, en español, en 6 a 16 palabras concretas: quién o qué, haciendo qué y dónde")
    place: str = Field(description="Lugar que un cartel o la narración dan para este plano: «Caracas», «La Guaira», «Panteón Nacional, Caracas». Vacío si no se dice")
    people: str = Field(description="Nombre completo de quien sale, solo si un cartel o la narración lo identifica. Vacío si no")
    clear: bool = Field(description="False si está muy oscuro, movido o no se distingue")


class Shots(BaseModel):
    shots: List[Shot]


def changes(frames: np.ndarray) -> list[tuple[int, int]]:
    """Dónde acaba un plano y empieza el siguiente. Un fundido dura: su mitad es la mezcla exacta de lo que hay antes y después, y eso no pasa al mover la cámara."""
    gap = lambda a, b: np.abs(a.astype(np.int16) - b).mean()
    jump = np.array([0.0] + [gap(frames[i], frames[i - 1]) for i in range(1, len(frames))])
    found = [(i, i) for i in range(1, len(frames)) if jump[i] > max(11, 4 * np.median(np.r_[jump[max(1, i - 8):i], jump[i + 1:i + 9], 0]))]
    for half in (4, 7, 11):
        for i in range(half, len(frames) - half):
            before, after = frames[i - half], frames[i + half]
            apart = gap(before, after)
            if apart > 14 and gap(frames[i], (before.astype(np.int16) + after) // 2) < 0.22 * apart and jump[i - half + 1:i + half + 1].max() < 0.5 * apart:
                found.append((i - half, i + half))
    merged: list[list[int]] = []
    for a, b in sorted(found):
        if merged and a <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged]


def split(path: Path) -> list[tuple[float, float]]:
    """Planos de la película, sin los saltos, los fundidos ni las partes en negro."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-an", "-vf", f"fps={RATE},scale={SIZE[0]}:{SIZE[1]},format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, SIZE[1], SIZE[0])
    dark = frames.mean((1, 2)) < 13
    edges = [(0, 0), *changes(frames), *((i, i) for i in range(1, len(frames)) if dark[i] != dark[i - 1]), (len(frames), len(frames))]
    edges.sort()
    pieces = []
    for (_, start), (end, _) in zip(edges, edges[1:]):
        a, b = start / RATE + 0.2, end / RATE - 0.2
        if b - a < SHORTEST or dark[start:end].mean() > 0.5:
            continue
        count = max(1, round((b - a) / LONGEST))
        pieces += [(round(a + (b - a) * k / count, 2), round(a + (b - a) * (k + 1) / count, 2)) for k in range(count)]
    return [(a, b) for a, b in pieces if b - a >= SHORTEST]


def frame(path: Path, at: float, width: int = 384) -> Image.Image:
    data = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{at:.2f}", "-i", str(path), "-frames:v", "1", "-vf", f"scale={width}:-2", "-f", "image2pipe", "-c:v", "png", "-"],
                          capture_output=True, check=True).stdout
    return Image.open(BytesIO(data)).convert("RGB")


def strip(path: Path, a: float, b: float) -> Image.Image:
    """Principio, mitad y final del plano. Mirar solo la mitad dejó fichas que no decían lo que se veía al empezar."""
    shots = [frame(path, a + (b - a) * at, 256) for at in (0.03, 0.5, 0.95)]
    page = Image.new("RGB", (sum(s.width for s in shots), shots[0].height))
    for k, shot in enumerate(shots):
        page.paste(shot, (k * shot.width, 0))
    return page


def narration(path: Path) -> list[tuple[float, float, str]]:
    from faster_whisper import WhisperModel

    segments, _ = WhisperModel(settings.WHISPER_MODEL, device="cpu", compute_type="int8").transcribe(str(path), vad_filter=True)
    return [(s.start, s.end, s.text.strip()) for s in segments]


def describe(pieces: list[tuple[float, float]], images: list[Image.Image], said: list[tuple[float, float, str]], title: str, year: int) -> dict[int, Shot]:
    from google import genai
    from google.genai import types

    system = f"""Eres archivero de cine. Catalogas «{title}», rodada en {year}. Te doy sus planos en orden, uno por imagen, con tres momentos de cada uno (principio, mitad y final), y con lo que dice la narración en ese momento si la tiene.
Un cartel explica los planos que le siguen, hasta el cartel siguiente. El lugar y las personas solo se anotan si lo dice un cartel o la narración: no los adivines por lo que se ve ni por lo que sepas de otros sitios."""
    found, cards = {}, {}
    # A veces el modelo se salta planos: lo que falte se vuelve a preguntar.
    for turn in [list(range(k, min(k + BATCH, len(pieces)))) for k in range(0, len(pieces), BATCH)] + [None, None]:
        batch = turn if turn is not None else [n for n in range(len(pieces)) if n not in found][:BATCH]
        if not batch:
            continue
        carry = next((cards[n] for n in sorted(cards, reverse=True) if n < batch[0]), "")
        contents: list = [f"Último cartel antes de estos planos: {carry}"] if carry else []
        for n in batch:
            a, b = pieces[n]
            words = " ".join(t for x, y, t in said if y > a - 3 and x < b + 1)
            buffer = BytesIO()
            images[n].save(buffer, "JPEG", quality=85)
            contents += [f"PLANO {n}" + (f" · narración: {words}" if words else ""), types.Part.from_bytes(data=buffer.getvalue(), mime_type="image/jpeg")]

        def ask(model: str) -> Shots:
            client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options={"timeout": 150000})
            response = client.models.generate_content(model=model, contents=contents, config=types.GenerateContentConfig(
                system_instruction=system, temperature=0.1, response_mime_type="application/json", response_schema=Shots, thinking_config=thinking_for(model)))
            return Shots.model_validate_json(response.text or "")

        for shot in _cascade(ask, "catálogo de la película", quick=True).shots:
            if shot.n in batch:
                found[shot.n] = shot
                if shot.kind == "cartel" and shot.text:
                    cards[shot.n] = shot.text
    for n in sorted(cards):
        logger.info("Cartel en {:.0f} s: {}", pieces[n][0], cards[n])
    return found


def sheet(rows: list[tuple[dict, Image.Image]], target: Path) -> None:
    from PIL import ImageFont

    font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 15)
    w, h, columns = 520, 190, 4
    page = Image.new("RGB", (w * columns, h * -(-len(rows) // columns)), (24, 24, 24))
    draw = ImageDraw.Draw(page)
    for k, (shot, image) in enumerate(rows):
        x, y = w * (k % columns), h * (k // columns)
        image = image.copy()
        image.thumbnail((w - 6, 130))
        page.paste(image, (x, y))
        text, line, top = f"{shot['n']} [{shot['place'] or '¿?'}] {shot['people'] and shot['people'] + ': '}{shot['shows']}", "", y + 131
        for word in text.split():
            if draw.textlength(line + word, font=font) > w - 8:
                draw.text((x + 2, top), line, fill="white", font=font)
                line, top = "", top + 16
            line += word + " "
        draw.text((x + 2, top), line, fill="white", font=font)
    page.save(target, quality=88)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("id")
    parser.add_argument("file", type=Path)
    for name in ("url", "title", "credit", "page"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument("--spoken", action="store_true", help="La película tiene narración: se transcribe para saber qué lugar es cada plano")
    parser.add_argument("--country", default="Venezuela")
    args = parser.parse_args()
    pieces = split(args.file)
    logger.info("{}: {} planos.", args.title, len(pieces))
    images = [strip(args.file, a, b) for a, b in pieces]
    found = describe(pieces, images, narration(args.file) if args.spoken else [], args.title, args.year)
    shots, rows = [], []
    for n, (a, b) in enumerate(pieces):
        shot = found.get(n)
        if shot and shot.kind == "plano" and shot.clear:
            entry = {"n": n, "a": a, "b": b, "shows": shot.shows.strip().rstrip("."), "place": shot.place.strip(), "people": shot.people.strip()}
            shots.append(entry)
            rows.append((entry, images[n]))
    library = json.loads(LIBRARY.read_text(encoding="utf-8")) if LIBRARY.is_file() else {"films": []}
    film = {"id": args.id, "title": args.title, "year": args.year, "country": args.country, "credit": args.credit, "license": "dominio público", "url": args.url, "page": args.page, "shots": shots}
    library["films"] = sorted([f for f in library["films"] if f["id"] != args.id] + [film], key=lambda f: f["year"])
    LIBRARY.write_text(json.dumps(library, ensure_ascii=False, indent=1), encoding="utf-8")
    target = args.file.with_suffix(".hoja.jpg")
    sheet(rows, target)
    logger.success("{} planos en la filmoteca. Compruébalos en {} y borra los que no valgan.", len(shots), target)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()

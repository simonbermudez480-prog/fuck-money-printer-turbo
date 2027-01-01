"""
Exportador automático de documentales históricos a la web (Web Hub).
Lee las carpetas de trabajos en JOBS_DIR, extrae los guiones, imágenes y publicaciones,
e incorpora crónicas extendidas si existen en cada trabajo, generando
web_hub/src/data/stories.json junto con portadas optimizadas en web_hub/public/covers/.

No modifica ningún archivo de los videos ni del motor de producción audiovisual.
"""
import argparse
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from src.config import JOBS_DIR

WEB_DIR = ROOT / "web_hub"
DATA_DIR = WEB_DIR / "src" / "data"
COVERS_DIR = WEB_DIR / "public" / "covers"


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return re.sub(r"[-\s]+", "-", text)


def clean_title(title: str) -> str:
    title = re.sub(r"\s*\|?\s*#\w+", "", title)
    title = re.sub(r"#\w+", "", title)
    # limpiar emojis o caracteres raros
    title = "".join(ch for ch in title if ord(ch) <= 0xFFFF and not 0x2600 <= ord(ch) <= 0x27BF and ord(ch) != 0xFE0F).strip()
    title = re.sub(r"\s*\|\s*$", "", title)
    return title.strip()


def infer_category(title: str, tags: list[str]) -> str:
    combined = f"{title} {' '.join(tags)}".lower()
    if any(k in combined for k in ("espía", "espia", "secreto", "cia", "operación", "operacion", "d.b. cooper", "engano", "garbo")):
        return "Espionaje & Secretos"
    if any(k in combined for k in ("independencia", "bolivar", "bolívar", "libertad", "sucre", "margarita", "carabobo", "soublette", "urdaneta", "arismendi", "camejo", "ribas")):
        return "Gesta Independentista"
    if any(k in combined for k in ("guerra", "batalla", "ejercito", "ejército", "combate", "hitler", "nazi", "11s", "chernobil", "chernóbil", "guam")):
        return "Grandes Batallas & Guerras"
    if any(k in combined for k in ("robo", "estafa", "lupin", "banco", "crimen", "torre eiffel", "lustig", "macgregor", "poyais", "belfort")):
        return "Grandes Golpes & Estafas"
    if any(k in combined for k in ("silbon", "silbón", "tsunami", "perro", "yegua", "fantasma", "leyenda", "curioso", "misterio")):
        return "Misterios & Curiosidades"
    if any(k in combined for k in ("nintendo", "tetris", "nestle", "nestlé", "koenigsegg", "gaming", "hollywood")):
        return "Sociedad & Cultura"
    return "Crónicas Históricas"


def parse_youtube_id(url: str) -> str:
    if not url:
        return ""
    m = re.search(r"(?:v=|\/shorts\/|\/embed\/|youtu\.be\/)([a-zA-Z0-9_-]{11})", url)
    return m.group(1) if m else ""


def export_all():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COVERS_DIR.mkdir(parents=True, exist_ok=True)

    jobs_by_slug = {}

    for d in JOBS_DIR.glob("*/"):
        script_file = d / "script.json"
        if not script_file.exists():
            continue
        try:
            script = json.loads(script_file.read_text(encoding="utf-8"))
        except Exception:
            continue

        report_file = d / "quality_report.json"
        report = {}
        if report_file.exists():
            try:
                report = json.loads(report_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        pub_file = d / "publication.json"
        pub = {}
        if pub_file.exists():
            try:
                pub = json.loads(pub_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        raw_title = script.get("metadata", {}).get("title") or report.get("title") or d.name
        title = clean_title(raw_title)
        slug = slugify(title)
        if not slug or len(slug) < 3:
            slug = slugify(d.name)

        created = report.get("created_at") or datetime.fromtimestamp(d.stat().st_mtime).isoformat()

        # Si ya existe, nos quedamos con el más reciente
        if slug in jobs_by_slug and jobs_by_slug[slug]["created"] > created:
            continue

        tags = script.get("metadata", {}).get("tags", [])
        category = infer_category(title, tags)
        description = script.get("metadata", {}).get("description") or ""
        closing_question = script.get("closing_question") or report.get("closing_question") or ""
        scenes = script.get("scenes", [])

        # Extraer enlaces
        platforms = pub.get("platforms", {})
        yt_link = (platforms.get("youtube") or {}).get("link", "")
        ig_link = (platforms.get("instagram") or {}).get("link", "")
        tt_link = (platforms.get("tiktok") or {}).get("link", "")
        yt_id = parse_youtube_id(yt_link)

        # Verificar si existe crónica histórica extendida
        chronicle_file = d / "extended_chronicle.json"
        extended_data = None
        if chronicle_file.exists():
            try:
                extended_data = json.loads(chronicle_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        # Calcular palabras y tiempo de lectura
        base_words = sum(len(s.get("narration_text", "").split()) for s in scenes)
        if extended_data:
            total_words = extended_data.get("word_count", base_words)
            reading_time_min = extended_data.get("reading_time_min", max(5, round(total_words / 160)))
            has_extended = True
        else:
            total_words = base_words
            reading_time_min = max(1, round(total_words / 140))
            has_extended = False

        # Portada: buscar primera imagen aprobada o disponible
        images_dir = d / "images"
        cover_filename = f"{slug}.jpg"
        cover_dest = COVERS_DIR / cover_filename
        cover_exported = False

        if images_dir.exists():
            img_candidates = sorted(images_dir.glob("scene_*.png")) + sorted(images_dir.glob("scene_*.jpg"))
            if img_candidates:
                try:
                    with Image.open(img_candidates[0]) as im:
                        im = im.convert("RGB")
                        if im.width > 960:
                            h = int(im.height * 960 / im.width)
                            im = im.resize((960, h), Image.Resampling.LANCZOS)
                        im.save(cover_dest, "JPEG", quality=85)
                        cover_exported = True
                except Exception as e:
                    print(f"Aviso al optimizar portada de {slug}: {e}")

        # Estructurar escenas para el artículo
        clean_scenes = []
        for s in scenes:
            clean_scenes.append({
                "id": s.get("scene_id"),
                "text": s.get("narration_text", ""),
                "duration": s.get("duration", 0),
            })

        jobs_by_slug[slug] = {
            "slug": slug,
            "title": title,
            "category": category,
            "description": description,
            "tags": tags[:6],
            "created": created,
            "closing_question": closing_question,
            "total_words": total_words,
            "reading_time_min": reading_time_min,
            "has_cover": cover_exported,
            "cover_url": f"/covers/{cover_filename}" if cover_exported else None,
            "youtube_url": yt_link or None,
            "youtube_id": yt_id or None,
            "instagram_url": ig_link or None,
            "tiktok_url": tt_link or None,
            "scenes": clean_scenes,
            "has_extended": has_extended,
            "extended_article": extended_data,
        }

    stories = sorted(jobs_by_slug.values(), key=lambda s: s["created"], reverse=True)
    out_file = DATA_DIR / "stories.json"
    out_file.write_text(json.dumps(stories, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n¡Exportación completada con éxito!")
    print(f"Total de historias históricas exportadas: {len(stories)}")
    print(f"Historias con crónica extendida: {sum(1 for s in stories if s['has_extended'])}")
    print(f"Archivo de datos: {out_file}")
    print(f"Portadas optimizadas en: {COVERS_DIR}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Exportador web de documentales.")
    parser.add_argument("--expand-job", help="Ruta de un trabajo para generar su crónica extendida y luego exportar.")
    parser.add_argument("--deploy", action="store_true", help="Despliega a Vercel tras exportar.")
    args = parser.parse_args()
    if not (WEB_DIR / "package.json").is_file():
        from src.logger import logger
        logger.error("Esta copia no incluye la web de crónicas (carpeta web_hub).")
        sys.exit(1)

    if args.expand_job:
        from src.web_chronicle import generate_extended_chronicle_for_job, sync_and_deploy_web
        job_dir = Path(args.expand_job)
        generate_extended_chronicle_for_job(job_dir, force=True)
        sync_and_deploy_web(job_dir=job_dir, deploy=args.deploy)
    else:
        export_all()
        if args.deploy:
            from src.web_chronicle import sync_and_deploy_web
            sync_and_deploy_web(deploy=True)

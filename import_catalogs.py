"""Build native catalog records and galleries from the two original brochures."""
import json
from pathlib import Path

import pymupdf
from PIL import Image

root = Path("public/media")
catalogs = {}
for section in ("conceptos", "portafolio"):
    records = []
    destination = root / section
    destination.mkdir(exist_ok=True)
    with pymupdf.open(root / (section + ".pdf")) as document:
        for index, page in enumerate(document, 1):
            if section == "conceptos" and index in (1, len(document)):
                continue
            lines = []
            for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
                for line in block.get("lines", []):
                    spans = line["spans"]
                    value = "".join(span["text"] for span in spans).strip()
                    if value:
                        lines.append((max(span["size"] for span in spans), value))
            photos = []
            for info in page.get_image_info(xrefs=True):
                box = pymupdf.Rect(info["bbox"]) & page.rect
                if box.is_empty or box.width < 25 or box.height < 25:
                    continue
                xref = info["xref"]
                name = f"foto-{xref}.webp" if xref else f"pagina-{index}-{len(photos)}.webp"
                path = destination / name
                if not path.exists():
                    pix = pymupdf.Pixmap(document, xref) if xref else page.get_pixmap(clip=box)
                    if pix.colorspace is None:
                        continue
                    if pix.colorspace.n != 3:
                        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
                    photo = Image.frombytes("RGBA" if pix.alpha else "RGB", (pix.width, pix.height), pix.samples)
                    photo.save(path, lossless=True, method=6)
                url = "/" + str(path.relative_to("public"))
                if url not in photos:
                    photos.append(url)
            if not photos or (section == "portafolio" and index == 9):
                path = destination / f"lamina-{index}.webp"
                pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
                Image.frombytes("RGB", (pix.width, pix.height), pix.samples).save(path, quality=95, method=6)
                photos.append("/" + str(path.relative_to("public")))
            if lines:
                size = max(s for s, v in lines)
                heading = [v for s,v in lines if s >= size - 0.4]
                title = " ".join(heading)
                description = "\n".join(v for s,v in lines if s < size - 0.4)
            else:
                title = f"{section.capitalize()} · {index}"
                description = ""
            records.append(dict(title=title, description=description, photos=photos, video="", quote="", client=""))
    catalogs[section] = records
Path("catalogos.json").write_text(json.dumps(catalogs, ensure_ascii=False))

# Keep originals for detail pages and generate only variants that save bytes.
catalog_photos = {Path("public" + url) for records in catalogs.values() for record in records for url in record["photos"]}
event_photos = {photo for photo in (root / "eventos").glob("*.webp") if ".variant-" not in photo.stem}
for original in sorted(catalog_photos | event_photos):
    original_bytes = original.stat().st_size
    widths = (320, 480, 840, 1280) if original in event_photos else (480, 840, 1280)
    with Image.open(original) as photo:
        for width in widths:
            if photo.width <= width:
                continue
            resized = photo.resize((width, max(1, round(photo.height * width / photo.width))),
                                   Image.Resampling.LANCZOS)
            variant = original.with_name(f"{original.stem}.variant-{width}.webp")
            resized.save(variant, "WEBP", quality=82, method=4)
            if variant.stat().st_size >= original_bytes:
                variant.unlink()

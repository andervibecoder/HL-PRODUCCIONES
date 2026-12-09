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
                    photo.thumbnail((1600, 1600))
                    photo.save(path, quality=86)
                url = "/" + str(path.relative_to("public"))
                if url not in photos:
                    photos.append(url)
            print(section, index, " · ".join(f"{size:.0f}:{v}" for size,v in lines)[:1500], flush=True)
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

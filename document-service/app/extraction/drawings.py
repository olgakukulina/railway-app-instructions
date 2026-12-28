from __future__ import annotations

import io
import logging
from pathlib import Path

import pdfplumber
from docx import Document
from docx.oxml.ns import qn
from PIL import Image

MIN_DRAWING_WIDTH_PT = 1000
TARGET_WIDTH_PX = 3000
PALETTE_COLORS = 64
MIN_EMBEDDED_WIDTH_PX = 500
MIN_EMBEDDED_ASPECT = 1.15
VML_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"

log = logging.getLogger(__name__)


def render_drawings(pdf_path: str, out_dir: str) -> list[dict]:
    drawings: list[dict] = []
    with pdfplumber.open(pdf_path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            if page.width < MIN_DRAWING_WIDTH_PT or page.width < page.height * 1.2:
                continue
            resolution = TARGET_WIDTH_PX * 72 / float(page.width)
            image = page.to_image(resolution=resolution).original.convert("RGB")
            image = image.quantize(colors=PALETTE_COLORS)
            kind = "plan" if not drawings else "profile"
            path = Path(out_dir) / f"{kind}_p{number}.png"
            image.save(path, optimize=True)
            drawings.append({"kind": kind, "page": number, "path": str(path)})
    return drawings


def _paragraph_text(paragraph_element) -> str:
    return "".join(node.text or "" for node in paragraph_element.iter(qn("w:t"))).strip()


def _image_relationship_ids(paragraph_element) -> list[str]:
    ids: list[str] = []
    for blip in paragraph_element.iter(qn("a:blip")):
        rid = blip.get(qn("r:embed"))
        if rid:
            ids.append(rid)
    for image in paragraph_element.iter(VML_IMAGEDATA):
        rid = image.get(qn("r:id"))
        if rid:
            ids.append(rid)
    return ids


def _image_topic(text: str) -> str | None:
    low = text.lower()
    if "продольн" in low and "профил" in low:
        return "profile"
    if "схем" in low or "план" in low:
        return "plan"
    return None


def _to_rgb_white_background(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    return image.convert("RGB")


def extract_docx_images(docx_path: str, out_dir: str) -> list[dict]:
    """Extract large embedded pictures from a DOC/DOCX tech passport.

    DOC files are converted to DOCX by LibreOffice before this function is
    called, so both formats use the same image extraction path. The first
    unlabelled large landscape image is treated as the track plan, the rest
    as longitudinal profiles (the same convention as the PDF page path).
    """
    document = Document(docx_path)
    context_topic: str | None = None
    seen_parts: set[str] = set()
    extracted: list[dict] = []

    for index, paragraph in enumerate(document.element.body.iter(qn("w:p")), start=1):
        context_topic = _image_topic(_paragraph_text(paragraph)) or context_topic
        for rid in _image_relationship_ids(paragraph):
            part = document.part.related_parts.get(rid)
            if part is None or not hasattr(part, "blob"):
                continue
            part_name = str(part.partname)
            if part_name in seen_parts:
                continue
            seen_parts.add(part_name)

            try:
                image = Image.open(io.BytesIO(part.blob))
                image.load()
            except Exception:  # noqa: BLE001 - unsupported EMF/WMF or corrupt media
                log.warning("Cannot read embedded image %s in %s", part_name, docx_path)
                continue

            width, height = image.size
            kind = context_topic
            if kind is None:
                if width < MIN_EMBEDDED_WIDTH_PX or width < height * MIN_EMBEDDED_ASPECT:
                    continue
                kind = "auto"

            extracted.append({
                "kind": kind,
                "page": index,
                "order": len(extracted) + 1,
                "image": _to_rgb_white_background(image),
            })

    has_plan = any(item["kind"] == "plan" for item in extracted)
    for item in extracted:
        if item["kind"] != "auto":
            continue
        if not has_plan:
            item["kind"] = "plan"
            has_plan = True
        else:
            item["kind"] = "profile"

    result: list[dict] = []
    for item in extracted:
        path = Path(out_dir) / f"{item['kind']}_{item['order']}.png"
        item["image"].save(path, format="PNG", optimize=True)
        result.append({"kind": item["kind"], "page": item["page"], "path": str(path)})
    return result

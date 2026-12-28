"""Render separately uploaded plan/profile files as task drawings.

The text part of a technical passport is parsed elsewhere. This module
handles optional files that a user uploads for a task which is waiting for
its schema/plan and/or longitudinal profile. A separate profile is also
passed through the existing OCR/profile reader so slope detection keeps
working for split passports.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from uuid import uuid4

import cv2
import numpy as np
import pdfplumber
from PIL import Image, ImageOps

from .drawings import PALETTE_COLORS, TARGET_WIDTH_PX
from .profiles import detect_rotation, profile_items_for_page, read_profile_page

PART_LABELS = {
    "plan": "Схема",
    "profile": "Продольный профиль",
}


def _fit_width(image: Image.Image) -> Image.Image:
    if image.width <= TARGET_WIDTH_PX:
        return image
    height = max(1, round(image.height * TARGET_WIDTH_PX / image.width))
    return image.resize((TARGET_WIDTH_PX, height), Image.Resampling.LANCZOS)


def _save_image(image: Image.Image, out_dir: str, kind: str) -> str:
    path = Path(out_dir) / f"{kind}_{uuid4().hex}.png"
    _fit_width(image).convert("RGB").quantize(colors=PALETTE_COLORS).save(
        path, format="PNG", optimize=True
    )
    return str(path)


def _label(kind: str, source_file: str, page_number: int, page_count: int) -> str:
    label = f"{PART_LABELS.get(kind, kind)} · {source_file}"
    if page_count > 1:
        label += f", стр. {page_number}"
    return label


def _rotate_plan(image: Image.Image) -> Image.Image:
    array = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    rotation = detect_rotation(array, min_confidence=2.0)
    if not rotation:
        return image
    return image.rotate(-rotation, expand=True, fillcolor=(255, 255, 255))


def _plan_images(source_path: Path) -> list[Image.Image]:
    suffix = source_path.suffix.lower()
    if suffix == ".pdf":
        images = []
        with pdfplumber.open(str(source_path)) as pdf:
            for page in pdf.pages:
                resolution = TARGET_WIDTH_PX * 72 / float(page.width)
                rendered = page.to_image(resolution=resolution).original.convert("RGB")
                images.append(_rotate_plan(rendered))
        return images

    image = ImageOps.exif_transpose(Image.open(source_path)).convert("RGB")
    image.load()
    return [_rotate_plan(image)]


def _profile_pages(source_path: Path) -> list[dict]:
    suffix = source_path.suffix.lower()
    if suffix == ".pdf":
        with pdfplumber.open(str(source_path)) as pdf:
            page_count = len(pdf.pages)
        return [
            read_profile_page(str(source_path), page_number, include_image=True)
            for page_number in range(1, page_count + 1)
        ]

    image = ImageOps.exif_transpose(Image.open(source_path)).convert("RGB")
    image.load()
    with tempfile.TemporaryDirectory(prefix="profile_image_pdf_") as directory:
        pdf_path = Path(directory) / "profile.pdf"
        image.save(pdf_path, format="PDF", resolution=300.0)
        return [read_profile_page(str(pdf_path), 1, include_image=True)]


def extract_source_part(
    source_path: str,
    *,
    kind: str,
    source_file: str,
    out_dir: str,
    start_page: int,
    known_tracks: list[str],
) -> dict:
    """Return drawing entries and (for profiles) slope data for one source part.

    ``start_page`` is the first synthetic page id. Separate uploaded parts use
    negative page ids so they never collide with pages of the main text PDF.
    """

    if kind not in PART_LABELS:
        raise ValueError(f"Неизвестный тип части паспорта: {kind}")

    path = Path(source_path)
    drawings: list[dict] = []
    profiles: list[dict] = []
    page = start_page

    if kind == "plan":
        images = _plan_images(path)
        for index, image in enumerate(images, start=1):
            drawings.append({
                "kind": kind,
                "page": page,
                "path": _save_image(image, out_dir, kind),
                "label": _label(kind, source_file, index, len(images)),
                "source_file": source_file,
            })
            page -= 1
    else:
        pages = _profile_pages(path)
        for index, page_data in enumerate(pages, start=1):
            image_array = page_data["image"]
            image = Image.fromarray(cv2.cvtColor(image_array, cv2.COLOR_BGR2RGB))
            drawings.append({
                "kind": kind,
                "page": page,
                "path": _save_image(image, out_dir, kind),
                "label": _label(kind, source_file, index, len(pages)),
                "source_file": source_file,
            })
            for item in profile_items_for_page(page_data, known_tracks):
                item = dict(item)
                item["page"] = page
                profiles.append(item)
            page -= 1

    return {
        "drawings": drawings,
        "profiles": profiles,
        "next_page": page,
    }

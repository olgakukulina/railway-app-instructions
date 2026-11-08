"""
Чертежи из PDF техпаспорта: план путей и продольные профили.

В изученных паспортах это последние листы формата A3 и шире, экспортированные
из CAD: надписи на них нарисованы линиями, поэтому извлечь текст и узнать лист
по штампу нельзя. Опознаём по форме листа: альбомный и шире A4. Порядок во всех
паспортах одинаковый — сначала «План путей», затем «Продольный профиль» по путям.
"""
from __future__ import annotations

from pathlib import Path

import pdfplumber

MIN_DRAWING_WIDTH_PT = 1000   # A4 альбомный — 842 pt, A3 — 1191 pt
TARGET_WIDTH_PX = 3000        # ~300 dpi при вставке на всю ширину альбомного листа
PALETTE_COLORS = 64           # чертежи почти одноцветные — палитра сильно уменьшает PNG


def render_drawings(pdf_path: str, out_dir: str) -> list[dict]:
    """Рендерит листы-чертежи в PNG. Возвращает [{"kind", "page", "path"}] в порядке листов."""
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

"""Convert AI document_sections → assembler InstructionDocument JSON."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any


SECTION_ORDER = [
    "ОБЩАЯ ХАРАКТЕРИСТИКА ПУТИ НЕОБЩЕГО ПОЛЬЗОВАНИЯ",
    "ПОРЯДОК ПОДАЧИ И УБОРКИ ВАГОНОВ",
    "МАНЕВРОВАЯ РАБОТА",
    "ЗАКРЕПЛЕНИЕ ВАГОНОВ",
    "ТЕХНИКА БЕЗОПАСНОСТИ",
]

_TABLE_REF_RE = re.compile(
    r"(?im)^\s*(см\.?\s*)?таблиц\w*\s+\d+(?:\.\d+)?.*$"
)


def _clean_ai_text(text: str) -> str:
    """Убираем отсылки к таблицам и оборванные хвосты вроде «Согласно ведомости (»."""
    lines = []
    for line in str(text or "").splitlines():
        if _TABLE_REF_RE.match(line.strip()):
            continue
        line = re.sub(
            r"\s*(?:см\.?\s*)?таблиц\w*\s+\d+(?:\.\d+)*(?:[^.]*\.)?",
            "",
            line,
            flags=re.IGNORECASE,
        ).strip()
        line = re.sub(r"[\s(,\-–—]*$", "", line).strip()
        if line:
            lines.append(line)
    cleaned = "\n".join(lines).strip()
    cleaned = re.sub(r"\(\s*$", "", cleaned).strip()
    return cleaned


def to_assembler_document(
    task_id: str,
    passport_data: dict[str, Any],
    ai_result: dict[str, Any],
    region: str = "chita",
) -> dict[str, Any]:
    meta = passport_data.get("meta") or {}
    station_name = (
        ai_result.get("station")
        or meta.get("station_name")
        or "Неизвестная станция"
    )
    organization = meta.get("company_name") or ""
    sec1 = passport_data.get("section_1_general_characteristics") or {}
    s1_1_data = (sec1.get("1.1") or {}).get("data") or {}
    s1_2_data = (sec1.get("1.2") or {}).get("data") or {}
    s1_3_data = (sec1.get("1.3") or {}).get("data") or {}
    s1_5_data = (sec1.get("1.5") or {}).get("data") or []

    track = (
        ai_result.get("track")
        or meta.get("path_numbers")
        or s1_1_data.get("path_numbers")
        or ""
    )
    if isinstance(track, list):
        track = ", ".join(str(x) for x in track if x)

    locomotives = (
        ai_result.get("locomotives")
        or s1_2_data.get("locomotive_series")
        or ""
    )
    if isinstance(locomotives, list):
        locomotives = ", ".join(str(x) for x in locomotives if x)

    junction = (
        ai_result.get("junction")
        or s1_3_data.get("junction_raw")
        or ""
    )

    raw_safety = (
        ai_result.get("safety_devices")
        or s1_5_data
        or []
    )
    if isinstance(raw_safety, list):
        parts = []
        for item in raw_safety:
            if isinstance(item, dict):
                desc = " ".join(
                    str(item.get(k))
                    for k in ("device_type", "device_id", "picket", "throw_direction")
                    if item.get(k)
                )
                if desc:
                    parts.append(desc)
            elif item:
                parts.append(str(item))
        safety_devices = "; ".join(parts)
    else:
        safety_devices = str(raw_safety)

    document_sections = ai_result.get("document_sections") or {}
    sections: list[dict[str, Any]] = []
    order = 1

    for title in SECTION_ORDER:
        text = document_sections.get(title)
        if text is None:
            continue
        sections.append(
            {
                "id": f"{order:04d}",
                "order": order,
                "title": title.title() if title.isupper() else title,
                "text": _clean_ai_text(str(text)),
                "tables": [],
            }
        )
        order += 1

    for title, text in document_sections.items():
        if title in SECTION_ORDER:
            continue
        sections.append(
            {
                "id": f"{order:04d}",
                "order": order,
                "title": str(title),
                "text": _clean_ai_text(str(text)),
                "tables": [],
            }
        )
        order += 1

    if not sections:
        sections.append(
            {
                "id": "0001",
                "order": 1,
                "title": "Общие сведения",
                "text": "Текст инструкции не был сгенерирован.",
                "tables": [],
            }
        )

    appendices = ai_result.get("appendices") or []

    return {
        "document_id": task_id,
        "station_name": station_name,
        "region": region,
        "organization": organization,
        "track": str(track),
        "locomotives": str(locomotives),
        "junction": str(junction),
        "safety_devices": str(safety_devices),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sections": sections,
        "appendices": appendices,
        "missing_data": ai_result.get("missing_data") or [],
    }
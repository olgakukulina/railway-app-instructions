from __future__ import annotations
import logging
import math
import re
from typing import Any

log = logging.getLogger(__name__)

TRACK_HEADERS = [
    "№ Пути", "Назначение пути", "Границы пути (От)", "Границы пути (До)",
    "Полная длина, м", "Полезная длина, м", "Вместимость, усл. ваг.",
    "Вместимость мест погрузки и выгрузки, физ.ваг.", "Мин. радиус кривых, м",
    "Максимальный уклон (В какую сторону)", "Максимальный уклон (Величина, тыс.)",
    "Тип рельсов", "Макс. допус. скор. движ., км/ч", "Наличие электрич. изоляции пути",
]
TRACK_HEADER_STRUCTURE = [
    (2, 1, "№ Пути"), (2, 1, "Назначение пути"),
    (1, 2, "Границы пути"),
    (2, 1, "Полная длина, м"), (2, 1, "Полезная длина, м"),
    (2, 1, "Вместимость, усл. ваг."), (2, 1, "Вместимость мест погрузки и выгрузки, физ.ваг."),
    (2, 1, "Мин. радиус кривых, м"),
    (1, 2, "Максимальный уклон"),
    (2, 1, "Тип рельсов"), (2, 1, "Макс. допус. скор. движ., км/ч"),
    (2, 1, "Наличие электрич. изоляции пути"),
    (1, 1, "От"), (1, 1, "До"),
    (1, 1, "В какую сторону"), (1, 1, "Величина, тыс."),
]

SWITCH_HEADERS = [
    "Номер стрелочного перевода", "Способ управления стрелкой",
    "Кто переводит стрелку", "Тип рельсов", "Марка крестовины",
    "Допускаемая скорость движения (км/час) по прямому пути",
    "Допускаемая скорость движения (км/час) на боковой путь", "Вид перевода",
]
SWITCH_HEADER_STRUCTURE = [
    (2, 1, "Номер стрелочного перевода"), (2, 1, "Способ управления стрелкой"),
    (2, 1, "Кто переводит стрелку"), (2, 1, "Тип рельсов"), (2, 1, "Марка крестовины"),
    (1, 2, "Допускаемая скорость движения (км/час)"), (2, 1, "Вид перевода"),
    (1, 1, "по прямому пути"), (1, 1, "на боковой путь"),
]

BRAKE_HEADERS = [
    "№ пути", "Максимальный уклон", "С какой стороны производится закрепление",
    "Нормы закрепления (Количество тормозных башмаков)",
    "Нормы закрепления (Количество осей)",
    "Кто и когда производит закрепление", "Кто и когда снимает закрепление",
]
BRAKE_HEADER_STRUCTURE = [
    (2, 1, "№ пути"), (2, 1, "Максимальный уклон"),
    (2, 1, "С какой стороны производится закрепление"),
    (1, 2, "Нормы закрепления"),
    (2, 1, "Кто и когда производит закрепление"), (2, 1, "Кто и когда снимает закрепление"),
    (1, 1, "Количество тормозных башмаков"), (1, 1, "Количество осей"),
]


REGISTRY_BORDER_SZ = 6
NORMS_BORDER_SZ = 18


def _empty_table(headers: list[str], header_structure: list) -> dict:
    return {
        "headers": headers,
        "header_structure": header_structure,
        "rows": [["-"] * len(headers)],
        "numbered": True,
    }


def build_appendices(passport_data: dict[str, Any]) -> list[dict[str, Any]]:
    appendices: list[dict[str, Any]] = []
    meta = passport_data.get("meta") or {}

    def subject(ending: str) -> str:
        company = str(meta.get("company_name") or "").strip()
        station = str(meta.get("station_name") or "").strip()
        parts = [f" {company}" if company else ""]
        if station:
            parts.append(f"{',' if company else ''} примыкающ{ending} к железнодорожной станции {station}")
        return "".join(parts)

    # Приложение 1 - Схема
    appendices.append({
        "title": f"Схема железнодорожного пути необщего пользования{subject('его')}",
        "type": "image",
        "orientation": "landscape",
        "images": _drawings(passport_data, "plan"),
        "source_url": "images/appendix1_scheme.png",
    })

    # Приложение 2 - Ведомость путей (с объединёнными заголовками)
    appendices.append({
        "title": f"Ведомость железнодорожного пути необщего пользования{subject('его')}",
        "type": "table",
        "orientation": "landscape",
        "table": {**(_build_track_registry(passport_data) or _empty_table(TRACK_HEADERS, TRACK_HEADER_STRUCTURE)),
                  "border_sz": REGISTRY_BORDER_SZ},
    })

    # Приложение 3 - Ведомость стрелочных переводов
    appendices.append({
        "title": f"Ведомость стрелочных переводов железнодорожного пути необщего пользования{subject('его')}",
        "type": "table",
        "orientation": "landscape",
        "table": {**(_build_switch_registry(passport_data) or _empty_table(SWITCH_HEADERS, SWITCH_HEADER_STRUCTURE)),
                  "border_sz": REGISTRY_BORDER_SZ},
    })

    # Приложение 4 - Нормы закрепления (complex-таблица)
    appendices.append({
        "title": f"Порядок и нормы закрепления вагонов на железнодорожном пути необщего пользования{subject('ем')}",
        "type": "table",
        "orientation": "landscape",
        "table": {**(_build_brake_norms(passport_data) or _empty_table(BRAKE_HEADERS, BRAKE_HEADER_STRUCTURE)),
                  "border_sz": NORMS_BORDER_SZ},
    })

    # Приложение 5 - Продольный профиль
    appendices.append({
        "title": f"Продольный профиль железнодорожного пути необщего пользования{subject('его')}",
        "type": "image",
        "orientation": "landscape",
        "images": _drawings(passport_data, "profile"),
        "source_url": "images/appendix5_profile.png",
    })

    # Приложение 6 - Расчёт норм (complex-приложение: текст → таблица → формулы → текст)
    calc_data = _build_brake_calculation(passport_data)
    appendices.append({
        "title": f"Расчёт норм закрепления вагонов на железнодорожном пути необщего пользования{subject('ем')}",
        "type": "complex",
        "orientation": "portrait",
        "blocks": calc_data["blocks"] if calc_data else [],
    })

    # Приложение 7 - Схема маршрута
    route_images = _drawings(passport_data, "route")
    if route_images:
        appendices.append({
            "title": f"Схема маршрута технологического прохода по железнодорожному пути необщего пользования{subject('ему')}",
            "type": "image",
            "orientation": "landscape",
            "images": route_images,
            "source_url": "images/appendix7_techpass.png",
        })

    log.info("Собрано приложений: %s", len(appendices))
    return appendices


def _drawings(passport_data: dict, kind: str) -> list[dict]:
    return [
        {"bucket": d["bucket"], "object_key": d["object_key"]}
        for d in passport_data.get("drawings") or []
        if d.get("kind") == kind and d.get("object_key")
    ]


_PATH_NUM_RE = re.compile(r"^\d+[а-яa-z]?$", re.IGNORECASE)


def _find_col(headers: list, *keywords: str) -> int | None:
    for idx, header in enumerate(headers):
        low = str(header).lower()
        if any(k in low for k in keywords):
            return idx
    return None


CONDITIONAL_WAGON_M = 14.0


def _conditional_wagons(useful_length: str) -> str:
    try:
        meters = float(str(useful_length).replace(",", ".").replace(" ", ""))
    except ValueError:
        return "-"
    return str(math.floor(meters / CONDITIONAL_WAGON_M))


def _cell(row: list, idx: int | None, default: str = "-") -> str:
    if idx is None or idx >= len(row):
        return default
    value = str(row[idx]).strip()
    return value or default


def _build_track_registry(passport_data: dict) -> dict | None:
    tracks: dict[str, dict] = {}
    rails: dict[str, list[str]] = {}

    for table in passport_data.get("source_tables", []):
        title = str(table.get("title", "")).lower()
        headers = table.get("headers") or []
        rows = table.get("rows") or []
        headers_str = " ".join(str(h).lower() for h in headers)

        is_registry = ("ведомость путей" in title or ("границ" in headers_str and "специализац" in headers_str))
        is_lengths = ("длине путей" in title or ("полная" in headers_str and "полезная" in headers_str))
        is_rails = "тип рельсов" in title or "тип рельсов" in headers_str

        num_col = _find_col(headers, "№") or 0
        from_col = _find_col(headers, "(от)", "от пикета")
        to_col = _find_col(headers, "(до)", "до пикета")

        for row in rows:
            if not isinstance(row, list):
                continue
            path_num = _cell(row, num_col, "")
            if not _PATH_NUM_RE.match(path_num):
                continue

            if is_registry:
                track = tracks.setdefault(path_num, {"path_number": path_num})
                track["specialization"] = _cell(row, _find_col(headers, "специализац", "назначен"))
                track["from_label"] = _cell(row, from_col)
                track["to_label"] = _cell(row, to_col)
            elif is_lengths:
                track = tracks.setdefault(path_num, {"path_number": path_num})
                track["length_full_m"] = _cell(row, _find_col(headers, "полная"))
                track["length_useful_m"] = _cell(row, _find_col(headers, "полезн"))
            elif is_rails:
                rail = _cell(row, _find_col(headers, "тип рельсов"), "")
                for part in re.split(r"[,;/\s]+", rail):
                    if part and part not in rails.setdefault(path_num, []):
                        rails[path_num].append(part)

    for path_num, rail_types in rails.items():
        if path_num in tracks:
            tracks[path_num]["rail_type"] = ", ".join(rail_types)

    if not tracks:
        section_1 = passport_data.get("section_1_general_characteristics", {})
        path_lengths = section_1.get("1.6", {}).get("path_lengths", {})
        if path_lengths.get("available"):
            paths = path_lengths.get("data", {}).get("paths", [])
            for p in paths:
                path_num = str(p.get("path_number", "")).strip()
                if not path_num or path_num.lower() == "итого":
                    continue
                tracks[path_num] = {
                    "path_number": path_num,
                    "specialization": p.get("specialization", "-"),
                    "from_label": p.get("from_label", "-"),
                    "to_label": p.get("to_label", "-"),
                    "length_full_m": str(p.get("length_full_m", "-")),
                    "length_useful_m": str(p.get("length_useful_m", "-")),
                }

    if not tracks:
        return None

    rows_out = []
    for path_num, data in sorted(tracks.items()):
        from_label, to_label = data.get("from_label", "-"), data.get("to_label", "-")
        plan = _slope_plan(passport_data, path_num, from_label, to_label, data.get("length_full_m", "-"))
        rows_out.append([
            data.get("path_number", "-"), data.get("specialization", "-"),
            from_label, to_label,
            data.get("length_full_m", "-"), data.get("length_useful_m", "-"),
            _conditional_wagons(data.get("length_useful_m", "-")), "-", "-",
            plan["max_side"] if plan else "-", _fmt(plan["max_slope"]) if plan else "-",
            data.get("rail_type", "-"), "15", "нет",
        ])

    return {
        "headers": TRACK_HEADERS,
        "header_structure": TRACK_HEADER_STRUCTURE,
        "rows": rows_out,
        "numbered": True,
    }


def _build_switch_registry(passport_data: dict) -> dict | None:
    switches: dict[str, dict] = {}

    for table in passport_data.get("source_tables", []):
        title = str(table.get("title", "")).lower()
        headers = table.get("headers") or []
        headers_str = " ".join(str(h).lower() for h in headers)
        if not ("стрелочн" in title or "крестовин" in headers_str):
            continue

        num_col = _find_col(headers, "№") or 0
        kind_col = _find_col(headers, "вид", "тип стрелочного")
        mark_col = _find_col(headers, "марка")

        for row in table.get("rows") or []:
            if not isinstance(row, list):
                continue
            num = _cell(row, num_col, "")
            if not _PATH_NUM_RE.match(num):
                continue
            sw = switches.setdefault(num, {"number": num})
            kind = _cell(row, kind_col, "")
            if "ведомост" in title and kind:
                sw["kind"] = kind
            rail = re.search(r"[РP]\s?\d{2}", kind)
            if rail and "rail_type" not in sw:
                sw["rail_type"] = rail.group(0).replace(" ", "")
            if mark_col is not None and "mark" not in sw:
                sw["mark"] = _cell(row, mark_col)

    if not switches:
        return None

    rows_out = []
    for num, sw in sorted(switches.items(), key=lambda kv: (len(kv[0]), kv[0])):
        kind = sw.get("kind", "-")
        control = "ручное" if "ручн" in kind.lower() else "-"
        rows_out.append([
            num, control, "-", sw.get("rail_type", "-"), sw.get("mark", "-"),
            "-", "-", kind,
        ])

    return {
        "headers": SWITCH_HEADERS,
        "header_structure": SWITCH_HEADER_STRUCTURE,
        "rows": rows_out,
        "numbered": True,
    }


def calculate_brake_shoes(axes: int, slope: float, storm_wind: bool = True) -> int:
    K = (axes * (4 * slope + 1)) / 200
    if storm_wind:
        K += (7 * axes) / 200
    return math.ceil(K)


def _extract_slope_for_path(passport_data: dict, path_num: str) -> float | None:
    for table in passport_data.get("source_tables", []):
        headers = [str(header).lower() for header in table.get("headers") or []]
        if not headers or not re.search(r"пути|путь", headers[0]):
            continue
        columns = [i for i, header in enumerate(headers)
                   if "уклон" in header and any(unit in header for unit in ("‰", "тыс", "промилл"))]
        for row in table.get("rows") or []:
            if not isinstance(row, list) or not row or str(row[0]).strip() != path_num:
                continue
            for i in columns:
                if i < len(row):
                    slope = _parse_slope(row[i])
                    if slope is not None:
                        return slope

    for item in passport_data.get("source_narrative", []):
        text = str(item.get("text", " "))
        pattern = (rf"\bпут(?:ь|и)\s+№?\s*{re.escape(path_num)}(?!\w)"
                   r"[^.;\n]{0,80}?уклон\s*(?:составляет\s*|[=:–—]\s*)?"
                   r"([+−-]?\d+(?:[.,]\d+)?)\s*(?:‰|тыс\.|промилле)")
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return _parse_slope(match.group(1))
    return None


def _parse_slope(value: Any) -> float | None:
    match = re.fullmatch(r"([+−-]?\d+(?:[.,]\d+)?)\s*(?:‰)?", str(value).strip())
    if not match:
        return None
    slope = abs(float(match.group(1).replace(",", ".").replace("−", "-")))
    return slope if slope <= 1000 else None


AXIS_LENGTH_M = 3.5
NORM_AXES = (4, 8, 12, 20, 24, 28)


def _to_float(value) -> float | None:
    try:
        return float(str(value).replace(",", ".").replace(" ", ""))
    except ValueError:
        return None


def _fmt(value: float, digits: int = 2) -> str:
    text = f"{value:.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def _end_name(label: str) -> str:
    if not _known(label):
        return "-"
    name = re.split(r"\s+пк", label, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    return name[:1].upper() + name[1:]


def _read_grade(segment: dict) -> float | None:
    grade = segment.get("grade")
    if grade is not None and abs(grade) <= 60 and "Проверьте фактический уклон" not in segment.get("warnings", []):
        return grade
    return None


def _read_length(segment: dict) -> float | None:
    length = segment.get("length")
    if length and 0 < length <= 2000 and "Проверьте длину" not in segment.get("warnings", []):
        return length
    return None


def _reliable_profile(profile: dict) -> bool:
    segments = profile.get("segments") or []
    return bool(segments) and all(_read_grade(s) is not None and _read_length(s) is not None for s in segments)


def _path_lengths(passport_data: dict) -> dict[str, float]:
    lengths = {}
    path_lengths = (passport_data.get("section_1_general_characteristics") or {}).get("1.6", {}).get("path_lengths", {})
    for path in (path_lengths.get("data") or {}).get("paths") or []:
        meters = _to_float(path.get("length_full_m"))
        if meters:
            lengths[str(path.get("path_number") or "").strip()] = meters
    return lengths


def _profile_owner(passport_data: dict, profile: dict) -> str | None:
    paths = profile.get("paths") or []
    if len(paths) <= 1:
        return paths[0] if paths else None
    total = sum(float(s.get("length") or 0) for s in profile.get("segments") or [])
    lengths = _path_lengths(passport_data)
    candidates = [(abs(math.log(total / lengths[p])), p) for p in paths if lengths.get(p) and total]
    if not candidates:
        return None
    ratio, owner = min(candidates)
    return owner if ratio <= math.log(1.5) else None


def _review_profile(passport_data: dict, path_num: str) -> tuple[int, dict] | None:
    # Only associate highlighted cells when the profile identifies a single track.
    matches = [(index, profile) for index, profile in enumerate(passport_data.get("profiles") or [])
               if profile.get("paths") == [path_num] and profile.get("page")
               and any(s.get("box") for s in profile.get("segments") or [])]
    return matches[0] if len(matches) == 1 else None


def _profile_segments(passport_data: dict, path_num: str, length: str) -> tuple[list[tuple[float, float]], bool] | None:
    overrides = passport_data.get("track_slopes") or {}
    if path_num in overrides:
        slope, meters = overrides[path_num], _to_float(length)
        return ([(slope, meters)], False) if slope is not None and meters and meters > 0 else None
    reviewed = _review_profile(passport_data, path_num)
    if reviewed:
        profile_index, profile = reviewed
        overrides = passport_data.get("segment_slopes") or {}
        segments = []
        for index, segment in enumerate(profile["segments"]):
            grade = overrides.get(f"segment:{profile_index}:{index}", _read_grade(segment))
            meters = _read_length(segment)
            if grade is None or meters is None:
                return None
            segments.append((float(grade), float(meters)))
        return segments, True
    for profile in passport_data.get("profiles") or []:
        if _profile_owner(passport_data, profile) == path_num and _reliable_profile(profile):
            return [(float(s["grade"]), float(s["length"])) for s in profile["segments"]], True
    slope = _extract_slope_for_path(passport_data, path_num)
    meters = _to_float(length)
    if slope is not None and meters:
        return [(slope, meters)], False
    return None


def _slope_plan(passport_data: dict, path_num: str, from_label: str, to_label: str, length: str) -> dict | None:
    found = _profile_segments(passport_data, path_num, length)
    if not found:
        return None
    segments, from_drawing = found
    toward_end = sum(grade * meters for grade, meters in segments) >= 0
    ordered = list(reversed(segments)) if toward_end else list(segments)
    rows, cum_axes, cum_shoes = [], 0.0, 0.0
    for grade, meters in ordered:
        slope = abs(grade)
        axes = meters / AXIS_LENGTH_M
        shoes = axes * (4 * slope + 1) / 200 + 7 * axes / 200
        cum_axes += axes
        cum_shoes += shoes
        rows.append({"slope": slope, "length": meters, "axes": axes, "cum_axes": cum_axes,
                     "shoes": shoes, "cum_shoes": cum_shoes})
    norms = []
    for n in NORM_AXES:
        if n > cum_axes and norms:
            break
        remaining, weighted = float(n), 0.0
        for row in rows:
            take = min(row["axes"], remaining)
            weighted += take * row["slope"]
            remaining -= take
            if remaining <= 0:
                break
        covered = n - max(remaining, 0.0)
        slope = weighted / covered if covered else rows[0]["slope"]
        norms.append({"axes": n, "slope": slope, "shoes": calculate_brake_shoes(n, slope)})
    steepest = max(segments, key=lambda s: abs(s[0]))
    return {
        "side": _end_name(to_label if toward_end else from_label),
        "rows": rows,
        "norms": norms,
        "max_slope": abs(steepest[0]),
        "max_side": _end_name(to_label if steepest[0] >= 0 else from_label),
        "from_drawing": from_drawing,
    }


def _known(*values: str) -> bool:
    return all(v and v != "-" for v in values)


def _stretch_phrase(from_label: str, to_label: str, length: str, signs: bool = False) -> str:
    sign = "знака " if signs else ""
    parts = []
    if _known(from_label, to_label):
        parts.append(f"от {sign}{from_label} до {sign}{to_label}")
    elif _known(from_label):
        parts.append(f"от {sign}{from_label}")
    elif _known(to_label):
        parts.append(f"до {sign}{to_label}")
    if _known(length):
        parts.append(f"протяжённостью {length} м")
    return ", ".join(parts)


def prepare_slope_review(passport_data: dict) -> list[dict]:
    tracks = _build_track_registry(passport_data)
    if not tracks:
        return []
    result = []
    for row in tracks["rows"]:
        reviewed = _review_profile(passport_data, row[0])
        if reviewed:
            profile_index, profile = reviewed
            offset = 0.0
            for index, segment in enumerate(profile["segments"]):
                length = _read_length(segment)
                end = offset + length if offset is not None and length is not None else None
                result.append({
                    "id": f"segment:{profile_index}:{index}", "pathNumber": row[0],
                    "segment": index + 1, "page": profile["page"], "box": segment.get("box"),
                    "startM": offset, "endM": end, "lengthM": length,
                    "slope": _read_grade(segment),
                })
                offset = end
            continue
        plan = _slope_plan(passport_data, row[0], row[2], row[3], row[4])
        result.append({"pathNumber": row[0], "fromLabel": row[2], "toLabel": row[3],
                       "slope": plan["max_slope"] if plan else _extract_slope_for_path(passport_data, row[0])})
    return result


def _build_brake_norms(passport_data: dict) -> dict | None:
    """Приложение 4: complex-таблица с текстовыми блоками и rowspan."""
    tracks = _build_track_registry(passport_data)
    if not tracks:
        return None

    rows = []
    who_fixes = "Составитель поездов станции до отцепки локомотива в присутствии ответственного работника предприятия с докладом машинисту, ДСЦ"
    who_removes = "Составитель поездов станции после прицепки локомотива в присутствии ответственного работника предприятия с докладом машинисту, ДСЦ"

    for track_row in tracks["rows"]:
        path_num = track_row[0]
        from_label = track_row[2]
        to_label = track_row[3]
        length = track_row[4]
        plan = _slope_plan(passport_data, path_num, from_label, to_label, length)

        stretch = _stretch_phrase(from_label, to_label, length)
        track_desc = f"Путь № {path_num}\nЗапрещается оставлять вагоны без локомотива на участках пути № {path_num}"
        track_desc += f":\n- {stretch}." if stretch else "."
        rows.append({"type": "text_block", "text": track_desc, "colspan": 7})

        if plan is None:
            norms = [{"slope": "-", "shoes": "Не рассчитано", "axes": "-"}]
        else:
            norms = [
                {"slope": _fmt(n["slope"]), "shoes": str(n["shoes"]), "axes": str(n["axes"])}
                for n in plan["norms"]
            ]

        rows.append({
            "type": "norm_block",
            "path_cell": {"text": f"Путь № {path_num}" + (f"\n{from_label} – {to_label}" if _known(from_label, to_label) else ""),
                          "rowspan": len(norms)},
            "side_cell": {"text": plan["side"] if plan else "-", "rowspan": len(norms)},
            "who_fixes_cell": {"text": who_fixes, "rowspan": len(norms)},
            "who_removes_cell": {"text": who_removes, "rowspan": len(norms)},
            "norms": norms,
        })

    if not rows:
        return None

    return {
        "headers": BRAKE_HEADERS,
        "header_structure": BRAKE_HEADER_STRUCTURE,
        "rows": rows,
        "complex": True,
        "numbered": True,
    }


def _build_brake_calculation(passport_data: dict) -> dict | None:
    tracks = _build_track_registry(passport_data)
    blocks = []

    if not tracks:
        blocks.append({"type": "heading", "text": "РАСЧЁТ норм закрепления вагонов", "level": 1})
        blocks.append({"type": "text",
                       "text": "Данные для расчёта отсутствуют. Требуется ручное заполнение."})
        return {"blocks": blocks}

    blocks.append({"type": "heading",
                   "text": "РАСЧЁТ норм закрепления вагонов на железнодорожном пути необщего пользования",
                   "level": 1})

    for track_row in tracks["rows"]:
        path_num = track_row[0]
        from_label = track_row[2]
        to_label = track_row[3]
        length = track_row[4]
        plan = _slope_plan(passport_data, path_num, from_label, to_label, length)

        blocks.append({"type": "heading", "text": f"Путь № {path_num}", "level": 2})
        if _known(from_label, to_label):
            blocks.append({"type": "text",
                           "text": f"От знака {from_label} до знака {to_label}\n({from_label} – {to_label})"})
        stretch = _stretch_phrase(from_label, to_label, length, signs=True)
        blocks.append({"type": "text",
                       "text": f"Участок пути № {path_num}{' ' + stretch if stretch else ''}. Установка вагонов "
                               f"в пределах границ участка производится в произвольном месте."})
        if plan is None:
            blocks.append({"type": "text",
                           "text": "Расчёт норм закрепления не выполнен. Для него нужны проверенные "
                                   "значения уклонов и длин по всем отрезкам продольного профиля."})
            continue
        side = plan["side"] if plan["side"] != "-" else "места закрепления"
        blocks.append({"type": "text",
                       "text": f"Результаты расчёта норм закрепления со стороны {side} сведены в таблицу:"})
        rows = plan["rows"]
        blocks.append({"type": "table", "table": {"headers": [], "rows": [
            ["Уклоны, тыс."] + [_fmt(r["slope"]) for r in rows],
            ["Расстояние, м"] + [_fmt(r["length"]) for r in rows],
            ["Оси"] + [_fmt(r["axes"]) for r in rows],
            ["∑ осей"] + [_fmt(r["cum_axes"]) for r in rows],
            ["т/башмаки"] + [_fmt(r["shoes"]) for r in rows],
            ["∑ т/б"] + [_fmt(r["cum_shoes"]) for r in rows],
        ]}})
        blocks.append({"type": "text",
                       "text": "Нормы закрепления групп вагонов рассчитаны по средневзвешенному уклону i "
                               "под группой из N осей:"})
        blocks.append({
            "type": "formula",
            "text": r"K = \frac{N \times (4i + 1)}{200} + \frac{7N}{200}",
        })
        for norm in plan["norms"]:
            n, i = norm["axes"], _fmt(norm["slope"])
            blocks.append({"type": "formula",
                           "text": rf"K = \frac{{{n} \times (4 \times {i} + 1)}}{{200}} + "
                                   rf"\frac{{7 \times {n}}}{{200}} = {norm['shoes']}\,\text{{т/б}};"})
        last = rows[-1]
        blocks.append({"type": "text",
                       "text": f"На участке могут располагаться {_fmt(last['cum_axes'])} оси, для их закрепления "
                               f"требуется {_fmt(last['cum_shoes'])} т/б."})
        if plan["from_drawing"]:
            blocks.append({"type": "text",
                           "text": "Уклоны и длины участков считаны с продольного профиля (Приложение 5) "
                                   "автоматически и подлежат сверке с чертежом."})

    return {"blocks": blocks}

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


def _empty_table(headers: list[str], header_structure: list) -> dict:
    """Таблица без данных — строка прочерков, как в эталонах: нумерация приложений не должна съезжать."""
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
        """Хвост названия, как в эталонах: «ООО «…», примыкающего к железнодорожной станции …»."""
        company = str(meta.get("company_name") or "").strip()
        station = str(meta.get("station_name") or "").strip()
        parts = [f" {company}" if company else ""]
        if station:
            parts.append(f"{',' if company else ''} примыкающ{ending} к железнодорожной станции {station}")
        return "".join(parts)

    # Приложение 1 - Схема: «План путей» из чертежей техпаспорта
    appendices.append({
        "title": f"Схема железнодорожного пути необщего пользования{subject('его')}",
        "type": "image",
        "orientation": "landscape",
        "images": _drawings(passport_data, "plan"),
        "source_url": "images/appendix1_scheme.png",
    })

    # Приложения 2–4 есть всегда: текст инструкции ссылается на них по номерам
    # Приложение 2 - Ведомость путей (с объединёнными заголовками)
    appendices.append({
        "title": f"Ведомость железнодорожного пути необщего пользования{subject('его')}",
        "type": "table",
        "orientation": "landscape",
        "table": _build_track_registry(passport_data) or _empty_table(TRACK_HEADERS, TRACK_HEADER_STRUCTURE),
    })

    # Приложение 3 - Ведомость стрелочных переводов
    appendices.append({
        "title": f"Ведомость стрелочных переводов железнодорожного пути необщего пользования{subject('его')}",
        "type": "table",
        "orientation": "landscape",
        "table": _build_switch_registry(passport_data) or _empty_table(SWITCH_HEADERS, SWITCH_HEADER_STRUCTURE),
    })

    # Приложение 4 - Нормы закрепления (complex-таблица)
    appendices.append({
        "title": f"Порядок и нормы закрепления вагонов на железнодорожном пути необщего пользования{subject('ем')}",
        "type": "table",
        "orientation": "landscape",
        "table": _build_brake_norms(passport_data) or _empty_table(BRAKE_HEADERS, BRAKE_HEADER_STRUCTURE),
    })

    # Приложение 5 - Продольный профиль: листы «Продольный профиль» из техпаспорта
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

    # Приложение 7 - Схема маршрута (в техпаспорте её нет)
    appendices.append({
        "title": f"Схема маршрута технологического прохода по железнодорожному пути необщего пользования{subject('ему')}",
        "type": "image",
        "orientation": "landscape",
        "images": [],
        "source_url": "images/appendix7_techpass.png",
    })

    log.info("Собрано приложений: %s", len(appendices))
    return appendices


def _drawings(passport_data: dict, kind: str) -> list[dict]:
    """Чертежи техпаспорта нужного вида (plan / profile), сохранённые document-service в MinIO."""
    return [
        {"bucket": d["bucket"], "object_key": d["object_key"]}
        for d in passport_data.get("drawings") or []
        if d.get("kind") == kind and d.get("object_key")
    ]


_PATH_NUM_RE = re.compile(r"^\d+[а-яa-z]?$", re.IGNORECASE)


def _find_col(headers: list, *keywords: str) -> int | None:
    """Индекс первой колонки, в заголовке которой есть любое из ключевых слов."""
    for idx, header in enumerate(headers):
        low = str(header).lower()
        if any(k in low for k in keywords):
            return idx
    return None


CONDITIONAL_WAGON_M = 14.0


def _conditional_wagons(useful_length: str) -> str:
    """Вместимость в условных вагонах: полезная длина / 14 м, с округлением вниз."""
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

        # Порядок колонок в техпаспортах разный, поэтому ищем их по заголовкам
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
        rows_out.append([
            data.get("path_number", "-"), data.get("specialization", "-"),
            data.get("from_label", "-"), data.get("to_label", "-"),
            data.get("length_full_m", "-"), data.get("length_useful_m", "-"),
            _conditional_wagons(data.get("length_useful_m", "-")), "-", "-",
            # Уклон есть только на чертеже продольного профиля — без него не выдумываем
            "-", str(data.get("slope", "-")), data.get("rail_type", "-"), "15", "нет",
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
            # «Ведомость стрелочных переводов»: вид и направление перевода
            if "ведомост" in title and kind:
                sw["kind"] = kind
            # «Верхнее строение на стрелочных переводах»: тип рельсов внутри типа перевода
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
    for item in passport_data.get("source_narrative", []):
        text = str(item.get("text", " "))
        patterns = [
            rf"[Пп]уть\s+№?\s*{re.escape(path_num)}\b[^.]{{0,200}}?уклон[^.]{{0,50}}?(\d+[.,]\d+)",
            rf"уклон[^.]{{0,100}}?[Пп]уть\s+№?\s*{re.escape(path_num)}\b[^.]{{0,100}}?(\d+[.,]\d+)",
            rf"уклон[^.]{{0,50}}?(\d+[.,]\d+)\s*тыс",
        ]
        for pat in patterns:
            m = re.search(pat, text, re.IGNORECASE)
            if m:
                try:
                    return float(m.group(1).replace(",", "."))
                except (ValueError, IndexError):
                    continue
    return None


def _build_brake_norms(passport_data: dict) -> dict | None:
    """Приложение 4: complex-таблица с текстовыми блоками и rowspan."""
    tracks = _build_track_registry(passport_data)
    if not tracks:
        return None

    DEFAULT_SLOPE = 1.0
    rows = []
    who_fixes = "Составитель поездов станции до отцепки локомотива в присутствии ответственного работника предприятия с докладом машинисту, ДСЦ"
    who_removes = "Составитель поездов станции после прицепки локомотива в присутствии ответственного работника предприятия с докладом машинисту, ДСЦ"

    for track_row in tracks["rows"]:
        path_num = track_row[0]
        from_label = track_row[2]
        to_label = track_row[3]
        length = track_row[4]
        slope = _extract_slope_for_path(passport_data, path_num) or DEFAULT_SLOPE

        track_desc = (
            f"Путь № {path_num}\n"
            f"Запрещается оставлять вагоны без локомотива на участках пути № {path_num}:\n"
            f"- от {from_label} до {to_label}, протяжённостью {length} м."
        )
        rows.append({"type": "text_block", "text": track_desc, "colspan": 7})

        norms = []
        for axes in (4, 8, 12, 20, 24, 28):
            shoes = calculate_brake_shoes(axes, slope)
            norms.append({"slope": str(slope), "shoes": str(shoes), "axes": str(axes)})

        rows.append({
            "type": "norm_block",
            "path_cell": {"text": f"Путь № {path_num}\n{from_label} – {to_label}", "rowspan": 6},
            "side_cell": {"text": "Стр.132", "rowspan": 6},
            "who_fixes_cell": {"text": who_fixes, "rowspan": 6},
            "who_removes_cell": {"text": who_removes, "rowspan": 6},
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
    DEFAULT_SLOPE = 1.0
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
        slope = _extract_slope_for_path(passport_data, path_num) or DEFAULT_SLOPE

        blocks.append({"type": "heading", "text": f"Путь № {path_num}", "level": 2})
        blocks.append({"type": "text",
                       "text": f"От знака {from_label} до знака {to_label}\n({from_label} – {to_label})"})
        blocks.append({"type": "text",
                       "text": f"Участок пути № {path_num} от знака {from_label} до знака {to_label}, "
                               f"протяжённостью {length} м. Установка вагонов в пределах границ участка "
                               f"производится в произвольном месте."})
        blocks.append({"type": "text",
                       "text": "Результаты расчёта норм закрепления со стороны стрелочного перевода сведены в таблицу:"})

        # Таблица расчёта
        table_headers = ["Уклоны, тыс.", "Расстояние, м", "Оси", "∑ осей", "т/башмаки", "∑ т/б"]
        table_rows = []
        cumulative_axes = 0
        cumulative_shoes = 0.0
        for axes in (4, 8, 12, 20, 24, 28):
            shoes = calculate_brake_shoes(axes, slope)
            cumulative_axes += axes
            cumulative_shoes += shoes
            table_rows.append([str(slope), "-", str(axes), str(cumulative_axes), str(shoes), f"{cumulative_shoes:.2f}"])

        blocks.append({"type": "table", "table": {"headers": table_headers, "rows": table_rows}})

        # Формулы расчёта (Обычный текст)
        blocks.append({"type": "text", "text": "Расчёт норм закрепления со стороны стрелочного перевода:"})
        if table_rows:
            for row in table_rows:
                slope_v, axes_v, shoes_v = row[0], row[2], row[4]
                # Текстовая формула без LaTeX
                formula = f"K = (N × (4i + 1)) / 200 + (7 × N) / 200 = ({axes_v} × (4 × {slope_v} + 1)) / 200 + (7 × {axes_v}) / 200 = {shoes_v} т/б;"
                blocks.append({"type": "formula", "text": formula})

        # Пропорции и расчёты (Обычный текст)
        last_row = table_rows[-1]
        last_axes = float(last_row[2])
        last_shoes = float(last_row[4])

        blocks.append({"type": "text",
                       "text": f"На уклоне {slope} тыс. в сторону стрелочного перевода могут располагаться "
                               f"{last_axes:.2f} оси, для которых требуется {last_shoes:.2f} тормозных башмака."})

        blocks.append({"type": "text",
                       "text": "Определим количество осей, удерживаемых одним тормозным башмаком, из следующей пропорции:"})
        blocks.append({"type": "formula", "text": f"{last_axes:.2f} оси – {last_shoes:.2f} т/б"})
        blocks.append({"type": "formula", "text": "X – 1 т/б"})
        blocks.append({"type": "formula",
                       "text": f"X = {last_axes:.2f} / {last_shoes:.2f} = {last_axes/last_shoes:.2f} оси."})

        blocks.append({"type": "text",
                       "text": "Определим количество осей, удерживаемых двумя тормозными башмаками, из следующей пропорции:"})
        blocks.append({"type": "formula", "text": f"{last_axes:.2f} оси – {last_shoes:.2f} т/б"})
        blocks.append({"type": "formula", "text": "X – 2 т/б"})
        blocks.append({"type": "formula",
                       "text": f"X = ({last_axes:.2f} × 2) / {last_shoes:.2f} = {last_axes*2/last_shoes:.2f} = "
                               f"{round(last_axes*2/last_shoes)} оси."})

    return {"blocks": blocks}
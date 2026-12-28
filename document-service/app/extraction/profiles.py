from __future__ import annotations

import csv
import io
import math
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import pdfplumber

OCR_TIMEOUT_S = 90


@dataclass
class Word:
    text: str
    x: float
    y: float
    w: float
    h: float
    confidence: float = 100.0

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class ProfileRow:
    length: float | None
    grade: float | None
    left: float
    warnings: list[str] = field(default_factory=list)
    box: tuple[float, float, float, float] | None = None


def _parse_number(text: str) -> float:
    value = float(text.strip().replace(",", "."))
    if not math.isfinite(value):
        raise ValueError("Число должно быть конечным")
    return value


def _tesseract(image: np.ndarray, args: list[str]) -> str:
    with tempfile.TemporaryDirectory(prefix="profile-ocr-") as directory:
        path = Path(directory) / "page.png"
        path.write_bytes(cv2.imencode(".png", image)[1].tobytes())
        result = subprocess.run(
            ["tesseract", str(path), "stdout", "--dpi", "300"] + args,
            capture_output=True, timeout=OCR_TIMEOUT_S,
        )
        return result.stdout.decode("utf-8", errors="replace")


def detect_rotation(image: np.ndarray, *, min_confidence: float = 0.0) -> int:
    """Return the clockwise rotation in degrees suggested by Tesseract OSD."""

    try:
        output = _tesseract(image, ["--psm", "0"])
    except Exception:  # noqa: BLE001 - OCR is best-effort orientation hint
        return 0
    match = re.search(r"Rotate: (\d+)", output)
    if not match:
        return 0
    if min_confidence > 0:
        confidence_match = re.search(r"Orientation confidence: ([\d.]+)", output)
        confidence = float(confidence_match.group(1)) if confidence_match else 0.0
        if confidence < min_confidence:
            return 0
    return int(match[1])


def _ocr_words(image: np.ndarray, numeric: bool = False, engine: int | None = None) -> list[Word]:
    engine = (0 if numeric else 1) if engine is None else engine
    args = ["-l", "eng" if engine == 0 else "rus+eng", "--oem", str(engine), "--psm", "7" if numeric else "11"]
    if numeric:
        args += ["-c", "tessedit_char_whitelist=0123456789.,-"]
    data = _tesseract(image, args + ["tsv"])
    return [
        Word(row["text"], float(row["left"]), float(row["top"]), float(row["width"]), float(row["height"]), float(row["conf"]))
        for row in csv.DictReader(io.StringIO(data), delimiter="\t", quoting=csv.QUOTE_NONE) if (row.get("text") or "").strip()
    ]


def _ocr_cell(image: np.ndarray, left: int, right: int, top: int, bottom: int,
              grade: bool = False, separate: bool = False) -> tuple[float | None, bool]:
    cell = image[top:bottom, left:right].copy()
    if min(cell.shape[:2], default=0) < 10:
        return None, True
    height, width = cell.shape[:2]
    if grade:
        binary = cv2.threshold(cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY), 210, 255, cv2.THRESH_BINARY_INV)[1]
        lines = cv2.HoughLinesP(binary, 1, np.pi / 720, max(15, height // 5),
                                minLineLength=height * .65, maxLineGap=6)
        if lines is not None:
            for x1, y1, x2, y2 in lines.reshape(-1, 4):
                if abs(x2 - x1) > width * .15 and abs(y2 - y1) > height * .6:
                    cv2.line(cell, (x1, y1), (x2, y2), (255, 255, 255), 4)
        cell = cell[4:height - 4 if separate else max(7, round(height * .48)), 4:-3]
    else:
        cell = cell[4:-4, 4:-3]
    if not cell.size:
        return None, True
    cell = cv2.resize(cell, None, fx=3, fy=2)
    cell = cv2.copyMakeBorder(cell, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=(255, 255, 255))
    tokens = _ocr_words(cell, numeric=True)
    text = "".join(w.text for w in sorted(tokens, key=lambda w: w.x))
    valid = bool(re.fullmatch(r"\d+(?:[.,]\d+)?", text))
    if not valid or any(w.confidence < 60 for w in tokens):
        alternative = _ocr_words(cell, numeric=True, engine=1)
        alternative_text = "".join(w.text for w in sorted(alternative, key=lambda w: w.x))
        if re.fullmatch(r"\d+(?:[.,]\d+)?", alternative_text) and (
            not valid or min(w.confidence for w in alternative) > min(w.confidence for w in tokens)
        ):
            tokens, text = alternative, alternative_text
    if not re.fullmatch(r"\d+(?:[.,]\d+)?", text):
        return None, True
    mask = cv2.threshold(cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY), 180, 255, cv2.THRESH_BINARY_INV)[1]
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    components = [s for s in stats[1:] if s[cv2.CC_STAT_AREA] >= 5]
    if components:
        tallest = max(s[cv2.CC_STAT_HEIGHT] for s in components)
        digits = [s for s in components if s[cv2.CC_STAT_HEIGHT] > tallest * .55]
        baseline = max((s[cv2.CC_STAT_TOP] + s[cv2.CC_STAT_HEIGHT] for s in digits), default=0)
        commas = [s for s in components if s[cv2.CC_STAT_HEIGHT] < tallest * .4
                  and s[cv2.CC_STAT_TOP] > baseline - tallest * .4]
        raw = re.sub(r"[.,]", "", text)
        if len(commas) == 1 and len(digits) == len(raw):
            before = sum(s[cv2.CC_STAT_LEFT] < commas[0][cv2.CC_STAT_LEFT] for s in digits)
            if 0 < before < len(raw):
                text = raw[:before] + "." + raw[before:]
    return _parse_number(text), min(w.confidence for w in tokens) < 60


def _pdf_words(page, scale: float) -> list[Word]:
    words = [
        Word(w["text"], w["x0"] * scale, w["top"] * scale, (w["x1"] - w["x0"]) * scale, (w["bottom"] - w["top"]) * scale)
        for w in page.extract_words(x_tolerance=1.5, y_tolerance=1.5, keep_blank_chars=False)
        if (w["x1"] - w["x0"]) > 0 and (w["bottom"] - w["top"]) > 0
    ]
    if words and sum(len(w.text) == 1 for w in words) > len(words) * .6:
        merged = []
        for word in words:
            previous = merged[-1] if merged else None
            if previous is not None and -2 <= word.x - previous.x - previous.w < max(word.h, previous.h) * .65 and abs(word.cy - previous.cy) < max(word.h, previous.h) * .7:
                x, y = min(previous.x, word.x), min(previous.y, word.y)
                merged[-1] = Word(previous.text + word.text, x, y, max(previous.x + previous.w, word.x + word.w) - x, max(previous.y + previous.h, word.y + word.h) - y)
            else:
                merged.append(word)
        words = merged
    return words


def _label_text(word: Word) -> str:
    return word.text.lower().translate(str.maketrans("pacomhyx", "расотнух"))


def _labels(words: list[Word]) -> list[Word]:
    labels = []
    for word in words:
        name = _label_text(word)
        if not name.startswith(("факт", "фокт", "существующ")):
            continue
        if "уклон" in name or any(
            "клон" in _label_text(other) and -word.h <= other.x - (word.x + word.w) < 4 * word.h
            and abs(other.cy - word.cy) < max(word.h, other.h)
            for other in words
        ):
            labels.append(word)
    return labels


def _groups(indices: np.ndarray, gap: int = 3) -> list[int]:
    if not len(indices):
        return []
    return [int(round(float(group.mean()))) for group in np.split(indices, np.where(np.diff(indices) > gap)[0] + 1)]


def _number(word: Word) -> float | None:
    if not re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", word.text):
        return None
    return _parse_number(word.text)


def _sign(binary: np.ndarray, left: int, top: int, right: int, bottom: int) -> int | None:
    crop = binary[top + 2:bottom - 2, left + 2:right - 2]
    if min(crop.shape, default=0) < 3:
        return None
    height, width = crop.shape
    lines = cv2.HoughLinesP(crop, 1, np.pi / 720, max(8, min(width, height) // 4),
                            minLineLength=max(8, min(width, height) // 2), maxLineGap=6)
    if lines is None:
        return None
    votes = {1: 0.0, -1: 0.0}
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        dx, dy = int(x2 - x1), int(y2 - y1)
        if abs(dx) < max(3, width * .45) or abs(dy) < height * .4:
            continue
        votes[1 if dx * dy > 0 else -1] += math.hypot(dx, dy)
    best = max(votes, key=votes.get)
    return best if votes[best] > 2 * votes[-best] else None


def _choose_number(words: list[Word], left: int, right: int, top: int, bottom: int) -> tuple[float | None, bool]:
    candidates = [w for w in words if left - 2 <= w.cx <= right + 2 and top <= w.cy <= bottom and _number(w) is not None]
    if len(candidates) != 1:
        return None, True
    return _number(candidates[0]), candidates[0].confidence < 60


def _extract_profiles(image: np.ndarray, words: list[Word], used_ocr: bool) -> list[list[ProfileRow]]:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray, 210, 255, cv2.THRESH_BINARY_INV)[1]
    height, width = gray.shape
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((1, max(30, width // 80)), np.uint8))
    profiles = []
    for label in _labels(words):
        x = max(0, min(width - 1, int(label.cx)))
        ys = _groups(np.flatnonzero(horizontal[:, max(0, x - 5):x + 6].max(axis=1)))
        above, below = [y for y in ys if y < label.cy], [y for y in ys if y > label.cy]
        if not above or not below:
            continue
        top, bottom = above[-1], below[0]
        row_height = bottom - top
        if row_height < 10 or row_height > height / 5:
            continue
        row_binary = binary[top:bottom]
        strip = row_binary[2:-2]
        vertical = cv2.morphologyEx(strip, cv2.MORPH_OPEN, np.ones((max(5, row_height // 2), 1), np.uint8))
        xs = _groups(np.flatnonzero((vertical > 0).sum(axis=0) > .65 * max(1, row_height - 4)), gap=1)
        xs = [v for v in xs if v > label.x + label.w]
        margin = int(row_height * .35)
        row_words = [w for w in words if top - margin <= w.cy <= bottom + margin and w.x > label.x + label.w and w.h < row_height * .6]
        numeric = [w for w in row_words if _number(w) is not None]
        if len(xs) < 2:
            continue
        if used_ocr or not numeric:
            border = horizontal[max(0, top - 3):top + 4].max(axis=0)
            runs = np.split(np.flatnonzero(border), np.where(np.diff(np.flatnonzero(border)) > 8)[0] + 1)
            run = next((run for run in runs if len(run) and run[0] <= label.cx <= run[-1]), None)
            if run is not None and run[-1] < xs[0] + 4:
                run = next((run for run in runs if len(run) > label.w and run[0] > label.cx), None)
            if run is not None:
                xs = [v for v in xs if v <= run[-1] + 4]
                if run[0] > label.cx:
                    xs = [v for v in xs if v >= run[0] - 4]
            if len(xs) < 2:
                continue
            if len(xs) > 2 and xs[1] - xs[0] > 2 * float(np.median(np.diff(xs[1:]))):
                xs = xs[1:]
            first, last = xs[0], xs[-1]
        else:
            first = max((v for v in xs if v <= min(w.cx for w in numeric)), default=xs[0])
            last = min((v for v in xs if v >= max(w.cx for w in numeric)), default=xs[-1])
        xs = [v for v in xs if first <= v <= last]
        if len(xs) < 2:
            continue
        length_top, length_bottom = (top + bottom) // 2, bottom + margin
        distance_labels = [w for w in words if _label_text(w).startswith(("рассто", "россто")) and w.cy > bottom and w.cy - bottom < 6 * row_height and w.x < first]
        separate_lengths = bool(distance_labels) if used_ocr else not any(w.cy > top + .6 * row_height for w in numeric)
        if separate_lengths and distance_labels:
            distance = min(distance_labels, key=lambda w: w.cy)
            length_top = max((y for y in ys if y < distance.cy), default=bottom)
            length_bottom = min((y for y in ys if y > distance.cy), default=int(distance.y + distance.h + 5))
        rows = []
        for left, right in zip(xs, xs[1:]):
            grade_bottom = bottom if separate_lengths else (top + bottom) // 2
            grade, uncertain_grade = _choose_number(words, left, right, top, grade_bottom)
            length, uncertain_length = _choose_number(words, left, right, length_top, length_bottom if separate_lengths else bottom)
            if right - left < row_height * .75:
                if grade is None:
                    grade, uncertain_grade = _choose_number(row_words, left, right, top - margin, top)
                if length is None and not separate_lengths:
                    length, uncertain_length = _choose_number(words, left, right, bottom, bottom + margin)
            if used_ocr:
                grade, uncertain_grade = _ocr_cell(image, left, right, top, bottom, grade=True, separate=separate_lengths)
                length, uncertain_length = _ocr_cell(image, left, right, length_top, length_bottom if separate_lengths else bottom)
            warnings = ["OCR: сверьте числа и десятичные запятые с чертежом"] if used_ocr else []
            sign = _sign(row_binary, left, 0, right, row_binary.shape[0])
            if grade is not None:
                if grade != 0 and sign is None:
                    grade = None
                    warnings.append("Не определено направление уклона")
                else:
                    grade = abs(grade) * (sign or 1)
            if grade is None or uncertain_grade:
                warnings.append("Проверьте фактический уклон")
            if length is None or uncertain_length:
                warnings.append("Проверьте длину")
            rows.append(ProfileRow(length, grade, float(left), warnings, (left, top, right, bottom)))
        outside_grades = [w for w in row_words if top - margin <= w.cy < top and _number(w) is not None]
        outside_lengths = [w for w in row_words if bottom < w.cy <= bottom + margin and _number(w) is not None]
        for grade_word in outside_grades:
            candidates = [w for w in outside_lengths if abs(w.cx - grade_word.cx) < max(w.w, grade_word.w)]
            if len(candidates) != 1:
                continue
            if any(right - left < row_height * .75 and left - 2 <= grade_word.cx <= right + 2 for left, right in zip(xs, xs[1:])):
                continue
            boundary = min(xs, key=lambda x: abs(x - grade_word.cx))
            if abs(boundary - grade_word.cx) > grade_word.w:
                continue
            grade = _number(grade_word)
            warnings = [] if grade == 0 else [f"Считан уклон {grade:g} промилле; знак не определён"]
            box = (grade_word.x, grade_word.y, grade_word.x + grade_word.w, grade_word.y + grade_word.h)
            rows.append(ProfileRow(_number(candidates[0]), 0.0 if grade == 0 else None, float(boundary), warnings, box))
        rows.sort(key=lambda row: row.left)
        if rows:
            profiles.append(rows)
    return profiles


def _deskew(image: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    height, width = image.shape[:2]
    small = cv2.resize(image, None, fx=min(1, 2000 / width), fy=min(1, 2000 / width))
    edges = cv2.Canny(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 80, 180)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 1800, 80, minLineLength=small.shape[1] // 6, maxLineGap=10)
    if lines is None:
        return image, np.eye(2, 3)
    angles = [math.degrees(math.atan2(int(y2 - y1), int(x2 - x1))) for x1, y1, x2, y2 in lines.reshape(-1, 4)]
    angles = [angle for angle in angles if abs(angle) < 4]
    angle = float(np.median(angles)) if angles else 0
    if abs(angle) < .08:
        return image, np.eye(2, 3)
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), angle, 1)
    return cv2.warpAffine(image, matrix, (width, height), borderValue=(255, 255, 255)), cv2.invertAffineTransform(matrix)


def _drawing_box(box, width, height, rotation, inverse):
    if box is None:
        return None
    left, top, right, bottom = box
    points = []
    for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
        u, v = (inverse @ [x, y, 1]) / [width, height]
        # Undo OCR rotation to match the PNG rendered from the original page.
        points.append({0: (u, v), 90: (v, 1 - u), 180: (1 - u, 1 - v), 270: (1 - v, u)}[rotation])
    xs, ys = zip(*points)
    return [float(np.clip(value, 0, 1)) for value in (min(xs), min(ys), max(xs), max(ys))]


def _page_text(words: list[Word]) -> str:
    return " ".join(w.text for w in sorted(words, key=lambda w: (round(w.cy / 20), w.x)))


def known_track_numbers(parsed: dict) -> list[str]:
    numbers: list[str] = []
    path_lengths = (parsed.get("section_1_general_characteristics") or {}).get("1.6", {}).get("path_lengths", {})
    for path in (path_lengths.get("data") or {}).get("paths") or []:
        value = str(path.get("path_number") or "").strip()
        if value and value.lower() != "итого" and value not in numbers:
            numbers.append(value)
    for table in parsed.get("source_tables") or []:
        headers = [str(h).lower() for h in table.get("headers") or []]
        if not headers or "пут" not in headers[0]:
            continue
        for row in table.get("rows") or []:
            value = str(row[0]).strip() if isinstance(row, list) and row else ""
            if value and value.lower() not in ("итого", "-") and len(value) <= 20 \
                    and re.search(r"\d", value) and value not in numbers:
                numbers.append(value)
    return numbers


def _paths_in_text(text: str, known: list[str]) -> list[str]:
    text = re.sub(r"[NН№]\s*(?=\d)", "№ ", text)
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", "-", text)
    title = re.search(r"профил\w*", text, re.IGNORECASE)
    if title:
        near_title = _paths_in(text[title.end():title.end() + 100], known)
        if near_title:
            return near_title
    return _paths_in(text, known)


def _paths_in(text: str, known: list[str]) -> list[str]:
    found = []
    for number in known:
        match = re.search(rf"(?<![\w,.+]){re.escape(number)}(?!\w)", text, re.IGNORECASE)
        if match:
            found.append((match.start(), number))
    return [number for _, number in sorted(found)]


def profile_items_for_page(page: dict, known: list[str]) -> list[dict]:
    """Attach track numbers to the profile rows found on one rendered page."""

    paths = _paths_in_text(page["text"], known)
    profiles = page["profiles"]
    if not paths and len(known) == 1:
        paths = list(known)
    if len(profiles) == 1:
        assigned = [paths]
    elif len(profiles) == len(paths):
        assigned = [[p] for p in paths]
    else:
        assigned = [[] for _ in profiles]
    return [
        {
            "page": page["page"],
            "used_ocr": page["used_ocr"],
            "paths": track_paths,
            "segments": segments,
        }
        for segments, track_paths in zip(profiles, assigned)
    ]


def read_track_profiles(pdf_path: str, pages: list[int], known: list[str]) -> list[dict]:
    result = []
    for page_number in pages:
        page = read_profile_page(pdf_path, page_number)
        result.extend(profile_items_for_page(page, known))
    return result


def read_profile_page(pdf_path: str, page_number: int, *, include_image: bool = False) -> dict:
    with pdfplumber.open(pdf_path) as pdf:
        page = pdf.pages[page_number - 1]
        scale = min(4.0, 9000 / max(float(page.width), float(page.height)))
        rendered = page.to_image(resolution=72 * scale).original.convert("RGB")
        image = cv2.cvtColor(np.array(rendered), cv2.COLOR_RGB2BGR)
        words = _pdf_words(page, scale)
    used_ocr = not _labels(words)
    rotation, inverse = 0, np.eye(2, 3)
    if used_ocr:
        rotation = detect_rotation(image)
        if rotation:
            image = np.rot90(image, -(rotation // 90)).copy()
        image, inverse = _deskew(image)
        words = _ocr_words(image)
    profiles = _extract_profiles(image, words, used_ocr)
    height, width = image.shape[:2]
    result = {
        "page": page_number,
        "used_ocr": used_ocr,
        "text": _page_text(words),
        "profiles": [
            [{"grade": r.grade, "length": r.length, "warnings": r.warnings,
              "box": _drawing_box(r.box, width, height, rotation, inverse)} for r in rows]
            for rows in profiles
        ],
    }
    if include_image:
        result["image"] = image
    return result

from __future__ import annotations
import argparse
import io
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_ROW_HEIGHT_RULE, WD_TABLE_ALIGNMENT
from docx.enum.section import WD_ORIENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from latex_omml import (
    LatexToOmmlError,
    latex_to_omml,
    split_display_math,
    split_inline_math,
)

_MD_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_MD_ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+)\*(?!\*)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.+)$")
_MD_HR_RE = re.compile(r"^\s{0,3}([-*_])\1{2,}\s*$")
_SUBSECTION_RE = re.compile(r"^(\d{1,2}\.\d{1,2})\.?\s+([А-ЯЁA-Z«].*?)\s*$")
_FORMULA_RE = re.compile(r"^[A-ZА-ЯЁ]\s*=\s*[^=]*[\d×/+()]")
_APPENDIX_REF_RE = re.compile(
    r"\(?[Пп]риложени[еиямюх]{1,2}\s*№?\s*[1-7](?:\s*(?:,|и|–|-)\s*№?\s*[1-7])*(?!\d|\s*к\s)(?:\s+соответственно)?\)?"
)


class DocumentValidationError(ValueError):
    pass


@dataclass
class Table:
    headers: list[str] = field(default_factory=list)
    rows: list[list[str]] = field(default_factory=list)
    title: Optional[str] = None
    header_structure: Optional[list[tuple[int, int, str]]] = None
    complex_rows: Optional[list[dict]] = None
    is_complex: bool = False
    numbered: bool = False
    border_sz: int = 4

    @classmethod
    def from_dict(cls, data: dict[str, Any], context: str) -> "Table":
        rows_raw = data.get("rows")
        if not isinstance(rows_raw, list) or not rows_raw:
            raise DocumentValidationError(f"{context}: поле 'rows' должно быть непустым списком")

        headers_raw = data.get("headers", [])
        if headers_raw and not isinstance(headers_raw, list):
            raise DocumentValidationError(f"{context}: поле 'headers' должно быть списком")

        is_complex = data.get("complex", False)
        complex_rows = None

        if is_complex:
            complex_rows = rows_raw
            flat_rows = [[""] * 7]
        else:
            n_cols = len(rows_raw[0]) if rows_raw else (len(headers_raw) if isinstance(headers_raw, list) else 0)
            flat_rows = []
            for r_idx, row in enumerate(rows_raw):
                if not isinstance(row, list):
                    raise DocumentValidationError(f"{context}: строка #{r_idx} таблицы должна быть списком")
                cells = [str(c) for c in row]
                if len(cells) < n_cols:
                    cells += [""] * (n_cols - len(cells))
                elif len(cells) > n_cols:
                    raise DocumentValidationError(
                        f"{context}: строка #{r_idx} содержит {len(cells)} колонок, ожидалось {n_cols}"
                    )
                flat_rows.append(cells)

        flat_headers = [str(h) for h in headers_raw] if isinstance(headers_raw, list) else []

        return cls(
            headers=flat_headers,
            rows=flat_rows,
            title=data.get("title"),
            header_structure=data.get("header_structure"),
            complex_rows=complex_rows,
            is_complex=is_complex,
            numbered=bool(data.get("numbered", False)),
            border_sz=int(data.get("border_sz", 4)),
        )


@dataclass
class Section:
    id: str
    order: int
    title: str
    text: str
    tables: list[Table] = field(default_factory=list)


@dataclass
class Appendix:
    title: str
    type: str
    text: Optional[str] = None
    source_url: Optional[str] = None
    table: Optional[Table] = None
    blocks: Optional[list[dict]] = None
    orientation: str = "portrait"
    image_paths: list[str] = field(default_factory=list)


@dataclass
class InstructionDocument:
    document_id: str
    station_name: str
    region: str
    organization: Optional[str]
    generated_at: str
    sections: list[Section]
    appendices: list[Appendix] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "InstructionDocument":
        required_top_level = ("document_id", "station_name", "region", "sections")
        missing = [key for key in required_top_level if key not in data]
        if missing:
            raise DocumentValidationError(f"В JSON отсутствуют обязательные поля: {', '.join(missing)}")

        raw_sections = data["sections"]
        if not isinstance(raw_sections, list) or not raw_sections:
            raise DocumentValidationError("Поле 'sections' должно быть непустым списком")

        sections: list[Section] = []
        for i, raw in enumerate(raw_sections):
            for key in ("title", "text"):
                if key not in raw:
                    raise DocumentValidationError(f"Секция #{i}: отсутствует обязательное поле '{key}'")
            raw_tables = raw.get("tables", [])
            if not isinstance(raw_tables, list):
                raise DocumentValidationError(f"Секция #{i}: поле 'tables' должно быть списком")
            tables = [
                Table.from_dict(t, context=f"Секция #{i}, таблица #{t_idx}")
                for t_idx, t in enumerate(raw_tables)
            ]
            sections.append(
                Section(
                    id=str(raw.get("id", i)),
                    order=int(raw.get("order", i)),
                    title=str(raw["title"]).strip(),
                    text=str(raw["text"]).strip(),
                    tables=tables,
                )
            )
        sections.sort(key=lambda s: s.order)

        appendices: list[Appendix] = []
        for i, a in enumerate(data.get("appendices", [])):
            if "title" not in a:
                raise DocumentValidationError(f"Приложение #{i}: отсутствует поле 'title'")
            a_type = str(a.get("type", "text"))
            table_obj = None
            blocks = None

            if a_type == "table":
                if "table" not in a:
                    raise DocumentValidationError(
                        f"Приложение #{i} ('{a['title']}'): для type='table' требуется поле 'table'"
                    )
                table_obj = Table.from_dict(a["table"], context=f"Приложение #{i}")
            elif a_type == "complex":
                blocks = a.get("blocks", [])

            orientation = a.get("orientation") or ("landscape" if i + 1 in [1, 2, 3, 4, 5, 7] else "portrait")

            appendices.append(
                Appendix(
                    title=str(a["title"]),
                    type=a_type,
                    text=a.get("text"),
                    source_url=a.get("source_url"),
                    table=table_obj,
                    blocks=blocks,
                    orientation=orientation,
                    image_paths=[str(p) for p in a.get("image_paths") or []],
                )
            )

        return cls(
            document_id=str(data["document_id"]),
            station_name=str(data["station_name"]),
            region=str(data["region"]),
            organization=data.get("organization"),
            generated_at=data.get("generated_at", datetime.now(timezone.utc).isoformat()),
            sections=sections,
            appendices=appendices,
        )


REGION_TEMPLATES: dict[str, dict[str, Any]] = {
    "default": {
        "font_name": "Times New Roman",
        "base_font_size": 12,
        "heading_font_size": 14,
        "title_font_size": 20,
        "accent_color": "000000",
        "title_prefix": "Инструкция по эксплуатации станции ",
        "footer_text": "Документ сформирован автоматически ",
    },
    "chita": {
        "font_name": "Times New Roman",
        "base_font_size": 14,
        "heading_font_size": 14,
        "title_font_size": 14,
        "accent_color": "000000",
        "title_prefix": [
            "ИНСТРУКЦИЯ ",
            "о порядке обслуживания и организации движения ",
            "на железнодорожном пути необщего пользования ",
        ],
        "footer_text": " ",
        "margins_cm": (2.0, 2.0, 2.5, 1.5),
        "line_spacing_pt": 18,
        "first_line_indent_cm": 1.25,
        "heading_prefix": "РАЗДЕЛ ",
        "header_enabled": False,
        "table_header_shading": None,
    },
}

_TEMPLATE_DEFAULTS: dict[str, Any] = {
    "margins_cm": (56 / 28.3465, 56 / 28.3465, 85 / 28.3465, 56 / 28.3465),
    "line_spacing_pt": None,
    "first_line_indent_cm": 0.0,
    "heading_prefix": None,
    "header_enabled": True,
    "table_header_shading": "accent",
}


def get_template(region: str) -> dict[str, Any]:
    base = dict(_TEMPLATE_DEFAULTS)
    base.update(REGION_TEMPLATES.get(region, REGION_TEMPLATES["default"]))
    return base


class InstructionDocxBuilder:
    def __init__(self, doc_data: InstructionDocument):
        self.data = doc_data
        self.template = get_template(doc_data.region)
        self.document = Document()

    def build(self) -> Document:
        self._setup_base_style()
        self._add_header_footer()
        self._add_title_page()
        self._add_sections()
        if self._is_gost:
            self._add_signature_block()
            self._add_approval_sheet()
        if self.data.appendices:
            self._add_appendices()
        return self.document

    @property
    def _is_gost(self) -> bool:
        return isinstance(self.template["title_prefix"], list)

    def _setup_base_style(self) -> None:
        style = self.document.styles["Normal"]
        style.font.name = self.template["font_name"]
        style.font.size = Pt(self.template["base_font_size"])
        style.paragraph_format.space_after = Pt(0)
        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rfonts.set(qn(attr), self.template["font_name"])
        top_cm, bottom_cm, left_cm, right_cm = self.template["margins_cm"]
        section = self.document.sections[0]
        section.top_margin = Cm(top_cm)
        section.bottom_margin = Cm(bottom_cm)
        section.left_margin = Cm(left_cm)
        section.right_margin = Cm(right_cm)

    def _add_header_footer(self) -> None:
        section = self.document.sections[0]
        if self.template["header_enabled"]:
            header_p = section.header.paragraphs[0]
            header_p.text = f"Станция {self.data.station_name}"
            header_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            for run in header_p.runs:
                run.font.size = Pt(9)
                run.font.color.rgb = RGBColor.from_string("808080")
        footer_p = section.footer.paragraphs[0]
        if self._is_gost:
            section.different_first_page_header_footer = True
            footer_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            self._add_page_number_field(footer_p)
            return
        footer_text = self.template["footer_text"]
        footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        footer_p.text = f"{footer_text}  ·  стр. "
        for run in footer_p.runs:
            run.font.size = Pt(8)
            run.font.color.rgb = RGBColor.from_string("808080")
        self._add_page_number_field(footer_p)

    @staticmethod
    def _add_page_number_field(paragraph) -> None:
        run = paragraph.add_run()
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = "PAGE"
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")
        run._r.append(fld_begin)
        run._r.append(instr)
        run._r.append(fld_end)

    def _add_title_page(self) -> None:
        if isinstance(self.template["title_prefix"], list):
            self._add_title_page_gost()
        else:
            self._add_title_page_default()

    def _add_title_page_default(self) -> None:
        accent = RGBColor.from_string(self.template["accent_color"])
        p = self.document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(self.template["title_prefix"])
        run.bold = True
        run.font.size = Pt(self.template["title_font_size"])
        run.font.color.rgb = accent
        p2 = self.document.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run2 = p2.add_run(self.data.station_name)
        run2.bold = True
        run2.font.size = Pt(self.template["title_font_size"] + 4)
        run2.font.color.rgb = accent
        if self.data.organization:
            p3 = self.document.add_paragraph()
            p3.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run3 = p3.add_run(self.data.organization)
            run3.italic = True
            run3.font.size = Pt(12)
        meta = self.document.add_paragraph()
        meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
        gen_date = self._format_date(self.data.generated_at)
        meta_run = meta.add_run(f"Документ №{self.data.document_id}  ·  {gen_date}")
        meta_run.font.size = Pt(9)
        meta_run.font.color.rgb = RGBColor.from_string("808080")
        self.document.add_page_break()

    def _add_title_page_gost(self) -> None:
        title_lines = list(self.template["title_prefix"])
        subject_line = (
            f"{self.data.organization}, примыкающем к железнодорожной станции {self.data.station_name}"
            if self.data.organization
            else f"примыкающем к железнодорожной станции {self.data.station_name}"
        )
        section = self.document.sections[0]
        usable_height = section.page_height - section.top_margin - section.bottom_margin - Cm(2.2)
        approval_height = Cm(5)
        year_height = Cm(1.6)
        title_height = usable_height - approval_height - year_height
        if int(title_height) < int(Cm(12)):
            title_height = Cm(12)
        table = self.document.add_table(rows=3, cols=1)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = True
        approval_row, top_row, bottom_row = table.rows
        for row, height in ((approval_row, approval_height), (top_row, title_height), (bottom_row, year_height)):
            row.height = height
            row.height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
        top_cell, bottom_cell = top_row.cells[0], bottom_row.cells[0]
        top_cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        bottom_cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.BOTTOM
        self._clear_table_borders(table)
        self._fill_approval_block(approval_row.cells[0])
        top_cell.text = ""
        first_p = top_cell.paragraphs[0]
        first_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run0 = first_p.add_run(title_lines[0] if title_lines else "ИНСТРУКЦИЯ")
        run0.bold = True
        run0.font.size = Pt(self.template["title_font_size"])
        for line in title_lines[1:]:
            p = top_cell.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(2)
            run = p.add_run(line)
            run.bold = True
            run.font.size = Pt(self.template["title_font_size"])
        subj_p = top_cell.add_paragraph()
        subj_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        subj_p.paragraph_format.space_before = Pt(12)
        subj_run = subj_p.add_run(subject_line)
        subj_run.bold = True
        subj_run.font.size = Pt(self.template["title_font_size"])
        bottom_cell.text = ""
        year_p = bottom_cell.paragraphs[0]
        year_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        year_run = year_p.add_run(f"{self._year} г.")
        year_run.bold = True
        year_run.font.size = Pt(self.template["base_font_size"])
        self._page_break_after_table(table)

    @property
    def _year(self) -> str:
        gen_date = self._format_date(self.data.generated_at)
        return gen_date.split(".")[-1] if "." in gen_date else gen_date

    @property
    def _head_title(self) -> str:
        return f"Руководитель {self.data.organization}" if self.data.organization else "Руководитель предприятия"

    def _fill_approval_block(self, cell) -> None:
        lines = [
            ("УТВЕРЖДАЮ", True),
            (self._head_title, False),
            ("__________ / __________ /", False),
            (f"«____» _______________ {self._year} г.", False),
        ]
        cell.text = ""
        for idx, (text, bold) in enumerate(lines):
            p = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
            p.paragraph_format.left_indent = Cm(9)
            p.paragraph_format.space_after = Pt(6 if idx == 0 else 2)
            run = p.add_run(text)
            run.bold = bold

    @staticmethod
    def _set_table_borders(table, size: int) -> None:
        tbl_pr = table._tbl.tblPr
        borders = tbl_pr.find(qn("w:tblBorders"))
        if borders is not None:
            tbl_pr.remove(borders)
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            elem = OxmlElement(f"w:{edge}")
            elem.set(qn("w:val"), "single")
            elem.set(qn("w:sz"), str(size))
            elem.set(qn("w:space"), "0")
            elem.set(qn("w:color"), "auto")
            borders.append(elem)
        InstructionDocxBuilder._insert_tbl_borders(tbl_pr, borders)

    @staticmethod
    def _insert_tbl_borders(tbl_pr, borders) -> None:
        following = ("w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook", "w:tblCaption", "w:tblDescription")
        anchor = next((el for el in tbl_pr if el.tag in {qn(t) for t in following}), None)
        if anchor is None:
            tbl_pr.append(borders)
        else:
            anchor.addprevious(borders)

    @staticmethod
    def _clear_table_borders(table) -> None:
        tbl = table._tbl
        tbl_pr = tbl.tblPr if tbl.tblPr is not None else OxmlElement("w:tblPr")
        if tbl.tblPr is None:
            tbl.insert(0, tbl_pr)
        borders = tbl_pr.find(qn("w:tblBorders"))
        if borders is not None:
            tbl_pr.remove(borders)
        borders = OxmlElement("w:tblBorders")
        for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
            elem = OxmlElement(f"w:{edge}")
            elem.set(qn("w:val"), "nil")
            elem.set(qn("w:sz"), "0")
            elem.set(qn("w:space"), "0")
            elem.set(qn("w:color"), "auto")
            borders.append(elem)
        InstructionDocxBuilder._insert_tbl_borders(tbl_pr, borders)

    def _page_break_after_table(self, table) -> None:
        from docx.text.paragraph import Paragraph
        tbl = table._tbl
        next_el = tbl.getnext()
        if next_el is not None and next_el.tag == qn("w:p"):
            paragraph = Paragraph(next_el, table._parent)
            p_element = paragraph._p
            for child in list(p_element):
                if child.tag != qn("w:pPr"):
                    p_element.remove(child)
            run = paragraph.add_run()
            br = OxmlElement("w:br")
            br.set(qn("w:type"), "page")
            run._r.append(br)
            paragraph.paragraph_format.space_before = Pt(0)
            paragraph.paragraph_format.space_after = Pt(0)
            return
        self.document.add_page_break()

    @staticmethod
    def _format_date(iso_string: str) -> str:
        try:
            dt = datetime.fromisoformat(iso_string.replace("Z", "+00:00"))
            return dt.strftime("%d.%m.%Y")
        except ValueError:
            return iso_string

    def _add_sections(self) -> None:
        accent = RGBColor.from_string(self.template["accent_color"])
        heading_prefix = self.template["heading_prefix"]
        for i, section in enumerate(self.data.sections, start=1):
            heading = self.document.add_paragraph()
            if heading_prefix:
                heading_text = f"{heading_prefix} {i}.   {section.title.upper()}"
                heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
            else:
                heading_text = f"{i}. {section.title}"
            heading_run = heading.add_run(heading_text)
            heading_run.bold = True
            heading_run.font.size = Pt(self.template["heading_font_size"])
            if not heading_prefix:
                heading_run.font.color.rgb = accent
            heading.paragraph_format.space_before = Pt(18)
            heading.paragraph_format.space_after = Pt(12 if self._is_gost else 6)
            heading.paragraph_format.keep_with_next = True
            self._apply_line_spacing(heading.paragraph_format)
            self._add_section_body(section.text)
            for table in section.tables:
                self._add_table(table)

    def _add_plain_line(self, text: str = "", bold: bool = False, align=WD_ALIGN_PARAGRAPH.LEFT, space_before: int = 0):
        p = self.document.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(space_before)
        p.paragraph_format.keep_with_next = True
        if text:
            run = p.add_run(text)
            run.bold = bold
        return p

    def _add_signature_block(self) -> None:
        self._add_plain_line(self._head_title, space_before=36)
        self._add_plain_line(f"«____» _______________ {self._year} г.          _______________ / _______________ /")

    def _add_approval_sheet(self) -> None:
        station = self.data.station_name
        subject = (f"{self.data.organization}, примыкающем к железнодорожной станции {station}"
                   if self.data.organization else f"примыкающем к железнодорожной станции {station}")
        self.document.add_page_break()
        self._add_plain_line("Лист согласования", bold=True, align=WD_ALIGN_PARAGRAPH.CENTER)
        self._add_plain_line(
            "Инструкции о порядке обслуживания и организации движения на железнодорожном пути "
            f"необщего пользования {subject}",
            bold=True, align=WD_ALIGN_PARAGRAPH.CENTER,
        )
        self._add_plain_line("СОГЛАСОВАНО:", space_before=18)

        positions = [
            f"Инструктор по безопасности движения на железнодорожной станции {station}",
            f"Начальник железнодорожной станции {station}",
            "Начальник дистанции пути",
            "Начальник эксплуатационного локомотивного депо",
            "Начальник отдела организации работы станций и коммерческих операций "
            "центра организации работы железнодорожных станций",
            "Заместитель начальника агентства фирменного транспортного обслуживания",
            "Ревизор по безопасности движения поездов",
        ]
        table = self.document.add_table(rows=len(positions), cols=2)
        table.autofit = False
        self._clear_table_borders(table)
        widths = (Cm(10.5), Cm(6.5))
        for column, width in zip(table.columns, widths):
            column.width = width
        for row, position in zip(table.rows, positions):
            left, right = row.cells
            left.width, right.width = widths
            left.text = ""
            left.paragraphs[0].add_run(position)
            left.add_paragraph(f"«____» _______________ {self._year} г.")
            right.text = ""
            right.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.BOTTOM
            right.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
            right.paragraphs[0].add_run("__________ / __________ /")
            for cell in (left, right):
                cell.paragraphs[-1].paragraph_format.space_after = Pt(14)

    def _add_section_body(self, text: str) -> None:
        if not text or not text.strip():
            return
        # Don't replace "\\n" globally: that would break LaTeX commands such
        # as \neq, \nu and \nabla inside formulas.
        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        for segment in split_display_math(normalized):
            if segment.is_math:
                self._add_formula(segment.latex or "")
            else:
                self._add_section_prose(segment.text)

    def _add_section_prose(self, text: str) -> None:
        """Add regular section text, keeping legacy standalone formulas."""
        normalized = text
        if not normalized.strip():
            return
        if normalized.count("\n") < 2 and ("##" in normalized or "**" in normalized):
            normalized = re.sub(r"\s*(#{1,6}\s+)", r"\n\1", normalized)
            normalized = re.sub(r"\s+(\*\*\d)", r"\n\1", normalized)
        subsection_title = None
        for raw_line in normalized.split("\n"):
            line = raw_line.strip()
            if not line or _MD_HR_RE.match(line):
                continue

            subsection = _SUBSECTION_RE.match(line)
            if subsection and len(line) <= 200:
                self._add_subsection_heading(line)
                subsection_title = subsection.group(2)
                continue
            if subsection_title:
                line = re.sub(
                    rf"^(\d+\.\d+\.?\s*)?{re.escape(subsection_title)}[.:]?\s*", "", line, flags=re.IGNORECASE,
                ).strip()
                subsection_title = None
                if not line:
                    continue

            if _FORMULA_RE.match(line) and len(line) <= 250:
                self._add_formula(line)
                continue

            heading = _MD_HEADING_RE.match(line)
            if heading:
                self._add_inline_heading(heading.group(2).strip(), level=len(heading.group(1)))
                continue
            if line.startswith("#"):
                line = re.sub(r"^#{1,6}\s*", "", line).strip()
                if line:
                    self._add_inline_heading(line, level=3)
                continue
            only_bold = _MD_BOLD_RE.fullmatch(line)
            if only_bold:
                self._add_inline_heading(only_bold.group(1).strip(), level=3)
                continue
            self._add_body_paragraph(line)

    def _add_subsection_heading(self, text: str) -> None:
        p = self.document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.first_line_indent = Cm(self.template["first_line_indent_cm"])
        p.paragraph_format.space_before = Pt(12)
        p.paragraph_format.keep_with_next = True
        self._apply_line_spacing(p.paragraph_format)
        run = p.add_run(_MD_BOLD_RE.sub(r"\1", text))
        run.bold = True

    def _add_inline_heading(self, title: str, level: int = 2) -> None:
        title = _MD_BOLD_RE.sub(r"\1", title).strip()
        if not title:
            return
        p = self.document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if title.isupper() else WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_before = Pt(12 if title.isupper() else 10 if level <= 2 else 8)
        p.paragraph_format.space_after = Pt(6 if title.isupper() else 4)
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.keep_with_next = True
        self._apply_line_spacing(p.paragraph_format)
        run = p.add_run(title)
        run.bold = True
        size = self.template["heading_font_size"] if level <= 2 else self.template["base_font_size"]
        run.font.size = Pt(size)

    def _add_body_paragraph(self, text: str) -> None:
        cleaned = "\n".join(
            _MD_HEADING_RE.sub(lambda m: m.group(2), line) if _MD_HEADING_RE.match(line) else line
            for line in text.split("\n")
        ).strip()
        cleaned = re.sub(r"^#{1,6}\s+", "", cleaned).strip()
        if not cleaned:
            return
        p = self.document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p.paragraph_format.space_after = Pt(0 if self._is_gost else 6)
        indent_cm = self.template["first_line_indent_cm"]
        if indent_cm:
            p.paragraph_format.first_line_indent = Cm(indent_cm)
        has_inline_math = any(segment.is_math for segment in split_inline_math(cleaned))
        self._apply_line_spacing(p.paragraph_format, allow_expand=has_inline_math)
        self._append_formatted_text(p, cleaned)
        for run in p.runs:
            if run.text and ("**" in run.text or run.text.startswith("#")):
                run.text = run.text.replace("**", "").lstrip("#").strip()

    def _append_formatted_text(self, paragraph, text: str) -> None:
        """Add prose with inline LaTeX converted to native Word equations."""
        for segment in split_inline_math(text):
            if segment.is_math:
                self._append_math(paragraph, segment.latex or "", fallback=segment.text)
            elif segment.text:
                self._append_markdown_runs(paragraph, segment.text)

    @staticmethod
    def _append_markdown_runs(paragraph, text: str) -> None:
        pos = 0
        for match in _MD_BOLD_RE.finditer(text):
            if match.start() > pos:
                InstructionDocxBuilder._append_italic_runs(paragraph, text[pos:match.start()])
            run = paragraph.add_run(match.group(1))
            run.bold = True
            pos = match.end()
        if pos < len(text):
            InstructionDocxBuilder._append_italic_runs(paragraph, text[pos:])

    @staticmethod
    def _append_italic_runs(paragraph, text: str) -> None:
        if not text:
            return
        pos = 0
        for match in _MD_ITALIC_RE.finditer(text):
            if match.start() > pos:
                InstructionDocxBuilder._append_plain_runs(paragraph, text[pos:match.start()])
            run = paragraph.add_run(match.group(1))
            run.italic = True
            pos = match.end()
        if pos < len(text):
            InstructionDocxBuilder._append_plain_runs(paragraph, text[pos:])

    @staticmethod
    def _append_plain_runs(paragraph, text: str) -> None:
        pos = 0
        for match in _APPENDIX_REF_RE.finditer(text):
            if match.start() > pos:
                paragraph.add_run(text[pos:match.start()])
            paragraph.add_run(match.group(0)).italic = True
            pos = match.end()
        if pos < len(text):
            paragraph.add_run(text[pos:])

    def _apply_line_spacing(self, paragraph_format, *, allow_expand: bool = False) -> None:
        spacing_pt = self.template["line_spacing_pt"]
        if spacing_pt and allow_expand:
            # An exact 18 pt line clips fractions and other tall equations.
            # Single spacing lets Word/LibreOffice grow the line to the full
            # height of inline/display Office Math.
            paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            paragraph_format.line_spacing = 1.0
            return
        if spacing_pt:
            paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
            paragraph_format.line_spacing = Pt(spacing_pt)
        else:
            paragraph_format.line_spacing = 1.15

    def _add_appendices(self) -> None:
        for i, appendix in enumerate(self.data.appendices):
            section = self.document.add_section()
            if appendix.orientation == "landscape":
                section.orientation = WD_ORIENT.LANDSCAPE
                section.page_width = Cm(29.7)
                section.page_height = Cm(21.0)
            else:
                section.orientation = WD_ORIENT.PORTRAIT
                section.page_width = Cm(21.0)
                section.page_height = Cm(29.7)

            self._add_appendix_title(i + 1, appendix.title)

            if appendix.type == "text" and appendix.text:
                self._add_section_body(appendix.text)
            elif appendix.type == "image" and appendix.image_paths:
                self._add_appendix_images(appendix.image_paths)
            elif appendix.type == "image" and appendix.source_url:
                note = self.document.add_paragraph()
                note_run = note.add_run("Чертёж в техпаспорте не найден — прилагается отдельно.")
                note_run.italic = True
                note_run.font.color.rgb = RGBColor.from_string("808080")
            elif appendix.type == "table" and appendix.table:
                self._add_table(appendix.table)
            elif appendix.type == "complex" and appendix.blocks:
                self._add_complex_appendix(appendix)
            else:
                self.document.add_paragraph("(содержимое приложения недоступно)")

    def _add_appendix_title(self, number: int, title: str) -> None:
        if not self._is_gost:
            p = self.document.add_paragraph()
            run = p.add_run(f"Приложение {number}. {title}")
            run.bold = True
            p.paragraph_format.space_before = Pt(12)
            return
        label = self.document.add_paragraph()
        label.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        label.add_run(f"Приложение {number}").italic = True
        name = self.document.add_paragraph()
        name.alignment = WD_ALIGN_PARAGRAPH.CENTER
        name.paragraph_format.space_before = Pt(6)
        name.paragraph_format.space_after = Pt(12)
        name.paragraph_format.keep_with_next = True
        name.add_run(title).bold = True

    def _add_appendix_images(self, paths: list[str]) -> None:
        from docx.image.image import Image as DocxImage

        section = self.document.sections[-1]
        max_width = section.page_width - section.left_margin - section.right_margin
        max_height = section.page_height - section.top_margin - section.bottom_margin - Cm(3.5)
        for idx, path in enumerate(paths):
            if idx > 0:
                self.document.add_page_break()
            image = DocxImage.from_file(path)
            scale = min(max_width / image.px_width, max_height / image.px_height)
            self.document.add_picture(path, width=int(image.px_width * scale), height=int(image.px_height * scale))
            self.document.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER

    def _add_formula(self, text: str, first: bool = True, last: bool = True) -> None:
        p = self.document.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.first_line_indent = Cm(0)
        p.paragraph_format.space_before = Pt(12 if first else 4)
        p.paragraph_format.space_after = Pt(12 if last else 4)
        p.paragraph_format.keep_together = True
        self._apply_line_spacing(p.paragraph_format, allow_expand=True)
        self._append_math(p, text, display=True)

    def _add_complex_appendix(self, appendix) -> None:
        blocks = appendix.blocks or []
        for idx, block in enumerate(blocks):
            block_type = block.get("type")
            if block_type == "heading":
                p = self.document.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                run = p.add_run(block.get("text", ""))
                run.bold = True
                level = block.get("level", 2)
                size = self.template["heading_font_size"] if level <= 2 else self.template["base_font_size"]
                run.font.size = Pt(size)
                p.paragraph_format.space_before = Pt(12)
                p.paragraph_format.space_after = Pt(6)
            elif block_type == "formula":
                first = idx == 0 or blocks[idx - 1].get("type") != "formula"
                last = idx == len(blocks) - 1 or blocks[idx + 1].get("type") != "formula"
                self._add_formula(block.get("text", ""), first, last)
            elif block_type == "text":
                p = self.document.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                p.paragraph_format.space_after = Pt(6)
                indent_cm = self.template["first_line_indent_cm"]
                if indent_cm:
                    p.paragraph_format.first_line_indent = Cm(indent_cm)
                plain_text = block.get("text", "")
                has_inline_math = any(segment.is_math for segment in split_inline_math(plain_text))
                self._apply_line_spacing(p.paragraph_format, allow_expand=has_inline_math)
                self._append_formatted_text(p, plain_text)
            elif block_type == "table":
                table_data = block.get("table", {})
                if table_data:
                    try:
                        t = Table.from_dict(table_data, context="complex_appendix")
                        self._add_table(t)
                    except DocumentValidationError:
                        pass

    # =========================================================================
    # ФОРМУЛЫ: LaTeX → OMML (редактируемые формулы Word)
    # =========================================================================
    def _append_math(self, paragraph, source: str, *, display: bool = False,
                     fallback: Optional[str] = None) -> None:
        latex = source.strip()
        for opening, closing in (("\\[", "\\]"), ("$$", "$$"), ("\\(", "\\)")):
            if latex.startswith(opening) and latex.endswith(closing) and len(latex) > len(opening) + len(closing):
                latex = latex[len(opening):-len(closing)].strip()
                break
        try:
            math = latex_to_omml(latex)
        except LatexToOmmlError as exc:
            log.warning("Не удалось преобразовать формулу LaTeX в OMML: %s (%s)", latex[:200], exc)
            run = paragraph.add_run(fallback if fallback is not None else latex)
            run.font.name = self.template["font_name"]
            run.font.size = Pt(self.template["base_font_size"])
            return

        if display:
            math_paragraph = OxmlElement("m:oMathPara")
            math_paragraph.append(math)
            paragraph._p.append(math_paragraph)
        else:
            paragraph._p.append(math)

    def _add_table(self, table_data: Table) -> None:
        shading = self.template["table_header_shading"]
        shading = self.template["accent_color"] if shading == "accent" else shading

        if table_data.title:
            caption = self.document.add_paragraph()
            caption_run = caption.add_run(table_data.title)
            caption_run.bold = True
            caption_run.font.size = Pt(11)
            caption.paragraph_format.space_before = Pt(10)
            caption.paragraph_format.space_after = Pt(4)
            caption.paragraph_format.first_line_indent = Cm(0)

        if table_data.headers:
            n_cols = len(table_data.headers)
        else:
            n_cols = 7 if table_data.is_complex else max(len(row) for row in table_data.rows)
        has_header = bool(table_data.headers)
        header_row_count = (2 if table_data.header_structure else 1) if has_header else 0
        number_row_count = 1 if has_header and table_data.numbered else 0

        if table_data.is_complex and table_data.complex_rows:
            total_data_rows = 0
            for row_data in table_data.complex_rows:
                if row_data.get("type") == "text_block":
                    total_data_rows += 1
                elif row_data.get("type") == "norm_block":
                    total_data_rows += len(row_data.get("norms", []))
        else:
            total_data_rows = len(table_data.rows)

        n_rows = total_data_rows + header_row_count + number_row_count
        table = self.document.add_table(rows=n_rows, cols=n_cols)
        table.style = "Table Grid"
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.autofit = False
        self._set_table_borders(table, table_data.border_sz)

        section = self.document.sections[-1]
        usable_width = section.page_width - section.left_margin - section.right_margin
        col_width = int(usable_width) // max(n_cols, 1)
        font_pt = 10 if n_cols >= 6 else 12
        widths = [col_width] * n_cols
        if not has_header and not table_data.is_complex and n_cols > 2:
            label_width = int(Cm(3))
            widths = [label_width] + [(int(usable_width) - label_width) // (n_cols - 1)] * (n_cols - 1)
            for column, width in zip(table.columns, widths):
                column.width = width

        row_offset = 0
        if has_header:
            if table_data.header_structure:
                level1 = [(rs, cs, txt) for rs, cs, txt in table_data.header_structure
                          if rs == 2 or (rs == 1 and cs > 1)]
                level2 = [(rs, cs, txt) for rs, cs, txt in table_data.header_structure
                          if rs == 1 and cs == 1]

                col_idx = 0
                sub_cols: list[int] = []
                for rowspan, colspan, text in level1:
                    if rowspan == 2:
                        cell = table.cell(0, col_idx).merge(table.cell(1, col_idx))
                    else:
                        cell = table.cell(0, col_idx).merge(table.cell(0, col_idx + colspan - 1))
                        sub_cols.extend(range(col_idx, col_idx + colspan))
                    self._fill_header_cell(cell, text, col_width * colspan, font_pt, shading)
                    col_idx += colspan

                for (_, _, text), c in zip(level2, sub_cols):
                    self._fill_header_cell(table.cell(1, c), text, col_width, font_pt, shading)
            else:
                for c, header_text in enumerate(table_data.headers):
                    self._fill_header_cell(table.rows[0].cells[c], header_text, col_width, font_pt, shading)

            if number_row_count:
                for c in range(n_cols):
                    cell = table.cell(header_row_count, c)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    run = p.add_run(str(c + 1))
                    run.font.size = Pt(font_pt)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            row_offset = header_row_count + number_row_count
            for r in range(row_offset):
                tr_pr = table.rows[r]._tr.get_or_add_trPr()
                tbl_header = OxmlElement("w:tblHeader")
                tbl_header.set(qn("w:val"), "true")
                tr_pr.append(tbl_header)

        if table_data.is_complex and table_data.complex_rows:
            self._add_complex_table_rows(table, table_data.complex_rows, row_offset, n_cols, col_width, font_pt)
        else:
            for r, row_values in enumerate(table_data.rows):
                for c, value in enumerate(row_values):
                    cell = table.rows[r + row_offset].cells[c]
                    cell.width = widths[c]
                    cell.text = ""
                    p = cell.paragraphs[0]
                    run = p.add_run(value)
                    run.font.size = Pt(font_pt)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

        for row in table.rows:
            for cell in row.cells:
                cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER

        spacer = self.document.add_paragraph()
        spacer.paragraph_format.space_after = Pt(6)

    def _add_complex_table_rows(self, table, rows, row_offset, n_cols, col_width, font_pt):
        current_row = row_offset
        for row_data in rows:
            if row_data.get("type") == "text_block":
                cell = table.cell(current_row, 0).merge(table.cell(current_row, n_cols - 1))
                cell.text = ""
                p = cell.paragraphs[0]
                run = p.add_run(row_data["text"])
                run.font.size = Pt(font_pt)
                run.bold = True
                current_row += 1
            elif row_data.get("type") == "norm_block":
                num_norms = len(row_data["norms"])
                if num_norms > 1:
                    path_cell = table.cell(current_row, 0).merge(table.cell(current_row + num_norms - 1, 0))
                else:
                    path_cell = table.cell(current_row, 0)
                path_cell.text = ""
                p = path_cell.paragraphs[0]
                run = p.add_run(row_data["path_cell"]["text"])
                run.font.size = Pt(font_pt)
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                if num_norms > 1:
                    side_cell = table.cell(current_row, 2).merge(table.cell(current_row + num_norms - 1, 2))
                else:
                    side_cell = table.cell(current_row, 2)
                side_cell.text = ""
                p = side_cell.paragraphs[0]
                run = p.add_run(row_data["side_cell"]["text"])
                run.font.size = Pt(font_pt)
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                if num_norms > 1:
                    who_fixes_cell = table.cell(current_row, 5).merge(table.cell(current_row + num_norms - 1, 5))
                else:
                    who_fixes_cell = table.cell(current_row, 5)
                who_fixes_cell.text = ""
                p = who_fixes_cell.paragraphs[0]
                run = p.add_run(row_data["who_fixes_cell"]["text"])
                run.font.size = Pt(font_pt)
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                if num_norms > 1:
                    who_removes_cell = table.cell(current_row, 6).merge(table.cell(current_row + num_norms - 1, 6))
                else:
                    who_removes_cell = table.cell(current_row, 6)
                who_removes_cell.text = ""
                p = who_removes_cell.paragraphs[0]
                run = p.add_run(row_data["who_removes_cell"]["text"])
                run.font.size = Pt(font_pt)
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                for i, norm in enumerate(row_data["norms"]):
                    row_idx = current_row + i
                    cell = table.cell(row_idx, 1)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    run = p.add_run(norm["slope"])
                    run.font.size = Pt(font_pt)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                    cell = table.cell(row_idx, 3)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    run = p.add_run(norm["shoes"])
                    run.font.size = Pt(font_pt)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                    cell = table.cell(row_idx, 4)
                    cell.text = ""
                    p = cell.paragraphs[0]
                    run = p.add_run(norm["axes"])
                    run.font.size = Pt(font_pt)
                    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

                current_row += num_norms

    def _fill_header_cell(self, cell, text: str, width: int, font_pt: int, shading: Optional[str]) -> None:
        cell.width = width
        p = cell.paragraphs[0]
        p.clear()
        run = p.add_run(text)
        run.bold = True
        run.font.size = Pt(font_pt)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if shading:
            run.font.color.rgb = RGBColor.from_string("FFFFFF")
            self._set_cell_shading(cell, shading)

    @staticmethod
    def _set_cell_shading(cell, color_hex: str) -> None:
        tc_pr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), color_hex)
        tc_pr.append(shd)


import logging

log = logging.getLogger(__name__)


def generate_docx_bytes(payload: dict[str, Any] | str) -> bytes:
    if isinstance(payload, str):
        payload = json.loads(payload)
    doc_data = InstructionDocument.from_dict(payload)
    document = InstructionDocxBuilder(doc_data).build()
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def generate_docx_file(payload: dict[str, Any] | str, output_path: str) -> str:
    data = generate_docx_bytes(payload)
    with open(output_path, "wb") as f:
        f.write(data)
    return output_path


def _default_output_path(input_path: Path) -> Path:
    return input_path.with_suffix(".docx")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Генерация .docx инструкции по эксплуатации станции из JSON-файла."
    )
    parser.add_argument("input_json", type=Path, help="Путь к JSON-файлу")
    parser.add_argument("-o", "--output", type=Path, default=None, help="Путь к выходному .docx")
    args = parser.parse_args(argv)
    if not args.input_json.exists():
        parser.error(f"Файл не найден: {args.input_json}")
    try:
        payload = json.loads(args.input_json.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        print(f"Ошибка разбора JSON в {args.input_json}: {e}", file=sys.stderr)
        return 1
    output_path = args.output or _default_output_path(args.input_json)
    try:
        generate_docx_file(payload, str(output_path))
    except DocumentValidationError as e:
        print(f"Ошибка валидации данных: {e}", file=sys.stderr)
        return 1
    print(f"Документ сохранён: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

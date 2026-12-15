"""Convert LaTeX formulas to native Word equations (OMML)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls, qn
from latex2mathml.converter import convert as latex_to_mathml
from mathml2omml import convert as mathml_to_omml


class LatexToOmmlError(ValueError):
    """The LaTeX source could not be converted to OMML."""


@dataclass(frozen=True)
class TextSegment:
    """A piece of text that is either plain prose or a LaTeX formula."""

    text: str
    latex: str | None = None

    @property
    def is_math(self) -> bool:
        return self.latex is not None


# A standalone formula: \[...\] or $$...$$, possibly split across lines.
_DISPLAY_MATH_RE = re.compile(
    r"(?<!\\)\\\[(?P<bracket>.+?)(?<!\\)\\\]"
    r"|(?<!\\)\$\$(?P<dollar>.+?)(?<!\\)\$\$",
    re.DOTALL,
)

# A formula inside a paragraph: \(...\) or $...$.
_INLINE_MATH_RE = re.compile(
    r"(?<!\\)\\\((?P<paren>.+?)(?<!\\)\\\)"
    r"|(?<![\\$])\$(?!\$)(?P<dollar>[^$\n]+?)(?<!\\)\$(?!\$)",
    re.DOTALL,
)


def _split_math(text: str, pattern: re.Pattern[str]) -> list[TextSegment]:
    segments: list[TextSegment] = []
    position = 0
    for match in pattern.finditer(text):
        if match.start() > position:
            segments.append(TextSegment(text[position:match.start()]))
        groups = match.groupdict()
        latex = (groups.get("bracket") or groups.get("dollar") or groups.get("paren") or "").strip()
        if latex:
            segments.append(TextSegment(match.group(0), latex))
        else:
            segments.append(TextSegment(match.group(0)))
        position = match.end()
    if position < len(text):
        segments.append(TextSegment(text[position:]))
    return segments


def split_display_math(text: str) -> list[TextSegment]:
    """Split text into prose and standalone LaTeX formulas."""

    return _split_math(text, _DISPLAY_MATH_RE)


def split_inline_math(text: str) -> list[TextSegment]:
    """Split prose into text and inline LaTeX formulas."""

    return _split_math(text, _INLINE_MATH_RE)


def latex_to_omml(latex: str) -> object:
    """Return an ``m:oMath`` element for a LaTeX formula.

    Raises ``LatexToOmmlError`` for malformed or unsupported LaTeX so callers
    can keep the document generation going and show the original source.
    """

    source = str(latex).strip()
    if not source:
        raise LatexToOmmlError("Пустая формула")
    try:
        mathml = latex_to_mathml(source)
        omml = mathml_to_omml(mathml)
        # mathml2omml returns a fragment without namespace declarations.
        wrapper = parse_xml(f"<root {nsdecls('m')}>{omml}</root>")
        element = wrapper[0]
        if element.tag != qn("m:oMath"):
            raise ValueError(f"ожидался m:oMath, получен {element.tag}")
        # Detach from the temporary wrapper before inserting into a paragraph.
        wrapper.remove(element)
        _unwrap_plain_boxes(element)
        return element
    except Exception as exc:  # noqa: BLE001 - converter can fail in many ways
        if isinstance(exc, LatexToOmmlError):
            raise
        raise LatexToOmmlError(str(exc)) from exc


def _unwrap_plain_boxes(root) -> None:
    """Remove ``m:box`` layout wrappers without border/alignment properties.

    mathml2omml wraps every MathML ``mrow`` in ``m:box``. These plain wrappers
    are redundant for the formulas we generate; boxes with explicit
    ``m:boxPr`` properties are kept. Unwrapping also makes the OMML easier to
    inspect and avoids relying on renderer-specific layout handling.
    """

    for box in reversed(list(root.iter(qn("m:box")))):
        if box.find(qn("m:boxPr")) is not None:
            continue
        content = box.find(qn("m:e"))
        parent = box.getparent()
        if content is None or parent is None:
            continue
        position = parent.index(box)
        for child in list(content):
            parent.insert(position, child)
            position += 1
        parent.remove(box)

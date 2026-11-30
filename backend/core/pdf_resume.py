"""
Convert a (single-column) resume PDF into a Word document that keeps its look.

Every text span is read with its font, size, bold/italic, colour, position and
link, then rebuilt as clean Word paragraphs:

* large text            -> centred name/title
* bold, slightly larger -> section heading with a rule underneath
* centred lines         -> centred paragraph (e.g. the contact line)
* bullet lines          -> real Word bullets
* text pushed to the right margin (dates, "github") -> right-aligned tab stop
* links                 -> clickable hyperlinks

Each visual line becomes one paragraph with normal spaces between words, so the
resume tailoring step can find sections and change keywords in place without
touching formatting. Icon fonts (e.g. FontAwesome in LaTeX templates) are
dropped; the contact line keeps its text and links.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

BULLETS = ("•", "●", "▪", "◦", "∙", "‣", "·")  # only at the start of a line
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")
_PRIVATE_USE = re.compile("[-]")
# TeX fonts aren't installed on most machines; Cambria (bundled with Office)
# is the closest common serif. Other fonts keep their family name.
_FONT_MAP = {
    "lmroman": "Cambria", "cmu": "Cambria", "cmr": "Cambria", "computermodern": "Cambria",
    "helvetica": "Arial", "arialmt": "Arial", "timesnewromanps": "Times New Roman", "times": "Times New Roman",
}


@dataclass
class Span:
    text: str
    x0: float
    x1: float
    size: float
    bold: bool
    italic: bool
    color: int
    font: str
    link: str | None = None


@dataclass
class Line:
    spans: list[Span]
    y0: float
    y1: float
    kind: str = "text"  # title | heading | centered | bullet | text
    right: list[Span] = field(default_factory=list)  # right-aligned part

    @property
    def x0(self) -> float:
        return self.spans[0].x0 if self.spans else 0.0


def _is_icon(span_font: str, text: str) -> bool:
    return "awesome" in span_font.lower() or "icon" in span_font.lower() or bool(_PRIVATE_USE.search(text))


def _family(pdf_font: str) -> str:
    base = pdf_font.split("+")[-1]
    family = re.split(r"[-,]", base)[0]
    key = re.sub(r"[^a-z]", "", family.lower())
    for prefix, mapped in _FONT_MAP.items():
        if key.startswith(prefix):
            return mapped
    # "TimesNewRomanPSMT" -> "Times New Roman"; "Calibri" -> "Calibri"
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", re.sub(r"(PS)?MT$", "", family)) or "Cambria"


def _link_label(uri: str) -> str:
    known = {"linkedin.com": "LinkedIn", "github.com": "GitHub", "twitter.com": "Twitter", "x.com": "X"}
    host = re.sub(r"^(mailto:|tel:)", "", uri)
    host = re.sub(r"^https?://(www\.)?", "", host).split("/")[0]
    return next((label for domain, label in known.items() if host.endswith(domain)), host)


def _rgb(color: int) -> RGBColor:
    return RGBColor((color >> 16) & 255, (color >> 8) & 255, color & 255)


def _read_lines(page: Any) -> list[Line]:
    links = [(link["from"], link["uri"]) for link in page.get_links() if link.get("uri")]
    lines: list[Line] = []
    for block in page.get_text("dict")["blocks"]:
        for raw in block.get("lines", []):
            spans: list[Span] = []
            icon_links: list[tuple[float, float, str, Any]] = []
            for s in raw["spans"]:
                text = _XML_INVALID.sub("", s["text"])
                x0, y0, x1, y1 = s["bbox"]
                link = next((uri for rect, uri in links if rect.intersects((x0, y0, x1, y1))), None)
                if text and _is_icon(s["font"], text):
                    if link:
                        icon_links.append((x0, x1, link, s))
                    continue
                if not text:
                    continue
                name = s["font"].lower()
                spans.append(Span(
                    text=text, x0=x0, x1=x1, size=round(s["size"], 1),
                    bold=bool(s["flags"] & 16) or "bold" in name or "black" in name,
                    italic=bool(s["flags"] & 2) or "italic" in name or "oblique" in name,
                    color=s.get("color", 0), font=s["font"], link=link,
                ))
            # A link shown only as an icon (e.g. LinkedIn) would vanish with the
            # icon; give it a readable label instead.
            linked = {sp.link for sp in spans}
            for x0, x1, uri, s in icon_links:
                if uri not in linked:
                    body_size = spans[0].size if spans else round(s["size"], 1)
                    spans.append(Span(_link_label(uri), x0, x1, body_size, False, False, 0,
                                      spans[0].font if spans else s["font"], uri))
                    linked.add(uri)
            if spans and "".join(sp.text for sp in spans).strip():
                lines.append(Line(spans=spans, y0=raw["bbox"][1], y1=raw["bbox"][3]))
    # PyMuPDF can split one visual line into several "lines"; merge by baseline.
    lines.sort(key=lambda ln: ((ln.y0 + ln.y1) / 2, ln.x0))
    merged: list[Line] = []
    for line in lines:
        prev = merged[-1] if merged else None
        overlap = (min(prev.y1, line.y1) - max(prev.y0, line.y0)) if prev else 0
        height = min(line.y1 - line.y0, prev.y1 - prev.y0) if prev else 1
        if prev and overlap > 0.5 * height:
            merged[-1].spans.extend(line.spans)
            merged[-1].y0 = min(merged[-1].y0, line.y0)
        else:
            merged.append(line)
    for line in merged:
        line.spans.sort(key=lambda sp: sp.x0)
    return merged


def _classify(lines: list[Line], page_width: float, left: float, right_edge: float, body: float) -> None:
    centre = page_width / 2
    for line in lines:
        text = "".join(sp.text for sp in line.spans).strip()
        biggest = max(sp.size for sp in line.spans)
        full_mid = (line.spans[0].x0 + line.spans[-1].x1) / 2
        if (
            biggest < body * 1.6
            and abs(full_mid - centre) < 25
            and line.spans[0].x0 > left + 30
            and line.spans[-1].x1 < right_edge - 30
        ):
            line.kind = "centered"  # e.g. the contact line; never split it
            continue
        # Split off text pushed to the right margin (dates, links).
        for idx in range(1, len(line.spans)):
            gap = line.spans[idx].x0 - line.spans[idx - 1].x1
            if gap > 25 and line.spans[idx].x0 > left + (right_edge - left) * 0.55:
                line.right, line.spans = line.spans[idx:], line.spans[:idx]
                break
        width = line.spans[-1].x1 - line.spans[0].x0
        mid = (line.spans[0].x0 + line.spans[-1].x1) / 2
        if biggest >= body * 1.6:
            line.kind = "title"
        elif all(sp.bold for sp in line.spans if sp.text.strip()) and biggest >= body * 1.1 and not line.right:
            line.kind = "heading"
        elif text.startswith(BULLETS):
            line.kind = "bullet"
        elif abs(mid - centre) < 25 and width < (right_edge - left) * 0.85 and line.spans[0].x0 > left + 30:
            line.kind = "centered"


def _text_start(line: Line) -> float:
    """Where a bullet's text begins (after the bullet glyph)."""
    return next((sp.x0 for sp in line.spans if sp.text.strip(" " + "".join(BULLETS))), line.x0)


def _merge_wrapped(lines: list[Line], body: float) -> list[Line]:
    """Join a bullet's wrapped continuation lines back onto the bullet."""
    out: list[Line] = []
    for line in lines:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.kind == "bullet"
            and line.kind == "text"
            and not line.right
            and line.y0 - prev.y1 < body * 0.8
            and abs(line.x0 - _text_start(prev)) < 6
        ):
            prev.spans.append(Span(" ", 0, 0, body, False, False, 0, prev.spans[-1].font))
            prev.spans.extend(line.spans)
            prev.y1 = line.y1
        else:
            out.append(line)
    return out


def _add_hyperlink(paragraph: Any, url: str, text: str, span: Span, family: str) -> None:
    rel_id = paragraph.part.relate_to(
        url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True
    )
    link = OxmlElement("w:hyperlink")
    link.set(qn("r:id"), rel_id)
    run = paragraph.add_run(text)
    _style_run(run, span, family)
    link.append(run._r)
    paragraph._p.append(link)


def _style_run(run: Any, span: Span, family: str) -> None:
    run.bold = span.bold
    run.italic = span.italic
    run.font.size = Pt(span.size)
    run.font.name = family
    run._element.rPr.rFonts.set(qn("w:eastAsia"), family)
    if span.color:
        run.font.color.rgb = _rgb(span.color)


def _add_spans(paragraph: Any, spans: list[Span]) -> None:
    started = False  # drop the bullet glyph and any spaces before the first word
    for span in spans:
        text = span.text
        if not started:
            text = text.lstrip()
            if text.startswith(BULLETS):
                text = text[1:].lstrip()
            if not text:
                continue
            started = True
        family = _family(span.font)
        if span.link:
            _add_hyperlink(paragraph, span.link, text, span, family)
        else:
            _style_run(paragraph.add_run(text), span, family)


def _heading_rule(paragraph: Any) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for key, value in (("w:val", "single"), ("w:sz", "4"), ("w:space", "1"), ("w:color", "808080")):
        bottom.set(qn(key), value)
    borders.append(bottom)
    p_pr.append(borders)


def _contact_line(spans: list[Span]) -> list[Span]:
    """
    Icons are dropped, so put " | " wherever a wide gap (an icon's spot) separates
    two items. Measured between visible words, ignoring the spaces around icons.
    """
    out: list[Span] = []
    last_end: float | None = None
    for span in spans:
        if not span.text.strip():
            continue
        if last_end is not None:
            gap = span.x0 - last_end
            sep = "  |  " if gap > 8 else " "
            out.append(Span(sep, 0, 0, span.size, False, False, 0, span.font))
        out.append(Span(span.text.strip(), span.x0, span.x1, span.size, span.bold, span.italic,
                        span.color, span.font, span.link))
        last_end = span.x1
    return out


def pdf_to_formatted_docx(pdf_bytes: bytes) -> bytes:
    """Layout-preserving conversion. Raises ValueError if the PDF has no usable text."""
    import fitz  # PyMuPDF

    pdf = fitz.open(stream=pdf_bytes, filetype="pdf")
    doc = Document()
    for paragraph in list(doc.paragraphs):
        paragraph._p.getparent().remove(paragraph._p)
    total_lines = 0

    for page_number, page in enumerate(pdf):
        lines = _read_lines(page)
        if not lines:
            continue
        sizes = Counter(sp.size for ln in lines for sp in ln.spans for _ in sp.text)
        body = sizes.most_common(1)[0][0]
        left = min(ln.x0 for ln in lines)
        right_edge = max((ln.right or ln.spans)[-1].x1 for ln in lines)
        _classify(lines, page.rect.width, left, right_edge, body)
        lines = _merge_wrapped(lines, body)

        section = doc.sections[0] if page_number == 0 else doc.add_section(WD_SECTION.NEW_PAGE)
        section.page_width, section.page_height = Pt(page.rect.width), Pt(page.rect.height)
        margin = max(18.0, left - 2)
        section.left_margin = section.right_margin = Pt(margin)
        section.top_margin = section.bottom_margin = Pt(max(18.0, min(ln.y0 for ln in lines) - 4))
        text_width = page.rect.width - 2 * margin

        for line in lines:
            if line.kind == "bullet":
                paragraph = doc.add_paragraph(style="List Bullet")
            else:
                paragraph = doc.add_paragraph()
            fmt = paragraph.paragraph_format
            fmt.space_before = Pt(6 if line.kind == "heading" else 0)
            fmt.space_after = Pt(3 if line.kind == "heading" else 0)
            fmt.line_spacing = 1.0
            if line.kind in ("title", "centered"):
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif line.kind == "text":
                fmt.left_indent = Pt(max(0.0, line.x0 - left))
            elif line.kind == "bullet":
                fmt.left_indent = Pt(max(12.0, _text_start(line) - left))
                fmt.first_line_indent = Pt(-10)
            if line.kind == "heading":
                _heading_rule(paragraph)

            spans = _contact_line(line.spans) if line.kind == "centered" else line.spans
            _add_spans(paragraph, spans)
            if line.right:
                fmt.tab_stops.add_tab_stop(Pt(text_width), WD_TAB_ALIGNMENT.RIGHT)
                paragraph.add_run("\t")
                _add_spans(paragraph, line.right)
            total_lines += 1
    pdf.close()

    if total_lines == 0:
        raise ValueError("No text found in the PDF (is it a scanned image?)")
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


__all__ = ["pdf_to_formatted_docx"]

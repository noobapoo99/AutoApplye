"""
Guidelines every tailored resume must follow, and the checks that enforce them.

1. Follow the template: the tailored resume is the base resume with words
   changed. Same sections in the same order, same lines, same styles. Nothing
   is added or removed.
2. Use bullets: lines that are bullets stay real Word bullets. The bullet is
   drawn by Word, so a typed glyph ("•", "-") is never added in front of it.
3. Stay inside one page: an edit may not make a line wrap onto more lines
   than it did, so the resume never grows past its page.

The same rules go to the AI in every strategy's prompt (``guidelines_prompt``)
and are enforced when the .docx is written (``resume_agent._save_edited_resume``).
"""
from __future__ import annotations

import math
import re
from typing import Any

RESUME_GUIDELINES: list[str] = [
    "Follow the template: keep every section, heading and line in the same order. "
    "Never add or remove lines, bullets or sections (no summary).",
    "Use bullets: experience and project lines stay bullet points. Return bullet lines "
    "as plain text without a typed bullet character; the template draws the bullet.",
    "Stay inside one page: a line may not get longer than it was. When you swap in a "
    "keyword, keep the line the same length or shorter.",
]

MAX_PAGES = 1

# Glyphs an AI types in front of a bullet line.
_BULLET_GLYPH = re.compile(r"^\s*(?:[•·●▪◦‣∙*]|[-–—](?=\s))\s*")

# Average character width as a share of the font size (serif body fonts such as
# Cambria/Times are ~0.45-0.5). Used only to compare an edit with the original,
# so being a little off cancels out.
_CHAR_WIDTH = 0.48
_DEFAULT_SIZE = 10.0
_LINE_HEIGHT = 1.17


def guidelines_prompt() -> str:
    """The guidelines as a prompt block."""
    return "Resume guidelines (must follow):\n" + "\n".join(f"- {rule}" for rule in RESUME_GUIDELINES)


def is_bullet(paragraph: Any) -> bool:
    """A real Word bullet: a list style, or list numbering on the paragraph."""
    style = getattr(getattr(paragraph, "style", None), "name", "") or ""
    if "list" in style.lower():
        return True
    p_pr = paragraph._p.pPr
    return p_pr is not None and p_pr.numPr is not None


def strip_bullet_glyph(text: str) -> str:
    return _BULLET_GLYPH.sub("", text, count=1)


def fit_to_paragraph(paragraph: Any, new_text: str) -> str:
    """
    Make an edited line fit its template paragraph's bullet style: a Word bullet
    takes no typed glyph; a line that typed its glyph keeps it.
    """
    if is_bullet(paragraph) and not _BULLET_GLYPH.match(paragraph.text):
        return strip_bullet_glyph(new_text)
    return new_text


def _font_size(paragraph: Any) -> float:
    sizes = [run.font.size.pt for run in paragraph.runs if run.font.size and run.text.strip()]
    if sizes:
        return max(set(sizes), key=sizes.count)
    style_font = getattr(getattr(paragraph, "style", None), "font", None)
    if style_font is not None and style_font.size:
        return style_font.size.pt
    return _DEFAULT_SIZE


def _text_width(doc: Any, paragraph: Any) -> float:
    section = doc.sections[0]
    width = (section.page_width.pt - section.left_margin.pt - section.right_margin.pt)
    indent = paragraph.paragraph_format.left_indent
    return max(72.0, width - (indent.pt if indent else 0.0))


def estimate_lines(doc: Any, paragraph: Any, text: str | None = None) -> int:
    """How many lines the paragraph wraps to (an estimate from font size and width)."""
    text = paragraph.text if text is None else text
    if not text.strip():
        return 1
    # A right-aligned date after a tab sits on the first line if it fits.
    chars = len(text.replace("\t", "    "))
    per_line = _text_width(doc, paragraph) / (_font_size(paragraph) * _CHAR_WIDTH)
    return max(1, math.ceil(chars / per_line))


def fits_like_original(doc: Any, paragraph: Any, new_text: str) -> bool:
    """True if the edited line wraps to no more lines than the original did."""
    return estimate_lines(doc, paragraph, new_text) <= estimate_lines(doc, paragraph)


def estimate_pages(doc: Any) -> float:
    """Estimated page count of a document (heights of wrapped lines plus spacing)."""
    section = doc.sections[0]
    usable = section.page_height.pt - section.top_margin.pt - section.bottom_margin.pt
    height = 0.0
    for paragraph in doc.paragraphs:
        fmt = paragraph.paragraph_format
        spacing = fmt.line_spacing if isinstance(fmt.line_spacing, float) else 1.0
        height += estimate_lines(doc, paragraph) * _font_size(paragraph) * _LINE_HEIGHT * spacing
        height += (fmt.space_before.pt if fmt.space_before else 0.0)
        height += (fmt.space_after.pt if fmt.space_after else 0.0)
    return round(height / usable, 2) if usable > 0 else 0.0


def check_guidelines(base_doc: Any, edited_doc: Any) -> list[str]:
    """Guideline violations of a written resume compared with its template (empty = OK)."""
    problems: list[str] = []
    base = [p for p in base_doc.paragraphs if p.text.strip()]
    edited = [p for p in edited_doc.paragraphs if p.text.strip()]
    if len(base) != len(edited):
        problems.append(f"template: {len(edited)} lines instead of {len(base)}")
    else:
        for b, e in zip(base, edited, strict=True):
            if is_bullet(b) != is_bullet(e) or b.style.name != e.style.name:
                problems.append(f"template: line style changed ({e.text[:40]!r})")
                break
            if is_bullet(e) and not _BULLET_GLYPH.match(b.text) and _BULLET_GLYPH.match(e.text):
                problems.append(f"bullets: typed bullet character added ({e.text[:40]!r})")
                break
    pages = estimate_pages(edited_doc)
    if pages > MAX_PAGES and pages > estimate_pages(base_doc):
        problems.append(f"one page: estimated {pages:.2f} pages")
    return problems


__all__ = [
    "MAX_PAGES",
    "RESUME_GUIDELINES",
    "check_guidelines",
    "estimate_lines",
    "estimate_pages",
    "fit_to_paragraph",
    "fits_like_original",
    "guidelines_prompt",
    "is_bullet",
    "strip_bullet_glyph",
]

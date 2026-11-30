"""Resume formatting survives PDF upload and tailoring edits."""
import io

import fitz
import pytest
from docx import Document

from core.docx_edit import _runs, clone_paragraph_after, keep_right_aligned_part, set_text_keep_format
from core.pdf_resume import pdf_to_formatted_docx


def make_resume_pdf() -> bytes:
    pdf = fitz.open()
    page = pdf.new_page(width=612, height=792)
    page.insert_text((230, 60), "Jane Doe", fontsize=24, fontname="hebo")
    contact = "jane@example.com"
    page.insert_text((250, 85), contact, fontsize=9, fontname="helv")
    page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(250, 76, 330, 88), "uri": "mailto:jane@example.com"})
    page.insert_text((40, 120), "Experience", fontsize=12, fontname="hebo")
    page.insert_text((48, 140), "Software Engineer", fontsize=10, fontname="hebo")
    page.insert_text((500, 140), "Jan 2026", fontsize=10, fontname="heit")
    page.insert_text((56, 156), "•", fontsize=10, fontname="helv")
    page.insert_text((66, 156), "Built", fontsize=10, fontname="helv")
    page.insert_text((92, 156), "SwiftUI", fontsize=10, fontname="hebo")
    page.insert_text((134, 156), " apps for rail staff.", fontsize=10, fontname="helv")
    return pdf.tobytes()


@pytest.fixture
def converted():
    return Document(io.BytesIO(pdf_to_formatted_docx(make_resume_pdf())))


def test_layout_is_rebuilt(converted):
    paragraphs = [p for p in converted.paragraphs if p.text.strip()]
    texts = [p.text for p in paragraphs]
    assert texts[0] == "Jane Doe" and paragraphs[0].alignment is not None  # centred title
    assert "jane@example.com" in texts[1] and paragraphs[1].alignment is not None
    assert "Experience" in texts
    assert "Software Engineer\tJan 2026" in texts  # date right-aligned via tab
    bullet = next(p for p in paragraphs if "SwiftUI" in p.text)
    assert bullet.style.name == "List Bullet" and not bullet.text.startswith(("•", " "))
    assert [r.text for r in _runs(bullet) if r.bold and r.text.strip()] == ["SwiftUI"]
    assert sum(len(list(p.hyperlinks)) for p in paragraphs) == 1


def test_scanned_pdf_without_text_is_rejected():
    pdf = fitz.open()
    pdf.new_page()
    with pytest.raises(ValueError):
        pdf_to_formatted_docx(pdf.tobytes())


def bullet_paragraph():
    doc = Document()
    p = doc.add_paragraph()
    p.add_run("Built ")
    p.add_run("SwiftUI").bold = True
    p.add_run(" apps for rail staff.")
    return doc, p


def test_keyword_edit_keeps_bold():
    _, p = bullet_paragraph()
    set_text_keep_format(p, "Built SwiftUI apps for railway staff.")
    assert p.text == "Built SwiftUI apps for railway staff."
    assert [r.text for r in p.runs if r.bold] == ["SwiftUI"]


def test_replacing_a_bold_keyword_stays_bold():
    _, p = bullet_paragraph()
    set_text_keep_format(p, "Built UIKit apps for rail staff.")
    assert [r.text for r in p.runs if r.bold] == ["UIKit"]


def test_clone_keeps_run_formatting():
    _, p = bullet_paragraph()
    clone = clone_paragraph_after(p, "Wrote tests.")
    assert clone.text == "Wrote tests." and p.text.startswith("Built")


def test_tab_before_date_is_restored():
    old = "Software Engineer - Acme\tJan 2026 - Present"
    assert keep_right_aligned_part(old, "Software Engineer - Acme Jan 2026 - Present") == old
    assert keep_right_aligned_part(old, "iOS Engineer - Acme  Jan 2026 - Present") == "iOS Engineer - Acme\tJan 2026 - Present"

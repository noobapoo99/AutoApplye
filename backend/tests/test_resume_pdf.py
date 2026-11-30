"""PDF resumes (LaTeX ones especially) convert to a clean .docx."""
import io

from docx import Document

from core.resume_store import _clean_pdf_line, _pdf_to_docx


def test_clean_pdf_line():
    assert _clean_pdf_line("# me@example.com") == "me@example.com"
    assert _clean_pdf_line("§ handle") == "handle"
    assert _clean_pdf_line("ð") == ""  # an icon alone
    assert _clean_pdf_line("\x0c Skills\x07") == "Skills"  # control + private-use chars
    assert _clean_pdf_line("• Built APIs") == "• Built APIs"  # bullets stay
    assert _clean_pdf_line("Experience") == "Experience"


def test_pdf_with_control_characters_converts(tmp_path):
    import fitz

    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Jane Doe\nExperience\n• Built things\x07 fast")
    data = pdf.tobytes()

    doc = Document(io.BytesIO(_pdf_to_docx(data, "Jane_Resume.pdf")))
    lines = [p.text for p in doc.paragraphs if p.text.strip()]
    assert lines[0] == "Jane Doe"  # no file-name title
    assert "Experience" in lines

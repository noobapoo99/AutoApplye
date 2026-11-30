"""Tailored resumes follow the template, keep real bullets and stay on one page."""
from docx import Document

from agents.base import RESUME_STRATEGIES
from core.resume_guidelines import (
    RESUME_GUIDELINES,
    check_guidelines,
    estimate_pages,
    fit_to_paragraph,
    fits_like_original,
    guidelines_prompt,
    is_bullet,
)


def _resume(tmp_path, bullets=("Built REST APIs in Python",)):
    doc = Document()
    doc.add_paragraph("Jane Doe")
    doc.add_paragraph("Experience")
    for line in bullets:
        doc.add_paragraph(line, style="List Bullet")
    doc.add_paragraph("Technical Skills")
    doc.add_paragraph("Python, React")
    path = tmp_path / "base_resume.docx"
    doc.save(path)
    return path


def test_every_strategy_prompt_carries_the_guidelines():
    import inspect

    for strategy in RESUME_STRATEGIES.values():
        assert "guidelines_prompt()" in inspect.getsource(strategy.edit)
    text = guidelines_prompt()
    assert len(RESUME_GUIDELINES) == 3 and "template" in text and "bullet" in text and "one page" in text


def test_word_bullets_never_get_a_typed_glyph(tmp_path):
    doc = Document(_resume(tmp_path))
    bullet = doc.paragraphs[2]
    assert is_bullet(bullet) and not is_bullet(doc.paragraphs[0])
    assert fit_to_paragraph(bullet, "• Built RESTful services") == "Built RESTful services"
    assert fit_to_paragraph(bullet, "- Built RESTful services") == "Built RESTful services"
    # A plain line that typed its own glyph keeps it.
    plain = doc.add_paragraph("• Typed bullet")
    assert fit_to_paragraph(plain, "• Typed bullets") == "• Typed bullets"


def test_a_line_may_not_wrap_longer(tmp_path):
    doc = Document(_resume(tmp_path))
    bullet = doc.paragraphs[2]
    assert fits_like_original(doc, bullet, "Built RESTful services in Python")
    assert not fits_like_original(doc, bullet, "Built RESTful services in Python " * 8)


def test_check_flags_off_template_and_overflow(tmp_path):
    base = Document(_resume(tmp_path))
    assert check_guidelines(base, base) == []
    longer = Document(_resume(tmp_path, bullets=["Did a thing " * 20] * 60))
    assert estimate_pages(longer) > 1
    problems = check_guidelines(base, longer)
    assert any(p.startswith("template") for p in problems)
    assert any(p.startswith("one page") for p in problems)


def _agent(tmp_path, monkeypatch):
    from agents import resume_agent

    path = _resume(tmp_path)
    monkeypatch.setattr(resume_agent, "BASE_RESUME_PATH", path)
    agent = resume_agent.ResumeEditorAgent(llm=object(), scorer=object())
    text = "\n".join(p.text for p in Document(path).paragraphs)
    return agent, text


def test_writer_strips_glyphs_and_keeps_bullet_style(tmp_path, monkeypatch):
    agent, text = _agent(tmp_path, monkeypatch)
    saved = agent._save_edited_resume(
        {"edited_sections": {"Experience": "• Built RESTful services in Python"}}, tmp_path / "out.docx", text
    )
    out = Document(saved["path"]).paragraphs
    assert out[2].text == "Built RESTful services in Python" and is_bullet(out[2])
    assert saved["applied"] == ["experience"] and saved["guideline_issues"] == []
    assert saved["pages"] <= 1


def test_writer_refuses_edits_that_change_the_line_count(tmp_path, monkeypatch):
    agent, text = _agent(tmp_path, monkeypatch)
    saved = agent._save_edited_resume(
        {"edited_sections": {"Experience": "Built REST APIs in Python\nAlso led a team"}},
        tmp_path / "out.docx", text,
    )
    assert saved["off_template"] == ["Experience"] and saved["applied"] == []
    assert len(Document(saved["path"]).paragraphs) == len(text.splitlines())


def test_writer_keeps_lines_that_would_wrap_longer(tmp_path, monkeypatch):
    agent, text = _agent(tmp_path, monkeypatch)
    saved = agent._save_edited_resume(
        {"edited_sections": {"Experience": "Built REST APIs in Python " * 8}}, tmp_path / "out.docx", text
    )
    assert saved["kept_for_length"] and saved["applied"] == []
    assert Document(saved["path"]).paragraphs[2].text == "Built REST APIs in Python"

"""
resume_store.py — Central helpers for resume file and user profile management.

Resume is stored at DATA_DIR/base_resume.docx.
User profile is stored at DATA_DIR/user_profile.json.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RESUME_PATH = DATA_DIR / "base_resume.docx"
PROFILE_PATH = DATA_DIR / "user_profile.json"
EXTRA_SKILLS_PATH = DATA_DIR / "extra_skills.json"
GMAIL_TOKEN_PATH = DATA_DIR / "gmail_token.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Resume helpers
# ---------------------------------------------------------------------------

def get_resume_metadata() -> dict[str, Any] | None:
    """Return metadata about the stored resume, or None if no resume exists."""
    if not RESUME_PATH.exists():
        return None
    stat = RESUME_PATH.stat()
    return {
        "uploaded": True,
        "filename": RESUME_PATH.name,
        "size_bytes": stat.st_size,
        "last_modified": datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat(),
    }


def get_resume_text() -> str:
    """
    Extract plain text from the stored base_resume.docx.
    Falls back to a minimal placeholder if no resume is uploaded yet.
    """
    if not RESUME_PATH.exists():
        logger.warning("No resume found at %s — using placeholder text", RESUME_PATH)
        return _placeholder_resume_text()

    try:
        from docx import Document  # type: ignore
        document = Document(str(RESUME_PATH))
        paragraphs = [
            p.text.strip()
            for p in document.paragraphs
            if p.text and p.text.strip()
        ]
        if paragraphs:
            return "\n".join(paragraphs)
        logger.warning("Resume DOCX parsed but contained no text — using placeholder")
    except Exception as exc:
        logger.exception("Failed to read resume DOCX: %s", exc)

    return _placeholder_resume_text()


def save_resume(file_bytes: bytes, original_filename: str) -> dict[str, Any]:
    """
    Accept raw bytes of a .docx or .pdf file, convert PDF→DOCX if needed,
    persist as base_resume.docx, and return metadata.
    """
    original_filename_lower = original_filename.lower()

    if original_filename_lower.endswith(".docx"):
        _write_resume_bytes(file_bytes)

    elif original_filename_lower.endswith(".pdf"):
        _write_resume_bytes(pdf_resume_to_docx(file_bytes, original_filename))

    else:
        raise ValueError(
            f"Unsupported resume file type: {original_filename}. "
            "Please upload a .docx or .pdf file."
        )

    metadata = get_resume_metadata()
    assert metadata is not None
    return metadata


def _write_resume_bytes(data: bytes) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    RESUME_PATH.write_bytes(data)
    logger.info("Resume saved to %s (%d bytes)", RESUME_PATH, len(data))


# Characters XML 1.0 (and therefore .docx) can't contain.
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff\ud800-\udfff]")


# A lone icon glyph left in front of contact details ("# me@x.com", "§ handle").
_LEADING_ICON = re.compile(r"^[^\w\s•·\-–*(\[\"']\s+")


def _clean_pdf_line(line: str) -> str:
    """
    One line of PDF text, made safe and tidy for the .docx. PDFs (LaTeX
    resumes especially) carry icon glyphs and control characters: a .docx
    can't hold the control characters, and the icons leave stray symbols.
    """
    text = _XML_INVALID.sub("", line)
    text = re.sub("[\ue000-\uf8ff]", "", text).strip()  # private-use icon glyphs
    text = _LEADING_ICON.sub("", text)
    # Lines that were only an icon (e.g. "ð") have no word characters left.
    if len(re.sub(r"\W", "", text)) < 2:
        return ""
    return text


def pdf_resume_to_docx(pdf_bytes: bytes, original_filename: str) -> bytes:
    """
    PDF resume -> .docx that keeps its look (fonts, bold, bullets, right-aligned
    dates, links). Falls back to a plain text-only conversion if the layout
    can't be read, so an upload never fails just because of formatting.
    """
    from core.pdf_resume import pdf_to_formatted_docx

    try:
        return pdf_to_formatted_docx(pdf_bytes)
    except Exception:
        logger.warning("Formatted PDF conversion failed for %s; using plain text", original_filename, exc_info=True)
        return _pdf_to_docx(pdf_bytes, original_filename)


def _pdf_to_docx(pdf_bytes: bytes, original_filename: str) -> bytes:
    """Plain conversion: one unformatted paragraph per line of PDF text (fallback)."""
    import io
    import tempfile

    try:
        import fitz  # PyMuPDF  # type: ignore
        from docx import Document  # type: ignore

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_pdf:
            tmp_pdf.write(pdf_bytes)
            tmp_pdf_path = tmp_pdf.name

        pdf_doc = fitz.open(tmp_pdf_path)
        full_text = "\n".join(
            pdf_doc.load_page(i).get_text("text")
            for i in range(pdf_doc.page_count)
        )
        pdf_doc.close()

        word_doc = Document()
        for line in full_text.splitlines():
            cleaned = _clean_pdf_line(line)
            if cleaned:
                word_doc.add_paragraph(cleaned)

        buf = io.BytesIO()
        word_doc.save(buf)
        buf.seek(0)
        return buf.read()

    except ImportError as exc:
        raise RuntimeError(
            "PyMuPDF (fitz) or python-docx is not installed — cannot convert PDF. "
            "Please upload a .docx file instead."
        ) from exc


def _placeholder_resume_text() -> str:
    """Generic stand-in used only until a real resume is uploaded (Settings page)."""
    return (
        "Your Name\n"
        "you@example.com | +1 555 0100 | linkedin.com/in/your-profile\n\n"
        "Summary\n"
        "No resume uploaded yet. Upload yours on the Settings page so tailoring has real content.\n\n"
        "Education\n"
        "University Name | Degree | Year\n\n"
        "Experience\n"
        "Job Title - Company | Start - End\n"
        "Describe what you built and its impact.\n\n"
        "Technical Skills\n"
        "Languages: Python, JavaScript\n"
    )

# ---------------------------------------------------------------------------
# User profile helpers
# ---------------------------------------------------------------------------

def get_user_profile() -> dict[str, Any] | None:
    """Return saved user profile dict, or None if not set."""
    if not PROFILE_PATH.exists():
        return None
    try:
        return json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.exception("Failed to read user profile: %s", exc)
        return None


def save_user_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Persist the user profile and return it."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_PATH.write_text(
        json.dumps(profile, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    logger.info("User profile saved to %s", PROFILE_PATH)
    return profile


# ---------------------------------------------------------------------------
# Extra skills: skills the user has that the base resume doesn't show
# ---------------------------------------------------------------------------

def _clean_skills(skills: list[Any]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in skills or []:
        skill = " ".join(str(item).split()).strip(" ,;")
        if skill and skill.lower() not in seen:
            seen.add(skill.lower())
            cleaned.append(skill)
    return cleaned


def get_extra_skills() -> list[str]:
    """Skills the user confirmed they have; tailoring may add these to the resume."""
    if not EXTRA_SKILLS_PATH.exists():
        return []
    try:
        data = json.loads(EXTRA_SKILLS_PATH.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Failed to read extra skills")
        return []
    return _clean_skills(data.get("skills", []) if isinstance(data, dict) else data)


def save_extra_skills(skills: list[Any]) -> list[str]:
    """Persist the extra skills list (trimmed, de-duplicated) and return it."""
    cleaned = _clean_skills(skills)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXTRA_SKILLS_PATH.write_text(
        json.dumps({"skills": cleaned}, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return cleaned


# ---------------------------------------------------------------------------
# Gmail OAuth credentials
# ---------------------------------------------------------------------------

def save_gmail_credentials(credentials: dict[str, Any]) -> None:
    """Persist Gmail OAuth credentials (authorized-user JSON) for the workers."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    GMAIL_TOKEN_PATH.write_text(json.dumps(credentials), encoding="utf-8")
    GMAIL_TOKEN_PATH.chmod(0o600)
    logger.info("Gmail credentials saved to %s", GMAIL_TOKEN_PATH)


def get_gmail_credentials() -> dict[str, Any] | None:
    """Return stored Gmail OAuth credentials, or None if Gmail isn't connected."""
    if not GMAIL_TOKEN_PATH.exists():
        return None
    try:
        return json.loads(GMAIL_TOKEN_PATH.read_text(encoding="utf-8"))
    except Exception:
        logger.exception("Failed to read Gmail credentials")
        return None


__all__ = [
    "DATA_DIR",
    "RESUME_PATH",
    "PROFILE_PATH",
    "EXTRA_SKILLS_PATH",
    "get_extra_skills",
    "save_extra_skills",
    "GMAIL_TOKEN_PATH",
    "save_gmail_credentials",
    "get_gmail_credentials",
    "get_resume_metadata",
    "get_resume_text",
    "save_resume",
    "get_user_profile",
    "save_user_profile",
]

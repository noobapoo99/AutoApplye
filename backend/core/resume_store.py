"""
resume_store.py — Central helpers for resume file and user profile management.

Resume is stored at DATA_DIR/base_resume.docx.
User profile is stored at DATA_DIR/user_profile.json.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RESUME_PATH = DATA_DIR / "base_resume.docx"
PROFILE_PATH = DATA_DIR / "user_profile.json"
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
        docx_bytes = _pdf_to_docx(file_bytes, original_filename)
        _write_resume_bytes(docx_bytes)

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


def _pdf_to_docx(pdf_bytes: bytes, original_filename: str) -> bytes:
    """Convert PDF bytes → DOCX bytes using PyMuPDF + python-docx."""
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
        word_doc.add_heading(original_filename.replace(".pdf", ""), level=0)
        for line in full_text.splitlines():
            stripped = line.strip()
            if stripped:
                word_doc.add_paragraph(stripped)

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
    "GMAIL_TOKEN_PATH",
    "save_gmail_credentials",
    "get_gmail_credentials",
    "get_resume_metadata",
    "get_resume_text",
    "save_resume",
    "get_user_profile",
    "save_user_profile",
]

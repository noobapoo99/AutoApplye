from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from sqlalchemy import JSON, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy import Enum as SAEnum
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class ApplicationStatus(str, Enum):
    discovered = "discovered"
    researching = "researching"
    resume_editing = "resume_editing"
    flagged_human = "flagged_human"
    applying = "applying"
    applied = "applied"
    email_received = "email_received"
    interview = "interview"
    rejected = "rejected"
    withdrawn = "withdrawn"


class Base(DeclarativeBase):
    pass


def _normalize_database_url(database_url: str) -> str:
    if database_url.startswith("postgresql://"):
        return database_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return database_url


def _get_database_url() -> str:
    try:
        from core.config import get_settings

        return get_settings().database_url
    except Exception:
        database_url = os.environ.get("DATABASE_URL")
        if database_url:
            return _normalize_database_url(database_url)
        raise


engine = create_async_engine(
    _get_database_url(),
    pool_pre_ping=True,
)
AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role_title: Mapped[str] = mapped_column(String(255), nullable=False)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    screenshot_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    external_apply_url: Mapped[str | None] = mapped_column(
        String(2048),
        nullable=True,
    )
    raw_payload: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    status: Mapped[ApplicationStatus] = mapped_column(
        SAEnum(ApplicationStatus, name="application_status"),
        default=ApplicationStatus.discovered,
        server_default=ApplicationStatus.discovered.value,
        nullable=False,
    )

    research: Mapped[CompanyResearch | None] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        single_parent=True,
        uselist=False,
    )
    application: Mapped[Application | None] = relationship(
        back_populates="job",
        cascade="all, delete-orphan",
        single_parent=True,
        uselist=False,
    )


class CompanyResearch(Base):
    __tablename__ = "company_research"
    __table_args__ = (
        CheckConstraint(
            "hallucination_score >= 0 AND hallucination_score <= 6",
            name="ck_company_research_hallucination_score",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    reddit_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    glassdoor_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    culture_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    required_skills_extended: Mapped[dict[str, Any] | list[Any] | None] = (
        mapped_column(JSON, nullable=True)
    )
    salary_range: Mapped[str | None] = mapped_column(String(255), nullable=True)
    interview_process: Mapped[str | None] = mapped_column(Text, nullable=True)
    red_flags: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    hallucination_score: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    hallucination_breakdown: Mapped[dict[str, Any] | list[Any] | None] = (
        mapped_column(JSON, nullable=True)
    )
    enriched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    job: Mapped[Job] = relationship(back_populates="research")


class ResumeVersion(Base):
    __tablename__ = "resume_versions"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    edited_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    changes_made: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    match_score_before: Mapped[float | None] = mapped_column(Float, nullable=True)
    match_score_after: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    applications: Mapped[list[Application]] = relationship(
        back_populates="resume_version",
    )


class Application(Base):
    __tablename__ = "applications"
    __table_args__ = (
        CheckConstraint(
            "hallucination_score >= 0 AND hallucination_score <= 6",
            name="ck_applications_hallucination_score",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
    )
    company_name: Mapped[str] = mapped_column(String(255), nullable=False)
    role_title: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[ApplicationStatus] = mapped_column(
        SAEnum(ApplicationStatus, name="application_status"),
        default=ApplicationStatus.discovered,
        server_default=ApplicationStatus.discovered.value,
        nullable=False,
    )
    resume_version_id: Mapped[str | None] = mapped_column(
        ForeignKey("resume_versions.id", ondelete="SET NULL"),
        nullable=True,
    )
    match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    form_fill_result: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    flagged_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    hallucination_score: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    job: Mapped[Job] = relationship(back_populates="application")
    resume_version: Mapped[ResumeVersion | None] = relationship(
        back_populates="applications",
    )
    email_threads: Mapped[list[EmailThread]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
    )


class EmailThread(Base):
    __tablename__ = "email_threads"
    __table_args__ = (
        CheckConstraint(
            "classification IN "
            "('interview_invite', 'rejection', 'assessment', "
            "'follow_up_needed', 'other')",
            name="ck_email_threads_classification",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    application_id: Mapped[str] = mapped_column(
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
    )
    gmail_thread_id: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    sender: Mapped[str] = mapped_column(String(255), nullable=False)
    classification: Mapped[str] = mapped_column(
        String(64),
        default="other",
        server_default="other",
        nullable=False,
    )
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    draft_followup: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    dlq_attempts: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )

    application: Mapped[Application] = relationship(back_populates="email_threads")


class PipelineRun(Base):
    """One pipeline run: a job search, or a manual action on an existing job."""

    __tablename__ = "pipeline_runs"

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    kind: Mapped[str] = mapped_column(String(32), default="search", nullable=False)
    query: Mapped[str | None] = mapped_column(String(512), nullable=True)
    params: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        index=True,
    )


class PipelineEvent(Base):
    """
    One step of a pipeline: a stage starting, finishing, failing or warning.

    Not foreign-keyed to runs/jobs on purpose: failures are recorded even when
    the job row was never written (e.g. a scrape that crashed).
    """

    __tablename__ = "pipeline_events"
    __table_args__ = (
        Index("ix_pipeline_events_run_created", "run_id", "created_at"),
        Index("ix_pipeline_events_job_created", "job_id", "created_at"),
        Index("ix_pipeline_events_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    error_type: Mapped[str | None] = mapped_column(String(255), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    traceback: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    data: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class SearchResult(Base):
    """
    One listing a search found, before anything is scraped.

    The user picks which results to start (status "started", linked to a
    job_id) or dismiss. Dismissed listings are hidden from later searches,
    matched by ``url_key`` (a normalised listing URL).
    """

    __tablename__ = "search_results"
    __table_args__ = (
        Index("ix_search_results_run_rank", "run_id", "rank"),
        Index("ix_search_results_url_key", "url_key"),
    )

    id: Mapped[str] = mapped_column(
        String(36),
        primary_key=True,
        default=lambda: str(uuid4()),
    )
    run_id: Mapped[str] = mapped_column(String(36), nullable=False)
    url_key: Mapped[str] = mapped_column(String(512), nullable=False)
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    title: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    role_title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    snippet: Mapped[str | None] = mapped_column(Text, nullable=True)
    rank: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # new | started | dismissed
    status: Mapped[str] = mapped_column(String(16), default="new", nullable=False)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with AsyncSessionLocal() as session:
        yield session


async def init_db() -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)


__all__ = [
    "Application",
    "ApplicationStatus",
    "AsyncSessionLocal",
    "Base",
    "CompanyResearch",
    "EmailThread",
    "Job",
    "PipelineEvent",
    "PipelineRun",
    "ResumeVersion",
    "SearchResult",
    "get_db",
    "init_db",
]

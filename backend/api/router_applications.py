import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from api.serializers import (
    serialize_application_detail,
    serialize_application_summary,
    serialize_datetime,
)
from core.config import get_settings
from core.queue import JD_SCRAPE, queue_manager
from core.resume_store import DATA_DIR
from core.tracking import INFO, MANUAL, QUEUED, SCRAPE, record_event, run_id_for_job
from db.models import Application, ApplicationStatus, AsyncSessionLocal, Job, PipelineEvent, ResumeVersion

router = APIRouter(prefix="/api", tags=["applications"])
logger = logging.getLogger(__name__)
settings = get_settings()
BACKEND_ROOT = DATA_DIR.parent


def _job_strategy(job: Job | None) -> str | None:
    """Resume strategy chosen when the job was started (kept in its raw payload)."""
    payload = job.raw_payload if job is not None else None
    return payload.get("strategy") if isinstance(payload, dict) else None


@router.get("/applications")
async def list_applications() -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as session:
        applications = (
            await session.scalars(
                select(Application).order_by(Application.last_updated.desc())
            )
        ).all()
        return [serialize_application_summary(application) for application in applications]


@router.get("/applications/{application_id}")
async def get_application(application_id: str) -> dict[str, Any]:
    async with AsyncSessionLocal() as session:
        application = await session.scalar(
            select(Application)
            .options(selectinload(Application.email_threads))
            .where(Application.id == application_id)
        )
        if application is None:
            raise HTTPException(status_code=404, detail="Application not found")

        return serialize_application_detail(application)


async def _latest_fact_checks(session: Any, job_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Each job's most recent fact-check result (score, failed criteria), from its run events."""
    if not job_ids:
        return {}
    events = await session.scalars(
        select(PipelineEvent)
        .where(PipelineEvent.job_id.in_(job_ids))
        .order_by(PipelineEvent.created_at.desc())
    )
    latest: dict[str, dict[str, Any]] = {}
    for event in events:
        check = (event.data or {}).get("hallucination") if isinstance(event.data, dict) else None
        if event.job_id in latest or not isinstance(check, dict):
            continue
        if check.get("score") is None and not check.get("unavailable"):
            continue  # stage without a fact check (e.g. scrape)
        latest[event.job_id] = {
            "stage": event.stage,
            "score": check.get("score"),
            "max_score": check.get("max_score"),
            "failed": check.get("failed"),
            "unavailable": bool(check.get("unavailable")),
        }
    return latest


@router.get("/flagged")
async def get_flagged_applications() -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as session:
        applications = (
            await session.scalars(
                select(Application)
                .options(selectinload(Application.job))
                .where(Application.status == ApplicationStatus.flagged_human)
                .order_by(Application.last_updated.desc())
            )
        ).all()
        fact_checks = await _latest_fact_checks(session, [a.job_id for a in applications])

        return [
            {
                "id": application.id,
                "job_id": application.job_id,
                "company_name": application.company_name,
                "role_title": application.role_title,
                "status": application.status.value,
                "match_score": application.match_score,
                "flagged_reason": application.flagged_reason,
                "fact_check": fact_checks.get(application.job_id),
                "hallucination_score": application.hallucination_score,
                "resume_version_id": application.resume_version_id,
                "apply_url": (
                    (application.job.external_apply_url or application.job.source_url)
                    if application.job else None
                ),
                "last_updated": serialize_datetime(application.last_updated),
            }
            for application in applications
        ]


@router.get("/emails")
async def list_emails() -> list[dict[str, Any]]:
    # This was also in main.py, let's keep it in applications router for now as it relates to communications
    # from core.serializers import serialize_email_thread
    from api.serializers import serialize_email_thread
    from db.models import EmailThread
    async with AsyncSessionLocal() as session:
        email_threads = (
            await session.scalars(
                select(EmailThread)
                .order_by(EmailThread.received_at.desc())
                .limit(50)
            )
        ).all()
        return [serialize_email_thread(thread) for thread in email_threads]


@router.get("/applications/resume/{resume_version_id}")
async def get_resume_file(resume_version_id: str) -> FileResponse:
    async with AsyncSessionLocal() as session:
        version = await session.get(ResumeVersion, resume_version_id)
        if not version or not version.edited_filename:
            raise HTTPException(status_code=404, detail="Resume version not found")

        resume_dir = Path(settings.RESUME_DIR)
        if not resume_dir.is_absolute():
            if settings.RESUME_DIR.startswith("data/"):
                resume_dir = DATA_DIR / Path(settings.RESUME_DIR).relative_to("data")
            else:
                resume_dir = BACKEND_ROOT / settings.RESUME_DIR
            
        resume_path = resume_dir / version.edited_filename
        abs_resume_path = resume_path.absolute()
        
        if not resume_path.exists():
            # Debug: what else is in that directory?
            dir_contents = []
            if resume_dir.exists():
                dir_contents = [f.name for f in resume_dir.iterdir() if f.is_file()]
            
            error_detail = (
                f"Resume file not found on disk at {abs_resume_path}. "
                f"Directory exists: {resume_dir.exists()}. "
                f"Files in directory: {dir_contents}. "
                f"Please ensure the resume worker is running and sharing the volume."
            )
            logger.error(error_detail)
            raise HTTPException(status_code=404, detail=error_detail)

        return FileResponse(
            path=str(resume_path),
            filename=version.edited_filename,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )


@router.post("/applications/{application_id}/status")
async def update_status(application_id: str, payload: dict[str, Any]) -> dict[str, str]:
    new_status = payload.get("status")
    if not new_status or new_status not in [s.value for s in ApplicationStatus]:
        raise HTTPException(status_code=400, detail="Invalid status")

    async with AsyncSessionLocal() as session:
        application = await session.get(Application, application_id)
        if not application:
            raise HTTPException(status_code=404, detail="Application not found")

        application.status = ApplicationStatus(new_status)
        
        # Also update parent Job row
        job = await session.get(Job, application.job_id)
        if job:
            job.status = ApplicationStatus(new_status)
            
        await session.commit()
    
    return {"status": "ok", "new_status": new_status}


@router.post("/applications/{application_id}/rerun")
async def rerun_pipeline(application_id: str) -> dict[str, str]:
    """Run the job through the whole pipeline again, starting from Scrape."""
    async with AsyncSessionLocal() as session:
        application = await session.scalar(
            select(Application)
            .options(selectinload(Application.job))
            .where(Application.id == application_id)
        )
        if not application:
            raise HTTPException(status_code=404, detail="Application not found")
        job = application.job
        if job is None or not job.source_url:
            raise HTTPException(status_code=409, detail="This job has no posting URL to scrape again")

        application.status = ApplicationStatus.discovered
        job.status = ApplicationStatus.discovered

        run_id = await run_id_for_job(application.job_id, manual_action="Manual re-run")
        raw = job.raw_payload if isinstance(job.raw_payload, dict) else {}
        message = {
            "run_id": run_id,
            "job_id": application.job_id,
            "url": job.source_url,
            # Re-runs keep the resume strategy the job was started with.
            "strategy": _job_strategy(job),
            # Used if scraping can't extract these, as when the job was started.
            "company_name": application.company_name,
            "role_title": application.role_title,
            "location": raw.get("location"),
        }
        # Commit before publishing so a fast worker can't read the old status
        # and then have its own update overwritten by this commit.
        await session.commit()

    await queue_manager.publish(JD_SCRAPE, message, "jd.scrape.manual_rerun")
    await record_event(
        MANUAL, INFO, run_id=run_id, job_id=message["job_id"],
        message="Re-run requested: starting over from Scrape",
    )
    await record_event(
        SCRAPE, QUEUED, run_id=run_id, job_id=message["job_id"], message="Queued for scraping",
        data={"url": message["url"], "company_name": message["company_name"], "role_title": message["role_title"]},
    )

    return {"status": "queued"}

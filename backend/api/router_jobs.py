import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from agents import scout_agent as _scout_agent  # noqa: F401
from agents.base import AgentFactory
from api.schemas import ReviewDecisionRequest, SearchJobsRequest
from core.config import get_settings
from core.queue import JD_ENRICHED, JD_RAW, JD_READY, queue_manager
from core.tracking import FAILED, INFO, MANUAL, SEARCH, record_event, run_id_for_job, start_run
from core.websocket import event_payload, ws_manager
from db.models import Application, ApplicationStatus, AsyncSessionLocal

router = APIRouter(prefix="/api/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)


@router.post("/search")
async def search_jobs(
    request: SearchJobsRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, Any]:
    pipeline_id = str(uuid4())
    # The pipeline id doubles as the run id on the Runs page.
    await start_run(
        pipeline_id,
        kind="search",
        query=request.query,
        params={"max_jobs": request.max_jobs, "strategy": request.strategy},
    )

    async def run_pipeline() -> None:
        agent_started = False
        await ws_manager.broadcast(
            event_payload(
                "pipeline_started",
                pipeline_id=pipeline_id,
                query=request.query,
                max_jobs=request.max_jobs,
                strategy=request.strategy,
            )
        )

        try:
            scout = AgentFactory.create(
                "scout",
                search_query=request.query,
                max_jobs=request.max_jobs,
            )
            agent_started = True
            result = await scout.run(
                {
                    "search_query": request.query,
                    "job_id": pipeline_id,
                    "run_id": pipeline_id,
                    "strategy": request.strategy,
                }
            )
            jobs_found = len(result.get("discovered_jobs", []))
            await ws_manager.broadcast(
                event_payload(
                    "scout_complete",
                    pipeline_id=pipeline_id,
                    query=request.query,
                    max_jobs=request.max_jobs,
                    strategy=request.strategy,
                    jobs_found=jobs_found,
                )
            )
        except Exception as exc:
            logger.exception("Pipeline %s failed", pipeline_id)
            if not agent_started:
                # scout.run records its own failures; this covers setup errors.
                await record_event(
                    SEARCH, FAILED, run_id=pipeline_id,
                    message=f"Search could not start: {type(exc).__name__}: {exc}", error=exc,
                )
            await ws_manager.broadcast(
                event_payload(
                    "pipeline_error",
                    pipeline_id=pipeline_id,
                    query=request.query,
                    max_jobs=request.max_jobs,
                    strategy=request.strategy,
                    error=str(exc),
                )
            )

    background_tasks.add_task(run_pipeline)
    return {
        "pipeline_id": pipeline_id,
        "status": "started",
        "query": request.query,
    }


@router.post("/review/{job_id}")
async def review_application(
    job_id: str,
    request: ReviewDecisionRequest,
) -> dict[str, Any]:
    # Served at /api/jobs/review/{job_id} (router prefix is /api/jobs).
    if job_id != request.job_id:
        raise HTTPException(status_code=400, detail="Path job_id must match body.job_id")

    async with AsyncSessionLocal() as session:
        application = await session.scalar(
            select(Application)
            .options(
                selectinload(Application.job),
                selectinload(Application.resume_version),
            )
            .where(Application.job_id == job_id)
        )
        if application is None:
            raise HTTPException(status_code=404, detail="Application not found")

        run_id = await run_id_for_job(job_id, manual_action=f"Manual review: {request.decision}")

        if request.decision == "proceed":
            # Collected here and sent after commit so workers never see stale status.
            pending_publish: tuple[str, dict[str, Any], str] | None = None
            # Intelligent Routing: If we lack the apply URL or resume, 
            # go back to research or resume edit instead of erroring with 409.
            
            apply_url = application.job.external_apply_url if application.job else None
            resume_version = application.resume_version
            
            # 1. If no apply URL, we definitely need research
            if not apply_url:
                logger.info("Apply Anyway: Missing URL for %s, routing to RESEARCH", job_id)
                pending_publish = (
                    JD_RAW, 
                    {
                        "job_id": job_id,
                        "run_id": run_id,
                        "company_name": application.company_name,
                        "role_title": application.role_title,
                        "raw_text": application.job.raw_text if application.job else ""
                    },
                    "jd.raw.manual"
                )
                application.status = ApplicationStatus.researching
            
            # 2. If we have URL but no edited resume, we need resume phase
            elif not resume_version or not resume_version.edited_filename:
                logger.info("Apply Anyway: Missing Resume for %s, routing to RESUME", job_id)
                pending_publish = (
                    JD_ENRICHED,
                    {
                        "job_id": job_id,
                        "run_id": run_id,
                        "company_name": application.company_name,
                        "role_title": application.role_title,
                        "raw_text": application.job.raw_text if application.job else "",
                    },
                    "jd.enriched.manual"
                )
                application.status = ApplicationStatus.resume_editing
            
            # 3. We have everything, proceed to application
            else:
                logger.info("Apply Anyway: All systems go for %s, routing to APPLICATION", job_id)
                settings = get_settings()
                resume_dir = Path(settings.RESUME_DIR)
                if not resume_dir.is_absolute():
                    resume_dir = Path(__file__).resolve().parent.parent / settings.RESUME_DIR
                resume_path = str(resume_dir / resume_version.edited_filename)
                pending_publish = (
                    JD_READY,
                    {
                        "job_id": application.job_id,
                        "run_id": run_id,
                        "company_name": application.company_name,
                        "role_title": application.role_title,
                        "external_apply_url": apply_url,
                        "resume_path": resume_path,
                        "match_score": application.match_score,
                        "resume_version_id": application.resume_version_id,
                    },
                    "jd.ready.manual",
                )
                application.status = ApplicationStatus.applying

            await session.commit()
            if pending_publish is not None:
                await queue_manager.publish(*pending_publish)
            await record_event(
                MANUAL,
                INFO,
                run_id=run_id,
                job_id=job_id,
                message=f"Apply Anyway: sent to {application.status.value.replace('_', ' ')}",
            )

            event_type = "human_approved" if application.status == ApplicationStatus.applying else "pipeline_triggered_manual"
            await ws_manager.broadcast(
                event_payload(
                    event_type,
                    job_id=application.job_id,
                    application_id=application.id,
                    status=application.status.value,
                )
            )
        else:
            application.status = ApplicationStatus.withdrawn
            await session.commit()
            await record_event(MANUAL, INFO, run_id=run_id, job_id=job_id, message="Skipped by reviewer")
            await ws_manager.broadcast(
                event_payload(
                    "human_skipped",
                    job_id=application.job_id,
                    application_id=application.id,
                    status=application.status.value,
                )
            )

        await session.refresh(application)
        return {
            "job_id": application.job_id,
            "decision": request.decision,
            "status": application.status.value,
        }

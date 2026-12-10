import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from agents import scout_agent as _scout_agent  # noqa: F401
from agents.base import DEFAULT_STRATEGY, RESUME_STRATEGIES, AgentFactory, strategy_label, strategy_options
from api.schemas import ReviewDecisionRequest, SearchJobsRequest, SearchResultsRequest, StartResultsRequest
from core.config import get_settings
from core.queue import JD_ENRICHED, JD_RAW, JD_READY, JD_SCRAPE, queue_manager
from core.tracking import (
    FAILED,
    INFO,
    MANUAL,
    QUEUED,
    SCRAPE,
    SEARCH,
    record_event,
    run_id_for_job,
    start_run,
)
from core.websocket import event_payload, ws_manager
from db import search_results
from db.models import Application, ApplicationStatus, AsyncSessionLocal, PipelineRun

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
        params={
            "max_jobs": request.max_jobs,
            **{
                key: value
                for key, value in (
                    ("location", request.location),
                    ("min_experience", request.min_experience),
                    ("max_experience", request.max_experience),
                )
                if value is not None
            },
        },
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
                    "location": request.location,
                    "min_experience": request.min_experience,
                    "max_experience": request.max_experience,
                    "job_id": pipeline_id,
                    "run_id": pipeline_id,
                }
            )
            jobs_found = len(result.get("listings", []))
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


async def _require_run(run_id: str) -> PipelineRun:
    async with AsyncSessionLocal() as session:
        run = await session.get(PipelineRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Search not found")
    return run


@router.get("/strategies")
async def list_strategies() -> dict[str, Any]:
    """Resume edit strategies the user can pick when starting jobs."""
    return {"default": DEFAULT_STRATEGY, "strategies": strategy_options()}


@router.post("/results/start")
async def start_results(request: StartResultsRequest) -> dict[str, Any]:
    """
    Send the chosen listings through the pipeline: queue each one for the
    scrape worker, which scrapes it and hands it to research. Starting a
    listing again retries it as the same job.
    """
    strategy = request.strategy or DEFAULT_STRATEGY
    if strategy not in RESUME_STRATEGIES:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown strategy '{strategy}'. Choose one of: {', '.join(RESUME_STRATEGIES)}",
        )
    run = await _require_run(request.run_id)
    search_params = run.params if isinstance(run.params, dict) else {}
    started = await search_results.mark_started(request.run_id, request.result_ids)
    if not started:
        raise HTTPException(status_code=409, detail="None of these listings can be started (dismissed or unknown)")

    noun = "listing" if len(started) == 1 else "listings"
    await record_event(
        MANUAL,
        INFO,
        run_id=request.run_id,
        message=f"Started the pipeline for {len(started)} {noun} (resume strategy: {strategy_label(strategy)})",
        data={"job_ids": [r["job_id"] for r in started], "strategy": strategy},
    )

    queued, failed = 0, 0
    for item in started:
        message = {
            "job_id": item["job_id"],
            "run_id": request.run_id,
            "url": item["url"],
            "strategy": strategy,
            # Search preview, used if scraping can't extract these.
            "company_name": item["company_name"],
            "role_title": item["role_title"],
            "location": item["location"],
            # The search's experience range: scrape checks the full posting
            # against it (previews often don't state experience).
            "min_experience": search_params.get("min_experience"),
            "max_experience": search_params.get("max_experience"),
        }
        label = {"url": item["url"], "company_name": item["company_name"], "role_title": item["role_title"]}
        try:
            await queue_manager.publish(JD_SCRAPE, message, "jd.scrape.new")
        except Exception as exc:
            failed += 1
            logger.exception("Failed to queue job %s for scraping", item["job_id"])
            await record_event(
                SCRAPE, FAILED, run_id=request.run_id, job_id=item["job_id"],
                message=f"Couldn't queue for Scrape: {type(exc).__name__}: {exc}", error=exc, data=label,
            )
            continue
        queued += 1
        await record_event(
            SCRAPE, QUEUED, run_id=request.run_id, job_id=item["job_id"],
            message="Queued for scraping", data=label,
        )

    return {
        "started": len(started),
        "queued": queued,
        "failed": failed,
        "skipped": len(request.result_ids) - len(started),
        "strategy": strategy,
        "results": started,
    }


@router.post("/results/dismiss")
async def dismiss_results(request: SearchResultsRequest) -> dict[str, int]:
    """Hide listings. Dismissed listings are also left out of future searches."""
    await _require_run(request.run_id)
    changed = await search_results.set_status(
        request.run_id, request.result_ids,
        from_status=search_results.NEW, to_status=search_results.DISMISSED,
    )
    return {"dismissed": changed}


@router.post("/results/restore")
async def restore_results(request: SearchResultsRequest) -> dict[str, int]:
    """Undo a dismissal."""
    await _require_run(request.run_id)
    changed = await search_results.set_status(
        request.run_id, request.result_ids,
        from_status=search_results.DISMISSED, to_status=search_results.NEW,
    )
    return {"restored": changed}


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
        # Re-runs keep the resume strategy the job was started with.
        raw = application.job.raw_payload if application.job else None
        strategy = raw.get("strategy") if isinstance(raw, dict) else None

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
                        "strategy": strategy,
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
                        "strategy": strategy,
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

import asyncio
import logging
import os

import structlog

from core.config import get_settings
from core.redaction import configure_logging_redaction

# Configure standard logging to match API settings so agent/core logs are visible
logging.basicConfig(
    level=getattr(logging, get_settings().log_level.upper(), logging.INFO),
    format="%(message)s",
)
configure_logging_redaction()  # keep API keys out of logs

# Import all agent modules to trigger @AgentFactory.register() decorators
import agents.application_agent  # noqa: F401
import agents.gmail_agent  # noqa: F401
import agents.research_agent  # noqa: F401
import agents.resume_agent  # noqa: F401
import agents.scout_agent  # noqa: F401
import agents.scrape_agent  # noqa: F401
from agents.base import AgentFactory
from core.health import heartbeat_loop
from core.queue import JD_ENRICHED, JD_RAW, JD_READY, JD_SCRAPE, queue_manager
from core.tracking import FAILED, INFO, WORKER, record_event

logger = structlog.get_logger()
WORKER_TYPE = os.environ.get("WORKER_TYPE", "research")

# Maps worker type → which queue to consume
QUEUE_MAP = {
    "scrape":      JD_SCRAPE,
    "research":    JD_RAW,
    "resume":      JD_ENRICHED,
    "application": JD_READY,
}

async def run_queue_worker():
    queue_key = QUEUE_MAP[WORKER_TYPE]
    await queue_manager.connect()
    agent = AgentFactory.create(WORKER_TYPE)
    logger.info("Worker started", type=WORKER_TYPE, queue=queue_key)
    await record_event(WORKER, INFO, message=f"{WORKER_TYPE} worker started, consuming {queue_key}")

    async def handle(payload: dict):
        await agent.run(payload)

    # Each scrape runs a headless browser; cap how many run at once per worker.
    # Run more scrape workers to go faster. Other workers keep the default.
    prefetch = int(os.environ.get("SCRAPE_CONCURRENCY", "2")) if WORKER_TYPE == "scrape" else None
    await queue_manager.consume(queue_key, handle, prefetch=prefetch)
    # Run forever — future never resolves
    await asyncio.get_event_loop().create_future()

async def run_gmail_worker():
    from sqlalchemy import select

    from agents.gmail_agent import GmailTrackerAgent
    from core.resume_store import get_gmail_credentials
    from db.models import Application, ApplicationStatus, AsyncSessionLocal

    await queue_manager.connect()
    logger.info("Gmail worker started, polling every 30 minutes")

    while True:
        try:
            async with AsyncSessionLocal() as db:
                result = await db.execute(
                    select(Application).where(
                        Application.status == ApplicationStatus.applied
                    )
                )
                applications = result.scalars().all()
                logger.info("Gmail poll", checking=len(applications))

                # Re-read every cycle so connecting Gmail takes effect without a restart.
                credentials = get_gmail_credentials()
                if not credentials:
                    logger.warning("Gmail not connected; visit /auth/gmail to authorize")
                    applications = []

                for app in applications:
                    agent = GmailTrackerAgent(credentials=credentials)
                    applied_at = app.applied_at or app.last_updated
                    try:
                        await agent.run({
                            "job_id": app.job_id,  # links Gmail checks to the job's timeline
                            "application_id": app.id,
                            "company_name": app.company_name,
                            "role_title": app.role_title,
                            "applied_at": applied_at.isoformat() if applied_at else "",
                        })
                    except Exception as e:
                        logger.error("Gmail agent error", app_id=app.id, error=str(e))
        except Exception as e:
            logger.error("Gmail poll error", error=str(e))
            await record_event(WORKER, FAILED, message=f"Gmail poll failed: {e}", error=e, data={"worker": "gmail"})

        await asyncio.sleep(1800)  # 30 minutes

async def main() -> None:
    """Run the worker with a heartbeat; record a crash so it shows on the Runs page."""
    if WORKER_TYPE != "gmail" and WORKER_TYPE not in QUEUE_MAP:
        raise ValueError(f"Unknown WORKER_TYPE: {WORKER_TYPE}")

    heartbeat = asyncio.create_task(heartbeat_loop(WORKER_TYPE))
    try:
        if WORKER_TYPE == "gmail":
            await run_gmail_worker()
        else:
            await run_queue_worker()
    except Exception as exc:
        await record_event(
            WORKER,
            FAILED,
            message=f"{WORKER_TYPE} worker crashed: {type(exc).__name__}: {exc}",
            error=exc,
            data={"worker": WORKER_TYPE},
        )
        raise
    finally:
        heartbeat.cancel()


if __name__ == "__main__":
    asyncio.run(main())

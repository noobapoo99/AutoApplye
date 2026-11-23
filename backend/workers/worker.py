import asyncio
import logging
import os

import structlog

from core.config import get_settings

# Configure standard logging to match API settings so agent/core logs are visible
logging.basicConfig(
    level=getattr(logging, get_settings().log_level.upper(), logging.INFO),
    format="%(message)s",
)

# Import all agent modules to trigger @AgentFactory.register() decorators
import agents.application_agent  # noqa: F401
import agents.gmail_agent  # noqa: F401
import agents.research_agent  # noqa: F401
import agents.resume_agent  # noqa: F401
import agents.scout_agent  # noqa: F401
from agents.base import AgentFactory
from core.queue import JD_ENRICHED, JD_RAW, JD_READY, queue_manager

logger = structlog.get_logger()
WORKER_TYPE = os.environ.get("WORKER_TYPE", "research")

# Maps worker type → which queue to consume
QUEUE_MAP = {
    "research":    JD_RAW,
    "resume":      JD_ENRICHED,
    "application": JD_READY,
}

async def run_queue_worker():
    queue_key = QUEUE_MAP[WORKER_TYPE]
    await queue_manager.connect()
    agent = AgentFactory.create(WORKER_TYPE)
    logger.info("Worker started", type=WORKER_TYPE, queue=queue_key)

    async def handle(payload: dict):
        await agent.run(payload)

    await queue_manager.consume(queue_key, handle)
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
                            "application_id": app.id,
                            "company_name": app.company_name,
                            "role_title": app.role_title,
                            "applied_at": applied_at.isoformat() if applied_at else "",
                        })
                    except Exception as e:
                        logger.error("Gmail agent error", app_id=app.id, error=str(e))
        except Exception as e:
            logger.error("Gmail poll error", error=str(e))

        await asyncio.sleep(1800)  # 30 minutes

if __name__ == "__main__":
    if WORKER_TYPE == "gmail":
        asyncio.run(run_gmail_worker())
    elif WORKER_TYPE in QUEUE_MAP:
        asyncio.run(run_queue_worker())
    else:
        raise ValueError(f"Unknown WORKER_TYPE: {WORKER_TYPE}")

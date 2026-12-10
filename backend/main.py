import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# Ensure backend root is in sys.path
BACKEND_ROOT = Path(__file__).resolve().parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

# Core imports
from api.router_applications import router as applications_router
from api.router_assist import router as assist_router
from api.router_auth import router as auth_router

# Router imports
from api.router_jobs import router as jobs_router
from api.router_runs import router as runs_router
from api.router_stats import router as stats_router
from api.router_user import router as user_router
from core.config import get_settings
from core.queue import queue_manager
from core.redaction import configure_logging_redaction
from core.tracking import API, FAILED, record_event
from core.websocket import redis_event_listener, ws_manager
from db.models import init_db

# Logging setup
logger = logging.getLogger(__name__)
logging.basicConfig(level=getattr(logging, get_settings().log_level.upper(), logging.INFO))
configure_logging_redaction()  # keep API keys out of logs
settings = get_settings()

APP_VERSION = "1.0.0"


@asynccontextmanager
async def lifespan(_: FastAPI):
    from sqlalchemy.engine import make_url

    # Log the host only: the URL contains the database password.
    logger.info("Initializing database at %s", make_url(get_settings().database_url).render_as_string(hide_password=True))
    await init_db()
    try:
        await queue_manager.connect()
    except Exception as exc:
        # Keep the API (and the Runs page) up; publishing retries the connection.
        logger.exception("RabbitMQ unreachable at startup")
        await record_event(
            API,
            FAILED,
            message=f"RabbitMQ unreachable at startup — jobs can't be handed to workers until it's back ({exc})",
            error=exc,
        )

    # Start Redis event listener in background
    listener_task = asyncio.create_task(redis_event_listener())
    
    try:
        yield
    finally:
        listener_task.cancel()
        await queue_manager.close()


app = FastAPI(
    title="AutoApply API",
    version=APP_VERSION,
    lifespan=lifespan
)

# Record unhandled errors as pipeline events so they show on the Runs page.
# Registered before CORS so CORS stays outermost and 500s keep their CORS
# headers (otherwise the browser reports a CORS error instead of the 500).
@app.middleware("http")
async def record_unhandled_errors(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception as exc:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        summary = f"{type(exc).__name__}: {exc}"
        event_id = await record_event(
            API,
            FAILED,
            message=f"{request.method} {request.url.path} crashed — {summary}",
            error=exc,
            data={"method": request.method, "path": request.url.path, "query": request.url.query or None},
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "error": summary[:500], "error_id": event_id},
        )


# Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# WebSocket Logs
@app.websocket("/ws/logs")
async def websocket_logs(ws: WebSocket) -> None:
    await ws_manager.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        ws_manager.disconnect(ws)


# Health Check
@app.get("/health", tags=["system"])
async def health() -> dict[str, str]:
    return {"status": "ok", "version": APP_VERSION}


# Include Routers
# Note: router prefixes are defined within the router files themselves
app.include_router(jobs_router)
app.include_router(applications_router)
app.include_router(auth_router)
app.include_router(user_router)
app.include_router(stats_router)
app.include_router(runs_router)
app.include_router(assist_router)

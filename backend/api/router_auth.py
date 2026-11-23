import asyncio
import json

from fastapi import APIRouter, Query

from core.auth_utils import build_gmail_flow
from core.resume_store import save_gmail_credentials

router = APIRouter(prefix="/auth", tags=["auth"])


@router.get("/gmail")
async def gmail_auth() -> dict[str, str]:
    flow = build_gmail_flow()
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent",
    )
    return {"auth_url": auth_url}


@router.get("/gmail/callback")
async def gmail_auth_callback(code: str = Query(...)) -> dict[str, str]:
    flow = build_gmail_flow()
    # fetch_token does a blocking HTTP call; keep it off the event loop.
    await asyncio.to_thread(flow.fetch_token, code=code)
    # Persist the token so the Gmail worker can use it.
    save_gmail_credentials(json.loads(flow.credentials.to_json()))
    return {
        "status": "success",
        "message": "Gmail connected. Credentials saved for the Gmail worker.",
    }

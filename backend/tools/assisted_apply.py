"""
Assisted apply — run on your Mac (not in Docker): `make assist`.

For jobs the bot can't submit alone because the site needs a sign-in. Click
"Assisted apply" on the Flagged page and this helper:

1. opens the job in a visible browser that keeps its own sign-ins
   (backend/data/browser_profile/, so you sign in to each site once);
2. clicks the posting's Apply button;
3. waits while you sign in yourself — it never types into a sign-in page;
4. fills your details and uploads the tailored resume on each form step;
5. stops before Submit: you review and click Submit (or Next) yourself;
6. when the site confirms, marks the job applied.

It talks to the API only (default http://localhost:8000).
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from agents.application_agent import detect_ats

logger = logging.getLogger("assisted_apply")

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROFILE_DIR = BACKEND_DIR / "data" / "browser_profile"
DOWNLOAD_DIR = BACKEND_DIR / "data" / "assist"
POLL_SECONDS = 2.0
TICK_SECONDS = 1.0
# How long to keep a job's window waiting for you (sign-in, review).
JOB_TIMEOUT_SECONDS = 30 * 60

# What the page looks like right now, read in one go.
_READ_PAGE_JS = """
() => {
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    const s = window.getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const label = (el) => [el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
                         el.getAttribute('autocomplete'), el.type].join(' ').toLowerCase();
  const fields = [...document.querySelectorAll('input, textarea, select')]
    .filter((el) => !['hidden', 'submit', 'button', 'checkbox', 'radio', 'search', 'file', 'password']
      .includes((el.type || '').toLowerCase()))
    .filter(visible)
    .map(label)
    .filter((l) => !/search|keyword|location|query/.test(l));
  const clickable = [...document.querySelectorAll('a, button, [role="button"], input[type="button"]')]
    .filter(visible)
    .map((el) => (el.innerText || el.value || el.getAttribute('aria-label') || '').trim())
    .filter((t) => t && t.length < 60);
  return {
    url: location.href,
    text: (document.body ? document.body.innerText : '').slice(0, 4000),
    fields,
    fileInputs: document.querySelectorAll('input[type="file"]').length,
    password: [...document.querySelectorAll('input[type="password"]')].some(visible),
    clickable,
  };
}
"""

_SIGN_IN_URL = re.compile(r"sign[-_]?in|log[-_]?in|/auth|oauth|/sso|/account|identity", re.I)
_SIGN_IN_TEXT = re.compile(r"\b(sign in|log in|create (an )?account|forgot (your )?password)\b", re.I)
APPLY_BUTTON = re.compile(
    r"^\s*(apply( now| for this (job|position|role)| to this job| online)?|easy apply|i'?m interested)\s*$",
    re.I,
)
_CONFIRMED = re.compile(
    r"application (has been |was )?(submitted|received|complete)|thank you for (applying|your application)"
    r"|we('ve| have) received your application|successfully (submitted|applied)",
    re.I,
)


def classify(state: dict[str, Any]) -> str:
    """
    "sign_in": a sign-in or create-account page (wait for the user);
    "done": the site confirms the application;
    "form": an application form step (fill it);
    "job_page": anything else, e.g. the posting with its Apply button.
    """
    text = str(state.get("text") or "")
    fields = list(state.get("fields") or [])
    has_file = bool(state.get("fileInputs"))
    if _CONFIRMED.search(text):
        return "done"
    if state.get("password"):
        return "sign_in"
    if not has_file and len(fields) <= 3 and (
        _SIGN_IN_URL.search(str(state.get("url") or "")) or _SIGN_IN_TEXT.search(text[:1500])
    ) and any("email" in f or "user" in f for f in fields):
        # Email-first sign-in pages ask for the password on the next step.
        return "sign_in"
    if has_file or len(fields) >= 2:
        return "form"
    return "job_page"


def step_key(state: dict[str, Any]) -> str:
    """Identifies a form step, so each step is filled once (not over your edits)."""
    url = re.sub(r"[?#].*$", "", str(state.get("url") or ""))
    return url + "|" + "|".join(sorted(state.get("fields") or [])) + f"|{state.get('fileInputs')}"


class Api:
    """The few API calls the helper makes."""

    def __init__(self, base_url: str) -> None:
        self.client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=30.0)

    async def next_item(self) -> dict[str, Any] | None:
        response = await self.client.get("/api/assist/next")
        response.raise_for_status()
        return response.json().get("item")

    async def profile(self) -> dict[str, Any]:
        response = await self.client.get("/api/user/profile")
        response.raise_for_status()
        return response.json() or {}

    async def resume(self, resume_version_id: str | None) -> str | None:
        if not resume_version_id:
            return None
        response = await self.client.get(f"/api/applications/resume/{resume_version_id}")
        if response.status_code != 200:
            return None
        match = re.search(r'filename="?([^";]+)"?', response.headers.get("content-disposition", ""))
        name = Path(match.group(1)).name if match else f"{resume_version_id}.docx"
        DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
        path = DOWNLOAD_DIR / name
        path.write_bytes(response.content)
        return str(path)

    async def progress(self, application_id: str, message: str, status: str = "info") -> None:
        try:
            await self.client.post(
                f"/api/assist/{application_id}/progress", json={"message": message, "status": status}
            )
        except Exception as exc:
            logger.warning("Couldn't report progress: %s", exc)


async def _read(page: Any) -> dict[str, Any] | None:
    try:
        return await page.evaluate(_READ_PAGE_JS)
    except Exception:
        return None  # navigating, or the tab closed


async def _click_apply(page: Any) -> bool:
    for selector in ("a", "button", '[role="button"]', 'input[type="button"]'):
        for element in await page.query_selector_all(selector):
            try:
                text = (await element.inner_text() if selector != 'input[type="button"]'
                        else await element.get_attribute("value")) or ""
                if APPLY_BUTTON.match(text) and await element.is_visible():
                    await element.click()
                    return True
            except Exception:
                continue
    return False


async def _fill_step(page: Any, profile: dict[str, Any], resume_path: str | None) -> list[str]:
    """Fill your details and upload the resume. Never clicks Submit or Next."""
    template = detect_ats(page.url)
    done = list(await template.fill_personal_info(page, profile))
    if resume_path and await template.upload_resume(page, resume_path):
        done.append("resume")
    done += await template.fill_custom_fields(page, profile)
    return done


async def assist_job(
    item: dict[str, Any],
    context: Any,
    api: Api,
    profile: dict[str, Any],
    say: Callable[[str], Awaitable[None]] | None = None,
    timeout: float = JOB_TIMEOUT_SECONDS,
    tick: float = TICK_SECONDS,
) -> str:
    """
    Walk one job's application with the user. Returns "applied", "closed"
    (the window was closed before a confirmation) or "timeout".
    """
    app_id = item["application_id"]
    told: set[str] = set()

    async def tell(key: str, message: str, status: str = "info") -> None:
        if key in told:
            return
        told.add(key)
        print(f"  {message}")
        await api.progress(app_id, message, status)
        if say:
            await say(message)

    resume_path = await api.resume(item.get("resume_version_id"))
    page = context.pages[0] if context.pages else await context.new_page()
    await page.goto(item["apply_url"], wait_until="domcontentloaded")
    await page.bring_to_front()
    await tell("opened", f"Opened {item['company_name']} — {item['role_title']}")

    filled_steps: set[str] = set()
    clicked: set[str] = set()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        open_pages = [p for p in context.pages if not p.is_closed()]
        if not open_pages:
            await tell("closed", "Window closed before the site confirmed. If you submitted, "
                       "click Mark Applied on the Flagged page.", "warning")
            return "closed"
        page = open_pages[-1]  # Apply often opens a new tab
        state = await _read(page)
        if state is None:
            await asyncio.sleep(tick)
            continue
        kind = classify(state)
        if kind == "done" and filled_steps:
            await tell("done", "The site confirmed the application. Marked applied.", "applied")
            return "applied"
        if kind == "sign_in":
            host = re.sub(r"^https?://([^/]+).*$", r"\1", state["url"])
            await tell(f"signin:{host}", f"Sign in on {host} in the browser window "
                       "(I don't type passwords). I'll continue after you sign in.")
        elif kind == "form":
            key = step_key(state)
            if key not in filled_steps:
                filled_steps.add(key)
                done = await _fill_step(page, profile, resume_path)
                await tell(
                    f"filled:{key}",
                    (f"Filled {', '.join(done)}" if done else "Nothing I could fill on this step")
                    + ". Check the form, answer any other questions, then click Next or Submit yourself.",
                )
        elif kind == "job_page" and state["url"] not in clicked:
            clicked.add(state["url"])
            if await _click_apply(page):
                await tell(f"apply:{state['url']}", "Clicked Apply on the posting.")
            else:
                await tell(f"noapply:{state['url']}", "Couldn't find an Apply button: click it yourself "
                           "and I'll take over on the form.")
        await asyncio.sleep(tick)
    await tell("timeout", f"Stopped waiting ({timeout / 60:.0f} minutes). Finish on the site, "
               "then Mark Applied.", "warning")
    return "timeout"


async def watch(api_url: str, headless: bool = False, once: bool = False) -> None:
    from playwright.async_api import async_playwright

    api = Api(api_url)
    print(f"Assisted apply helper: waiting for jobs from {api_url} (Flagged page → Assisted apply). "
          "Ctrl+C to stop.")
    async with async_playwright() as playwright:
        while True:
            try:
                item = await api.next_item()
            except Exception as exc:
                print(f"  API not reachable ({exc}); retrying…")
                await asyncio.sleep(5)
                continue
            if not item:
                await asyncio.sleep(POLL_SECONDS)
                continue
            print(f"\n→ {item['company_name']} — {item['role_title']}")
            PROFILE_DIR.mkdir(parents=True, exist_ok=True)
            context = await playwright.chromium.launch_persistent_context(
                str(PROFILE_DIR), headless=headless, viewport=None
            )
            try:
                outcome = await assist_job(item, context, api, await api.profile())
                print(f"  Done: {outcome}")
            except Exception as exc:
                logger.exception("Assisted apply failed")
                await api.progress(item["application_id"], f"Stopped: {exc}", "failed")
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
            if once:
                return


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://localhost:8000", help="AutoApply API URL")
    parser.add_argument("--once", action="store_true", help="Handle one job, then exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    try:
        asyncio.run(watch(args.api, once=args.once))
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

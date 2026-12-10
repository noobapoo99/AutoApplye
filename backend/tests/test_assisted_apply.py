"""Assisted apply against a fake job site, in a real (headless) browser."""
import asyncio
import threading
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer

import pytest

from tools.assisted_apply import assist_job, classify, step_key

PAGES = {
    "/job": """<h1>Backend Engineer</h1><p>Build things.</p>
        <input type="search" name="q" placeholder="Search jobs">
        <a href="/en/applications">My applications</a>
        <button onclick="location.href='/signin'">Apply now</button>""",
    "/signin": """<h2>Sign in</h2><form action="/apply" method="get">
        <input type="email" name="email" id="email"><input type="password" name="pw" id="pw">
        <button type="submit" id="login">Sign in</button></form>""",
    "/apply": """<h2>Your application</h2><form action="/thanks" method="get">
        <input name="full_name" id="full_name"><input type="email" name="email" id="email">
        <input type="tel" name="phone" id="phone"><input type="file" name="resume" id="resume">
        <button type="submit" id="submit">Submit application</button></form>""",
    "/thanks": "<h2>Thank you for applying!</h2><p>Your application has been submitted.</p>",
}


class Site(BaseHTTPRequestHandler):
    hits: list[str] = []

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        Site.hits.append(self.path)
        body = PAGES.get(path, "<p>not found</p>").encode()
        self.send_response(200 if path in PAGES else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>" + body + b"</body></html>")

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    # Not HTTPServer: its hostname lookup (getfqdn) can take ~35s on a Mac.
    server = ThreadingTCPServer(("127.0.0.1", 0), Site)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Site.hits = []
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class FakeApi:
    def __init__(self, resume_path):
        self.events = []
        self.resume_path = resume_path

    async def resume(self, _id):
        return self.resume_path

    async def progress(self, app_id, message, status="info"):
        self.events.append((status, message))


def test_classify():
    assert classify({"password": True, "fields": ["email"]}) == "sign_in"
    assert classify({"url": "https://x/signin", "fields": ["email email"], "text": ""}) == "sign_in"
    assert classify({"fields": ["full_name", "email"], "fileInputs": 1, "text": ""}) == "form"
    assert classify({"fields": [], "text": "Apply now"}) == "job_page"
    assert classify({"fields": [], "text": "Your application has been submitted"}) == "done"
    a = {"url": "https://x/apply?step=1", "fields": ["a", "b"], "fileInputs": 1}
    assert step_key(a) == step_key({**a, "url": "https://x/apply?step=2"})


@pytest.mark.asyncio
async def test_walks_the_application_with_the_user(site, tmp_path):
    from playwright.async_api import async_playwright

    resume = tmp_path / "Resume.docx"
    resume.write_bytes(b"resume")
    api = FakeApi(str(resume))
    profile = {"full_name": "Test Person", "email": "test@example.com", "phone": "5550100"}
    item = {"application_id": "a1", "company_name": "Acme", "role_title": "Dev",
            "apply_url": f"{site}/job", "resume_version_id": "v1"}

    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True)

        async def user():
            """Plays the person: signs in when asked, submits after the bot filled the form."""
            signed_in = submitted = False
            for _ in range(200):
                await asyncio.sleep(0.1)
                page = context.pages[-1]
                messages = " ".join(m for _, m in api.events)
                if not signed_in and "Sign in on" in messages:
                    # The bot must not have typed into the sign-in form.
                    assert await page.input_value("#email") == ""
                    await page.fill("#email", "test@example.com")
                    await page.fill("#pw", "test-password")
                    await page.click("#login")
                    signed_in = True
                elif signed_in and not submitted and "Filled" in messages:
                    assert await page.input_value("#full_name") == "Test Person"
                    assert not any(h.startswith("/thanks") for h in Site.hits)  # bot never submitted
                    await page.click("#submit")
                    submitted = True
                elif submitted:
                    return

        user_task = asyncio.create_task(user())
        outcome = await assist_job(item, context, api, profile, timeout=30, tick=0.2)
        await user_task
        await context.close()

    assert outcome == "applied"
    statuses = [s for s, _ in api.events]
    assert statuses[-1] == "applied"
    messages = " ".join(m for _, m in api.events)
    assert "Clicked Apply" in messages
    assert "Filled" in messages and "resume" in messages
    assert not any("/en/applications" in h for h in Site.hits)  # menu link not followed


@pytest.mark.asyncio
async def test_closing_the_window_is_reported(site, tmp_path):
    from playwright.async_api import async_playwright

    api = FakeApi(None)
    item = {"application_id": "a1", "company_name": "Acme", "role_title": "Dev",
            "apply_url": f"{site}/signin", "resume_version_id": None}
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(str(tmp_path / "profile"), headless=True)

        async def close_soon():
            await asyncio.sleep(1.0)
            for page in context.pages:
                await page.close()

        closer = asyncio.create_task(close_soon())
        outcome = await assist_job(item, context, api, {}, timeout=20, tick=0.2)
        await closer
        await context.close()
    assert outcome == "closed"
    assert api.events[-1][0] == "warning"

"""Search uses SerpAPI's Google Jobs engine; API keys never reach logs or stored errors."""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from core.listings import job_key, parse_google_job, parse_google_jobs
from core.redaction import RedactSecretsFilter, redact

KEY = "test-not-a-real-key-0123456789abcdef"

JOB = {
    "title": "Software Engineer II",
    "company_name": "Stripe",
    "location": "Dublin, Ireland",
    "via": "LinkedIn",
    "description": "Build payment APIs. " * 40,
    "detected_extensions": {"posted_at": "3 days ago", "schedule_type": "Full-time", "salary": "€90K–€120K"},
    "apply_options": [
        {"title": "LinkedIn", "link": "https://www.linkedin.com/jobs/view/123"},
        {"title": "Stripe", "link": "https://stripe.com/jobs/123"},
    ],
    "share_link": "https://www.google.com/search?ibp=htl;jobs#x",
}


def test_parse_google_job():
    listing = parse_google_job(JOB, rank=1)
    assert listing["url"] == "https://www.linkedin.com/jobs/view/123"  # first apply option
    assert (listing["role_title"], listing["company_name"], listing["location"]) == (
        "Software Engineer II", "Stripe", "Dublin, Ireland",
    )
    assert listing["snippet"].startswith("Experience not stated · Full-time · Posted 3 days ago · €90K–€120K · via LinkedIn — Build payment")
    assert len(listing["snippet"]) < 520
    assert listing["url_key"] == job_key("software engineer ii", "STRIPE", "Dublin,  Ireland")


def test_parse_google_jobs_skips_unusable_and_dedupes():
    no_link = {**JOB, "apply_options": [], "share_link": None}
    same_posting_other_board = {**JOB, "apply_options": [{"link": "https://indeed.com/1"}]}
    other = {**JOB, "title": "Staff Engineer"}
    listings = parse_google_jobs([no_link, JOB, same_posting_other_board, other, "junk"], limit=10)
    assert [item["role_title"] for item in listings] == ["Software Engineer II", "Staff Engineer"]
    assert [item["rank"] for item in listings] == [1, 2]


def test_share_link_used_when_no_apply_options():
    listing = parse_google_job({**JOB, "apply_options": None}, rank=1)
    assert listing["url"] == JOB["share_link"]


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


def fake_client(pages, calls):
    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def get(self, url, params=None):
            calls.append(dict(params))
            return FakeResponse(pages[len(calls) - 1])

    return Client


@pytest.fixture
def scout(monkeypatch):
    from agents import scout_agent

    monkeypatch.setattr(scout_agent, "cache_get", AsyncMock(return_value=None))
    monkeypatch.setattr(scout_agent, "cache_set", AsyncMock())
    return scout_agent


def jobs(n, start=0):
    return [{**JOB, "title": f"Engineer {i}"} for i in range(start, start + n)]


@pytest.mark.asyncio
async def test_search_pages_through_google_jobs(scout, monkeypatch):
    calls = []
    pages = [
        {"jobs_results": jobs(10), "serpapi_pagination": {"next_page_token": "p2"}},
        {"jobs_results": jobs(10, 10), "serpapi_pagination": {"next_page_token": "p3"}},
    ]
    monkeypatch.setattr(scout, "httpx", SimpleNamespace(AsyncClient=fake_client(pages, calls)))
    listings = await scout.JDScoutAgent(llm=object(), scorer=object())._search_listings("python", 15)

    assert len(listings) == 15
    assert [c["engine"] for c in calls] == ["google_jobs", "google_jobs"]  # 2 pages = 2 credits
    assert calls[0]["q"] == "python" and "next_page_token" not in calls[0]
    assert calls[1]["next_page_token"] == "p2"


@pytest.mark.asyncio
async def test_no_results_is_empty_not_an_error(scout, monkeypatch):
    calls = []
    pages = [{"error": "Google hasn't returned any results for this query."}]
    monkeypatch.setattr(scout, "httpx", SimpleNamespace(AsyncClient=fake_client(pages, calls)))
    assert await scout.JDScoutAgent(llm=object(), scorer=object())._search_listings("zzz", 10) == []


@pytest.mark.asyncio
async def test_other_serpapi_errors_raise(scout, monkeypatch):
    pages = [{"error": "Invalid API key."}]
    monkeypatch.setattr(scout, "httpx", SimpleNamespace(AsyncClient=fake_client(pages, [])))
    agent = scout.JDScoutAgent(llm=object(), scorer=object())
    unretried = scout.JDScoutAgent._search_listings.__wrapped__  # skip the backoff decorator
    with pytest.raises(RuntimeError, match="Invalid API key"):
        await unretried(agent, "x", 10)


def test_redact_hides_keys_in_urls():
    url = f"https://serpapi.com/search.json?engine=google_jobs&q=x&api_key={KEY}&hl=en"
    assert KEY not in redact(url) and "api_key=REDACTED&hl=en" in redact(url)
    assert redact(f"token={KEY}") == "token=REDACTED"
    assert redact("nothing secret here") == "nothing secret here"


def test_log_filter_redacts_message_and_traceback():
    record_filter = RedactSecretsFilter()
    try:
        request = httpx.Request("GET", f"https://serpapi.com/search.json?api_key={KEY}")
        raise httpx.HTTPStatusError(f"Client error for url '{request.url}'", request=request, response=None)
    except httpx.HTTPStatusError:
        import sys

        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "Search failed for %s", (request.url,), sys.exc_info())
    record_filter.filter(record)
    assert KEY not in record.getMessage() and "api_key=REDACTED" in record.getMessage()
    assert "Traceback" in record.getMessage()


def test_http_request_logging_is_quiet():
    from core.redaction import configure_logging_redaction

    configure_logging_redaction()
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


@pytest.mark.asyncio
async def test_stored_run_errors_are_redacted(monkeypatch):
    from core import tracking

    saved = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        def add(self, row):
            saved.append(row)

        async def commit(self):
            pass

    tracking.set_session_factory(lambda: Session())
    monkeypatch.setattr("core.websocket.ws_manager.publish_event", AsyncMock())
    try:
        try:
            raise RuntimeError(f"Client error for url 'https://serpapi.com/search.json?api_key={KEY}'")
        except RuntimeError as exc:
            await tracking.record_event(
                "search", "failed", message=f"Search failed: api_key={KEY}", error=exc,
                data={"url": f"https://x?api_key={KEY}"},
            )
    finally:
        tracking.set_session_factory(None)

    row = saved[0]
    for text in (row.message, row.error, row.traceback, str(row.data)):
        assert KEY not in text


def test_google_jobs_query_handles_places_and_remote():
    from agents.scout_agent import google_jobs_query

    assert google_jobs_query("sde 1", None) == ("sde 1", None)
    assert google_jobs_query("sde 1", " Bengaluru, India ") == ("sde 1", "Bengaluru, India")
    assert google_jobs_query("sde 1", "Remote") == ("sde 1 remote", None)
    assert google_jobs_query("sde 1", "work from home") == ("sde 1 remote", None)


@pytest.mark.asyncio
async def test_location_is_sent_and_cached_separately(scout, monkeypatch):
    calls = []
    pages = [{"jobs_results": jobs(3)}, {"jobs_results": jobs(3)}]
    monkeypatch.setattr(scout, "httpx", SimpleNamespace(AsyncClient=fake_client(pages, calls)))
    agent = scout.JDScoutAgent(llm=object(), scorer=object())
    await agent._search_listings("sde 1", 10, "Bengaluru, India")
    await agent._search_listings("sde 1", 10, None)

    assert calls[0]["location"] == "Bengaluru, India" and "location" not in calls[1]
    keys = [c.args[0] for c in scout.cache_get.await_args_list]
    assert keys[0] != keys[1]  # a located search never reuses an unlocated cache entry


@pytest.mark.asyncio
async def test_serpapi_rejection_reason_is_surfaced(scout, monkeypatch):
    from core.run_summary import hint_for

    pages = [FakeResponse({"error": "Unsupported `Atlantis` location - location parameter."}, 400).payload]

    class Client:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def get(self, url, params=None):
            return FakeResponse(pages[0], status_code=400)

    monkeypatch.setattr(scout, "httpx", SimpleNamespace(AsyncClient=Client))
    agent = scout.JDScoutAgent(llm=object(), scorer=object())
    with pytest.raises(RuntimeError) as info:
        await scout.JDScoutAgent._search_listings.__wrapped__(agent, "x", 10, "Atlantis")
    assert "Unsupported `Atlantis` location" in str(info.value)
    assert "doesn't recognise that location" in hint_for(str(info.value))


def test_search_request_location_is_optional_and_trimmed():
    from api.schemas import SearchJobsRequest

    assert SearchJobsRequest(query="x").location is None
    assert SearchJobsRequest(query="x", location="   ").location is None
    assert SearchJobsRequest(query="x", location=" Pune ").location == "Pune"

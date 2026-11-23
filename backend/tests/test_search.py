from datetime import UTC, datetime

import pytest

from core.listings import parse_listing, parse_listings, parse_title, url_key
from core.run_summary import run_summary
from core.tracking import StageTracker

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("title", "role", "company", "location"),
    [
        ("Stripe hiring Backend Engineer, Payments in Dublin, Ireland | LinkedIn",
         "Backend Engineer, Payments", "Stripe", "Dublin, Ireland"),
        ("Senior Python Developer - Acme Corp - London, England | LinkedIn",
         "Senior Python Developer", "Acme Corp", "London, England"),
        ("Platform Engineer - Notion | LinkedIn", "Platform Engineer", "Notion", None),
        ("Acme hiring Data Engineer", "Data Engineer", "Acme", None),
        ("Software Engineer", "Software Engineer", None, None),
    ],
)
def test_parse_title(title, role, company, location):
    assert parse_title(title) == {"role_title": role, "company_name": company, "location": location}


def test_url_key_ignores_slug_subdomain_and_tracking():
    a = url_key("https://www.linkedin.com/jobs/view/senior-dev-at-acme-3812345678?trk=abc&refId=1")
    b = url_key("https://uk.linkedin.com/jobs/view/3812345678/")
    assert a == b == "linkedin:3812345678"


def test_parse_listing_rejects_search_pages_and_non_linkedin():
    assert parse_listing({"link": "https://www.linkedin.com/jobs/python-jobs", "title": "2,000 jobs"}, 1) is None
    assert parse_listing({"link": "https://example.com/jobs/view/3812345678", "title": "x"}, 1) is None
    listing = parse_listing(
        {"link": "https://www.linkedin.com/jobs/view/3812345678", "title": "Acme hiring Dev in Paris | LinkedIn",
         "snippet": "  Build   things.  "},
        rank=3,
    )
    assert listing["company_name"] == "Acme" and listing["location"] == "Paris"
    assert listing["snippet"] == "Build things." and listing["rank"] == 3


def test_parse_listings_dedupes_and_limits():
    results = [
        {"link": f"https://www.linkedin.com/jobs/view/{n}", "title": f"Role {n} - Co"} for n in range(1000000, 1000006)
    ]
    results.insert(1, {"link": "https://uk.linkedin.com/jobs/view/1000000?x=1", "title": "dup"})
    listings = parse_listings({"organic_results": results}, limit=4)
    assert [item["url_key"] for item in listings] == [f"linkedin:{n}" for n in range(1000000, 1000004)]
    assert [item["rank"] for item in listings] == [1, 2, 3, 4]


def test_run_awaiting_pick_when_listings_unreviewed():
    events = [
        {"id": "1", "stage": "search", "status": "started", "created_at": NOW, "job_id": None},
        {"id": "2", "stage": "search", "status": "succeeded", "created_at": NOW, "job_id": None},
    ]
    run = {"id": "r", "kind": "search", "query": "q", "created_at": NOW}
    assert run_summary(run, events, NOW, result_counts={"new": 3})["status"] == "awaiting"
    assert run_summary(run, events, NOW, result_counts={"dismissed": 3})["status"] == "done"


@pytest.mark.parametrize(
    ("counts", "status", "fragment"),
    [
        ({"new": 4}, "succeeded", "Found 4 listings — pick which to start"),
        ({"new": 1, "already_started": 1, "hidden_dismissed": 2},
         "succeeded", "2 you dismissed before are hidden"),
        ({"already_started": 2}, "warning", "nothing new to review"),
        ({}, "warning", "No job listings found"),
    ],
)
def test_scout_summary_messages(counts, status, fragment):
    from agents.scout_agent import JDScoutAgent

    found = sum(counts.values())
    result = {"listings": [{}] * found, "query": "python", **counts}
    tracker = StageTracker()
    JDScoutAgent(llm=object(), scorer=object()).summarize(result, tracker)
    assert tracker.status == status and fragment in tracker.message

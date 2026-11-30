"""Experience requirement: read from postings, filter searches by a min–max range."""
import pytest
from pydantic import ValidationError

from core.listings import experience_label, parse_experience, parse_google_job, within_experience
from core.tracking import StageTracker


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("3+ years of experience in Python", (3, None)),
        ("2-5 years experience", (2, 5)),
        ("Experience: 3 to 6 years of hands-on development", (3, 6)),
        ("Senior Engineer (8–12 yrs exp)", (8, 12)),
        ("Minimum 4 years", (4, None)),
        ("at least five years of professional experience", (5, None)),
        # Several requirements: the strictest minimum wins.
        ("1+ years Java experience; 6+ years of industry experience", (6, None)),
        ("Freshers welcome", (0, None)),
        ("Entry-level role, new grads encouraged", (0, None)),
        ("0-1 years of experience", (0, 1)),
        # Years that aren't an experience requirement.
        ("Company founded 20 years ago, 2 years warranty", None),
        ("We have 10,000 customers in 40 countries", None),
        ("", None),
    ],
)
def test_parse_experience(text, expected):
    assert parse_experience(text) == expected


def test_labels():
    assert experience_label((3, None)) == "3+ yrs exp"
    assert experience_label((2, 5)) == "2–5 yrs exp"
    assert experience_label((0, None)) == "Entry level"
    assert experience_label(None) == "Experience not stated"


@pytest.mark.parametrize(
    ("experience", "low", "high", "kept"),
    [
        ((3, None), 2, 5, True),
        ((2, 5), 2, 5, True),
        ((7, None), 2, 5, False),
        ((1, None), 2, 5, False),
        ((1, None), None, 2, True),
        ((4, None), 3, None, True),
        (None, 2, 5, True),  # not stated: always kept
        ((9, None), None, None, True),  # no filter
    ],
)
def test_within_experience(experience, low, high, kept):
    assert within_experience(experience, low, high) is kept


def test_google_job_reads_experience_from_highlights_and_labels_snippet():
    job = {
        "title": "Backend Engineer",
        "company_name": "Acme",
        "location": "Pune",
        "description": "Great team.",
        "job_highlights": [{"title": "Qualifications", "items": ["4+ years of backend experience", "Go"]}],
        "apply_options": [{"link": "https://acme.com/jobs/1"}],
    }
    listing = parse_google_job(job, rank=1)
    assert listing["experience"] == (4, None)
    assert listing["snippet"].startswith("4+ yrs exp")


@pytest.mark.asyncio
async def test_search_filters_by_experience_and_reranks(monkeypatch):
    from agents import scout_agent

    listings = [
        {"url": f"u{i}", "url_key": f"k{i}", "title": t, "role_title": t, "rank": i + 1, "experience": exp}
        for i, (t, exp) in enumerate([("A", (7, None)), ("B", (3, None)), ("C", None), ("D", (1, None))])
    ]

    async def fake_search(self, query, limit, location=None):
        return [dict(item) for item in listings]

    monkeypatch.setattr(scout_agent.JDScoutAgent, "_search_listings", fake_search)
    agent = scout_agent.JDScoutAgent(search_query="x", llm=object(), scorer=object())
    result = await agent.process({"search_query": "x", "min_experience": 2, "max_experience": 5})

    assert [item["title"] for item in result["listings"]] == ["B", "C"]
    assert [item["rank"] for item in result["listings"]] == [1, 2]
    assert result["hidden_experience"] == 2 and result["experience_range"] == "2–5 yrs"

    tracker = StageTracker()
    agent.summarize({**result, "new": 2}, tracker)
    assert tracker.message == "Found 4 listings (2 hidden: experience outside 2–5 yrs) — pick which to start"


def test_request_validates_experience_range():
    from api.schemas import SearchJobsRequest

    assert SearchJobsRequest(query="x", min_experience=2, max_experience=5).max_experience == 5
    assert SearchJobsRequest(query="x", min_experience=3).max_experience is None
    with pytest.raises(ValidationError):
        SearchJobsRequest(query="x", min_experience=6, max_experience=2)
    with pytest.raises(ValidationError):
        SearchJobsRequest(query="x", min_experience=-1)


def test_title_years_win_over_description():
    from core.listings import parse_title_experience

    assert parse_title_experience("Software Engineer | Java/Golang/Python | 2 to 4 years |") == (2, 4)
    assert parse_title_experience("Leader, Software Engineering | 7+ years") == (7, None)
    assert parse_title_experience("Backend Engineer") is None
    job = {
        "title": "Software Engineer | 2 to 4 years",
        "description": "Nice to have: 5+ years of distributed systems experience.",
        "apply_options": [{"link": "https://example.com/1"}],
    }
    assert parse_google_job(job, rank=1)["experience"] == (2, 4)

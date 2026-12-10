"""Picking the posting's apply link (Amazon's "My applications" is not one)."""
import pytest

from agents.scrape_agent import score_apply_link


def test_menu_links_are_not_apply_links():
    assert score_apply_link("My applications", "", "/en-us/jobs/applications") == 0
    assert score_apply_link("Sign in to apply", "", "/login") == 0
    assert score_apply_link("Saved jobs", "", "/saved") == 0


def test_real_apply_links_score():
    assert score_apply_link("Apply now", "", "https://boards.greenhouse.io/x/jobs/1") > 0
    assert score_apply_link("", "Apply for this job", "/jobs/1") > 0
    assert score_apply_link("Easy Apply", "", "/a") > score_apply_link("Apply", "", "/a")
    assert score_apply_link("Continue", "", "/jobs/123/apply") > 0


def test_non_links_ignored():
    assert score_apply_link("Apply now", "", "") == 0
    assert score_apply_link("Apply now", "", "#") == 0
    assert score_apply_link("Apply now", "", "javascript:void(0)") == 0


@pytest.mark.asyncio
async def test_no_apply_link_is_explained_and_points_to_job_page():
    from agents.application_agent import NO_APPLY_LINK_REASON, ApplicationAgent

    agent = ApplicationAgent.__new__(ApplicationAgent)
    payload = {
        "job_id": "j1", "company_name": "Acme", "role_title": "Dev",
        "source_url": "https://jobs.example.com/1", "resume_path": "/tmp/r.docx",
    }
    assert agent.validate_input(payload)
    result = await agent.process(payload)
    assert result["success"] is False
    assert result["error"] == NO_APPLY_LINK_REASON
    assert result["apply_url"] == "https://jobs.example.com/1"

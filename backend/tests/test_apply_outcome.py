"""When an application isn't submitted, say why and hand it to a person."""
from unittest.mock import AsyncMock

import pytest

from agents.application_agent import ApplicationAgent, describe_apply_outcome
from db.models import ApplicationStatus

WORKDAY_GATE = {
    "ats_type": "workday", "form_inputs_found": 0, "filled_fields": [], "custom_fields_filled": [],
    "resume_uploaded": False, "submitted": False,
    "page_text_excerpt": "Skip to main content\nSign In\nStart Your Application\nAutofill with Resume\nApply Manually",
}


def test_login_wall_is_named():
    reason = describe_apply_outcome(WORKDAY_GATE)
    assert reason.startswith("Workday asks you to sign in or create an account")


def test_other_outcomes_are_named():
    assert "No application form" in describe_apply_outcome({**WORKDAY_GATE, "page_text_excerpt": "Loading"})
    partial = {**WORKDAY_GATE, "form_inputs_found": 5, "filled_fields": ["email", "phone"], "resume_uploaded": True}
    assert describe_apply_outcome(partial).startswith("Filled 2 field(s) and uploaded the resume but found no submit")
    assert "no confirmation" in describe_apply_outcome({**partial, "submitted": True})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("Workday asks you to sign in", ApplicationStatus.flagged_human),
        ("rate_limited", ApplicationStatus.applying),
        (None, ApplicationStatus.applied),
    ],
)
async def test_unsubmitted_applications_go_to_flagged(monkeypatch, error, expected):
    update = AsyncMock()
    monkeypatch.setattr("db.persistence.update_application_status", update)
    agent = ApplicationAgent.__new__(ApplicationAgent)
    await agent.emit_result(
        {"job_id": "j1", "success": error is None, "error": error, "form_fill_result": WORKDAY_GATE,
         "applied_at": None},
        {},
    )
    (job_id, status), kwargs = update.call_args
    assert status == expected
    if expected == ApplicationStatus.flagged_human:
        assert kwargs["flagged_reason"] == f"Not applied: {error}"
    else:
        assert kwargs["flagged_reason"] is None


def test_sign_in_page_is_named_with_its_host():
    reason = describe_apply_outcome({
        "login_required": True, "form_inputs_found": 3,
        "final_url": "https://career4.successfactors.com/careers?company=x",
    })
    assert reason.startswith("The apply link leads to a sign-in page (career4.successfactors.com)")


@pytest.mark.asyncio
async def test_never_types_into_a_login_form():
    from agents.application_agent import BaseApplicationTemplate

    class LoginPage:
        url = "https://career4.successfactors.com/careers"

        async def query_selector_all(self, _sel):
            return [object()] * 3

        async def query_selector(self, sel):
            return object() if "password" in sel else None

        async def evaluate(self, _js):
            return "Already have an account? Email Address Password Sign In"

        async def fill(self, *a, **k):
            raise AssertionError("typed into a login form")

        async def click(self, *a, **k):
            raise AssertionError("clicked on a login form")

    result = await BaseApplicationTemplate().execute(LoginPage(), {"email": "a@example.com"}, "/r.docx")
    assert result["login_required"] and result["filled_fields"] == [] and not result["submitted"]

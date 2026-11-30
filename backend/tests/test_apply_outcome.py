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

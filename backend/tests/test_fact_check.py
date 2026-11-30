"""The fact check judges what a stage produced, in one call, and never turns its own failure into a 0."""
import json
from unittest.mock import AsyncMock

import pytest

from core.llm import HallucinationScorer

KEYS = [k for k, _ in HallucinationScorer.CRITERIA]


class FakeLLM:
    def __init__(self, response):
        self.response = response
        self.prompts = []

    async def complete(self, prompt, system=None, use_cache=True, model=None):
        self.prompts.append(prompt)
        self.model = model
        return self.response


def _verdicts(failed=()):
    return json.dumps({k: {"verdict": "FAIL" if k in failed else "PASS", "reason": "r"} for k in KEYS})


@pytest.mark.asyncio
async def test_one_call_judges_every_criterion():
    llm = FakeLLM(f"```json\n{_verdicts(failed=['skills_grounded'])}\n```")
    result = await HallucinationScorer(llm).score({"job_id": "j"}, {"job_id": "j"})
    assert len(llm.prompts) == 1
    assert llm.model == "openai/gpt-oss-120b"  # the steadier judge
    assert result["score"] == 5 and result["max_score"] == 6
    assert result["breakdown"]["skills_grounded"]["passed"] is False


@pytest.mark.asyncio
async def test_check_sees_what_the_stage_produced_not_the_passed_through_posting():
    posting = "x" * 10_000
    llm = FakeLLM(_verdicts())
    source = {"job_id": "j", "jd_text": posting, "company_name": "Acme"}
    output = {**source, "edited_sections": {"Skills": "Python, SQL"}}
    await HallucinationScorer(llm).score(output, source)
    generated = llm.prompts[0].split("Generated output:\n", 1)[1]
    assert "edited_sections" in generated and "Python, SQL" in generated
    assert "xxxxxxxx" not in generated  # the posting isn't repeated as "output"
    assert "not applicable" in llm.prompts[0]


@pytest.mark.asyncio
async def test_missing_verdicts_fail_and_garbage_raises():
    partial = await HallucinationScorer(FakeLLM('{"company_name_match": {"verdict": "PASS"}}')).score({}, {})
    assert partial["score"] == 1 and partial["breakdown"]["role_title_match"]["reason"] == "No verdict returned."
    with pytest.raises(ValueError):
        await HallucinationScorer(FakeLLM("PASS looks fine")).score({}, {})


@pytest.mark.asyncio
async def test_a_check_that_cannot_run_is_unavailable_not_zero(monkeypatch):
    from agents.base import BaseAgent
    from core import tracking
    from core.websocket import ws_manager

    class Agent(BaseAgent):
        agent_name = "probe"
        stage = "research"

        def validate_input(self, payload):
            return True

        async def process(self, payload):
            return {"job_id": "j1"}

        async def emit_result(self, result, payload):
            self.emitted = result

    class BrokenScorer:
        async def score(self, output, source):
            raise ConnectionError("All connection attempts failed")

    monkeypatch.setattr(tracking, "record_event", AsyncMock(return_value="e"))
    monkeypatch.setattr(ws_manager, "publish_event", AsyncMock())
    agent = Agent(llm=object(), scorer=BrokenScorer())
    await agent.run({"job_id": "j1", "run_id": "r1"})
    check = agent.emitted["hallucination_check"]
    assert check["unavailable"] and check["score"] is None and check["passed"]
    assert "needs_human_review" not in agent.emitted


@pytest.mark.asyncio
async def test_candidate_resume_leads_the_source():
    llm = FakeLLM(_verdicts())
    source = {"job_id": "j", "jd_text": "y" * 10_000}
    await HallucinationScorer(llm).score({**source, "resume_text": "Jane Doe Python"}, source)
    src = llm.prompts[0].split("Source data:\n", 1)[1]
    assert src.startswith('{"candidate_resume": "Jane Doe Python"')

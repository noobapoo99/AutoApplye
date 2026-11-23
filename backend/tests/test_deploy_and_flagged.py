from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
WORKER_COMMAND = "python -m workers.worker"  # module form: `python workers/worker.py` can't import `core`


def expected_worker_types() -> set[str]:
    import workers.worker as worker

    return set(worker.QUEUE_MAP) | {"gmail"}


def _env(entries) -> dict[str, str]:
    if isinstance(entries, dict):
        return {k: str(v) for k, v in entries.items()}
    out = {}
    for item in entries or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            out[key] = value
        elif isinstance(item, dict):
            out[item.get("name") or item.get("key")] = str(item.get("value"))
    return out


def test_docker_compose_runs_every_worker():
    services = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    workers = {
        _env(s.get("environment"))["WORKER_TYPE"]: s
        for s in services.values()
        if "WORKER_TYPE" in _env(s.get("environment"))
    }
    assert set(workers) == expected_worker_types()
    assert all(s["command"] == WORKER_COMMAND for s in workers.values())


def test_render_runs_every_worker_with_the_module_command():
    services = yaml.safe_load((REPO / "render.yaml").read_text())["services"]
    workers = {_env(s["envVars"])["WORKER_TYPE"]: s for s in services if s["type"] == "worker"}
    assert set(workers) == expected_worker_types()
    for worker_type, service in workers.items():
        assert service["startCommand"].split("#")[0].strip() == WORKER_COMMAND, worker_type
    # Scraping and applying drive a browser.
    for worker_type in ("scrape", "application"):
        assert "playwright install chromium" in workers[worker_type]["buildCommand"]


def test_k8s_workers_override_the_api_command():
    docs = yaml.safe_load_all((REPO / "infra/k8s/worker-deployment.yaml").read_text())
    workers = {}
    for doc in docs:
        if doc["kind"] != "Deployment":
            continue
        container = doc["spec"]["template"]["spec"]["containers"][0]
        workers[_env(container["env"])["WORKER_TYPE"]] = container
    assert set(workers) == expected_worker_types()
    assert all(" ".join(c.get("command", [])) == WORKER_COMMAND for c in workers.values())


@pytest.fixture
def resume(monkeypatch):
    from agents import resume_agent

    published = []

    async def publish(queue, payload, routing_key):
        published.append(queue)

    monkeypatch.setattr(resume_agent.queue_manager, "publish", publish)
    monkeypatch.setattr("db.persistence.upsert_resume_version", AsyncMock(return_value="v1"))
    monkeypatch.setattr("db.persistence.upsert_application", AsyncMock())
    return resume_agent.ResumeEditorAgent(llm=object(), scorer=object()), published


@pytest.mark.asyncio
async def test_flagged_job_is_saved_not_queued(resume):
    agent, published = resume
    await agent.emit_result({"job_id": "j1", "needs_human_review": True}, {})
    assert published == []  # nothing reads jd.flagged; the Flagged page reads the DB


@pytest.mark.asyncio
async def test_flagged_job_that_cannot_be_saved_fails_the_stage(resume, monkeypatch):
    agent, published = resume
    monkeypatch.setattr("db.persistence.upsert_application", AsyncMock(side_effect=ConnectionError("db down")))
    with pytest.raises(RuntimeError, match="flagged job"):
        await agent.emit_result({"job_id": "j1", "needs_human_review": True}, {})


@pytest.mark.asyncio
async def test_good_match_goes_to_apply(resume):
    agent, published = resume
    await agent.emit_result({"job_id": "j1", "needs_human_review": False}, {})
    assert published == ["jd.ready"]

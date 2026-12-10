"""A stopped Ollama costs no waiting, and before/after match scores use one method."""
import time

import httpx
import pytest

from core import llm
from core.llm import LLMClient, is_permanent_error


def test_refused_connection_is_not_retried():
    assert is_permanent_error(httpx.ConnectError("All connection attempts failed"))


@pytest.mark.asyncio
async def test_down_ollama_falls_back_at_once_and_is_remembered(monkeypatch):
    probes = []

    class RefusingClient:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url):
            probes.append(url)
            raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(httpx, "AsyncClient", RefusingClient)
    client = LLMClient()

    async def never(*a, **k):
        raise AssertionError("embed called while Ollama is down")

    monkeypatch.setattr(client._ollama, "embed", never)
    start = time.monotonic()
    vectors, method = await client.embed_many(["resume text", "job text"])
    await client.embed("another")
    assert method == "rough" and len(vectors) == 2
    assert time.monotonic() - start < 1 and len(probes) == 1  # probed once, then remembered


@pytest.mark.asyncio
async def test_ollama_vectors_when_running(monkeypatch):
    client = LLMClient()

    async def up():
        return True

    async def embed(text):
        return [1.0, 0.0]

    monkeypatch.setattr(client._ollama, "available", up)
    monkeypatch.setattr(client._ollama, "embed", embed)
    vectors, method = await client.embed_many(["a", "b"])
    assert method == "ollama" and vectors == [[1.0, 0.0], [1.0, 0.0]]
    # Asked for rough (as the "before" score was), it stays rough even if Ollama is up.
    _, method = await client.embed_many(["c"], method="rough")
    assert method == "rough"


@pytest.mark.asyncio
async def test_after_score_uses_the_before_method(monkeypatch):
    from agents.resume_agent import ResumeEditorAgent

    calls = []

    class FakeLLM:
        async def embed_many(self, texts, method=None):
            calls.append(method)
            return [[1.0] for _ in texts], method or "rough"

    agent = ResumeEditorAgent(llm=FakeLLM(), scorer=object())
    _, method = await agent._embed_same_way(["resume", "jd"])
    await agent._embed_same_way(["edited"], method)
    assert calls == [None, "rough"]


def test_rough_scores_are_labelled():
    from agents.resume_agent import ResumeEditorAgent

    class Tracker:
        def succeed(self, message, **kw):
            self.message = message

    tracker = Tracker()
    ResumeEditorAgent.__new__(ResumeEditorAgent).summarize(
        {"match_score_before": 0.4, "match_score_after": 0.5, "score_method": "rough",
         "strategy_used": "keyword_injection", "sections_changed": ["skills"]},
        tracker,
    )
    assert "match 0.40 → 0.50, rough: Ollama not running" in tracker.message


assert llm.OllamaClient.DOWN_FOR_SECONDS >= 30

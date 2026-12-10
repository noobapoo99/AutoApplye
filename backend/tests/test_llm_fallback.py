"""LLM calls: no retrying errors that can't succeed, and failures name both providers."""
import pytest

from core import llm
from core.llm import is_permanent_error, with_exponential_backoff


class StatusError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


def test_permanent_errors():
    assert is_permanent_error(StatusError(404)) and is_permanent_error(StatusError(401))
    assert not is_permanent_error(StatusError(429)) and not is_permanent_error(StatusError(503))
    assert not is_permanent_error(ConnectionError("All connection attempts failed"))


@pytest.mark.asyncio
async def test_wrong_model_is_not_retried():
    calls = 0

    @with_exponential_backoff(base_delay=0)
    async def call():
        nonlocal calls
        calls += 1
        raise StatusError(404)

    with pytest.raises(StatusError):
        await call()
    assert calls == 1


@pytest.mark.asyncio
async def test_failure_names_groq_and_ollama(monkeypatch):
    client = llm.LLMClient()

    async def groq_fails(**_):
        raise StatusError(404)

    async def ollama_fails(**_):
        raise ConnectionError("All connection attempts failed")

    async def reachable():
        return True

    monkeypatch.setattr(client._groq, "complete", groq_fails)
    monkeypatch.setattr(client._ollama, "available", reachable)
    monkeypatch.setattr(client._ollama, "complete", ollama_fails)
    with pytest.raises(RuntimeError) as err:
        await client.complete("hi")
    assert "Groq failed (HTTP 404)" in str(err.value)
    assert "Ollama fallback failed too (All connection attempts failed)" in str(err.value)

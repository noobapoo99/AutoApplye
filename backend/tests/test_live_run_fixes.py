"""Fixes from the first live Amazon runs (2026-12-10)."""
import pytest


def test_ocr_copy_dropped_when_page_text_is_enough():
    from agents.scrape_agent import JobScrapeAgent

    dom = "Job description. " * 200
    assert "--- OCR ---" not in JobScrapeAgent._combine_text(dom, "same text from the screenshot")
    assert "--- OCR ---" in JobScrapeAgent._combine_text("short page", "text read from the image")


@pytest.mark.asyncio
async def test_invalid_json_is_asked_again_once():
    from agents.base import _complete_json_response

    replies = iter(['{"a": "broken "quote"}', '{"a": 1}'])

    class FakeLLM:
        async def complete(self, **_):
            return next(replies)

    assert await _complete_json_response(llm=FakeLLM(), prompt="p", system="s") == {"a": 1}


@pytest.mark.asyncio
async def test_invalid_json_twice_still_fails():
    from agents.base import _complete_json_response

    class FakeLLM:
        async def complete(self, **_):
            return '{"a": "broken "quote"}'

    with pytest.raises(ValueError, match="valid JSON"):
        await _complete_json_response(llm=FakeLLM(), prompt="p", system="s")


@pytest.mark.asyncio
async def test_embedding_input_is_capped(monkeypatch):
    import httpx

    from core import llm

    sent = {}

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"embeddings": [[0.1]]}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, json):
            sent.update(json)
            return FakeResponse()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    await llm.OllamaClient().embed("x" * 20000)
    assert len(sent["input"]) == llm.EMBED_MAX_CHARS

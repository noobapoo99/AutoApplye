from __future__ import annotations

import asyncio
import functools
import json
import logging
import random
import re
from collections.abc import Awaitable, Callable
from typing import Any, ParamSpec, TypeVar

from core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

P = ParamSpec("P")
T = TypeVar("T")

def is_permanent_error(exc: Exception) -> bool:
    """A request error that retrying won't fix: a 4xx other than timeout/rate limit
    (wrong model, bad key, bad request), or a refused connection (nothing is
    listening, e.g. Ollama isn't running)."""
    try:
        import httpx

        if isinstance(exc, httpx.ConnectError):
            return True
    except ImportError:  # pragma: no cover
        pass
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status not in (408, 409, 429)


def with_exponential_backoff(
    max_retries: int = 5,
    base_delay: float = 1.0,
    max_delay: float = 60.0,
    jitter: bool = True,
    retryable_exceptions: tuple[type[Exception], ...] = (Exception,),
) -> Callable[[Callable[P, Awaitable[T]]], Callable[P, Awaitable[T]]]:
    def decorator(func: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
        if not asyncio.iscoroutinefunction(func):
            raise TypeError("with_exponential_backoff can only wrap async callables")

        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            for attempt in range(max_retries):
                try:
                    return await func(*args, **kwargs)
                except retryable_exceptions as exc:
                    if attempt == max_retries - 1 or is_permanent_error(exc):
                        raise

                    delay = min(max_delay, base_delay * (2**attempt))
                    if jitter and delay > 0:
                        delay += random.uniform(0, delay * 0.5)

                    logger.warning(
                        "Retrying %s on attempt %s/%s in %.2fs after error: %s",
                        func.__qualname__,
                        attempt + 1,
                        max_retries,
                        delay,
                        exc,
                    )
                    await asyncio.sleep(delay)

            raise RuntimeError("unreachable")

        return wrapper

    return decorator


'''
class GeminiClient:
    @with_exponential_backoff()
    async def complete(
        self,
        prompt: str,
        system: str | None = None,
        use_cache: bool = True,
    ) -> str:
        pass

    @with_exponential_backoff()
    async def embed(self, text: str) -> list[float]:
        pass
'''


EMBED_MAX_CHARS = 8000


class OllamaClient:
    # After a failed probe, treat Ollama as down for this long instead of
    # probing (and waiting) on every call.
    DOWN_FOR_SECONDS = 60.0
    PROBE_TIMEOUT_SECONDS = 2.0

    def __init__(self) -> None:
        self._down_until = 0.0

    async def available(self) -> bool:
        """Is Ollama reachable? A quick probe, remembered for a minute when it fails."""
        import time

        import httpx

        if time.monotonic() < self._down_until:
            return False
        try:
            async with httpx.AsyncClient(timeout=self.PROBE_TIMEOUT_SECONDS) as client:
                response = await client.get(f"{settings.ollama_url.rstrip('/')}/api/tags")
                response.raise_for_status()
            return True
        except Exception as exc:
            self.mark_down(exc)
            return False

    def mark_down(self, exc: Exception | None = None) -> None:
        import time

        if time.monotonic() >= self._down_until:
            logger.warning(
                "Ollama unreachable at %s (%s); using fallbacks for %.0fs",
                settings.ollama_url, exc, self.DOWN_FOR_SECONDS,
            )
        self._down_until = time.monotonic() + self.DOWN_FOR_SECONDS

    @with_exponential_backoff()
    async def complete(
        self, prompt: str, system: str | None = None, temperature: float | None = None
    ) -> str:
        import httpx

        url = f"{settings.ollama_url.rstrip('/')}/api/chat"
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": settings.ollama_model,
            "messages": messages,
            "stream": False,
        }
        if temperature is not None:
            payload["options"] = {"temperature": temperature, "seed": 0}

        async with httpx.AsyncClient(timeout=120.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            return data["message"]["content"].strip()

    @with_exponential_backoff()
    async def embed(self, text: str) -> list[float]:
        import httpx

        url = f"{settings.ollama_url.rstrip('/')}/api/embed"
        payload = {
            "model": settings.ollama_embedding_model,
            # nomic-embed-text rejects inputs past its context ("input length
            # exceeds the context length"); ~8,000 characters fit.
            "input": text[:EMBED_MAX_CHARS],
        }

        async with httpx.AsyncClient(timeout=60.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            data = response.json()
            if "embeddings" in data:
                return data["embeddings"][0]
            return data["embedding"]


class GroqClient:
    def __init__(self) -> None:
        self._client: Any | None = None

    def _get_client(self) -> Any:
        if self._client is None:
            from groq import AsyncGroq

            self._client = AsyncGroq(api_key=settings.groq_api_key)
        return self._client

    @with_exponential_backoff()
    async def complete(
        self,
        prompt: str,
        system: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
    ) -> str:
        model = model or settings.groq_model
        messages: list[dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        response = await self._get_client().chat.completions.create(
            model=model,
            messages=messages,
            # Reasoning models spend tokens thinking before they answer.
            max_tokens=4096,
            **({"reasoning_effort": "low"} if model.startswith("openai/gpt-oss") else {}),
            # temperature 0 + a fixed seed: the same answer for the same prompt, as far as the API allows.
            **({"temperature": temperature, "seed": 0} if temperature is not None else {}),
        )
        content = response.choices[0].message.content
        if not content:
            raise ValueError("Groq returned an empty response")
        return content.strip()


# ---------------------------------------------------------------------------
# Pure-Python fallback embedding (bag-of-words / TF-IDF style)
# Used when Ollama is unavailable so the resume agent doesn't crash.
# ---------------------------------------------------------------------------

import hashlib
import math
import re as _re

_EMBED_DIM = 384  # same dim as nomic-embed-text for compatibility


def _tfidf_embed(text: str) -> list[float]:
    """Produce a fixed-dimension pseudo-embedding via hashed bag-of-words."""
    tokens = _re.findall(r"[a-z0-9]+", text.lower())
    vec = [0.0] * _EMBED_DIM
    if not tokens:
        return vec
    for token in tokens:
        h = int(hashlib.md5(token.encode()).hexdigest(), 16)
        idx = h % _EMBED_DIM
        sign = 1.0 if (h // _EMBED_DIM) % 2 == 0 else -1.0
        vec[idx] += sign
    # L2-normalize
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def _short(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        message = (body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else None
        if message:
            return message
    return str(exc) or type(exc).__name__


class LLMClient:
    def __init__(self) -> None:
        # self._gemini = GeminiClient()
        self._groq = GroqClient()
        self._ollama = OllamaClient()

    async def complete(
        self,
        prompt: str,
        system: str | None = None,
        use_cache: bool = True,
        model: str | None = None,
        temperature: float | None = None,
    ) -> str:
        # Try Groq first, and if it fails (rate limit, etc), fallback to Ollama locally.
        # ``model`` picks a Groq model for this call (default: GROQ_MODEL).
        try:
            return await self._groq.complete(
                prompt=prompt, system=system, model=model,
                **({"temperature": temperature} if temperature is not None else {}),
            )
        except Exception as exc:
            logger.warning("Groq completion failed, falling back to Ollama: %s", exc)
            groq_error = exc
        try:
            if not await self._ollama.available():
                raise ConnectionError(f"Ollama is not reachable at {settings.ollama_url}")
            return await self._ollama.complete(
                prompt=prompt, system=system,
                **({"temperature": temperature} if temperature is not None else {}),
            )
        except Exception as exc:
            # Name both failures: the Ollama error alone hides why Groq wasn't used.
            raise RuntimeError(
                f"Groq failed ({_short(groq_error)}); Ollama fallback failed too ({_short(exc)})"
            ) from exc

    # How texts were turned into vectors. Scores from different methods can't
    # be compared, so callers comparing texts use one method for all of them.
    EMBED_OLLAMA = "ollama"
    EMBED_ROUGH = "rough"

    async def embed(self, text: str) -> list[float]:
        vectors, _ = await self.embed_many([text])
        return vectors[0]

    async def embed_many(
        self, texts: list[str], method: str | None = None
    ) -> tuple[list[list[float]], str]:
        """
        Vectors for several texts made the same way, and which way: Ollama when
        it's reachable (or when ``method`` asks for it), else the rough word-based
        fallback. Never waits on an Ollama that isn't running.
        """
        if method != self.EMBED_ROUGH and (method == self.EMBED_OLLAMA or await self._ollama.available()):
            try:
                return [await self._ollama.embed(text) for text in texts], self.EMBED_OLLAMA
            except Exception as exc:
                if method == self.EMBED_OLLAMA:
                    raise  # the caller needs vectors comparable to earlier ones
                self._ollama.mark_down(exc)
        return [_tfidf_embed(text) for text in texts], self.EMBED_ROUGH


class HallucinationScorer:
    CRITERIA: list[tuple[str, str]] = [
        ("company_name_match", "The company name matches the source data."),
        ("role_title_match", "The role title matches the source data."),
        ("skills_grounded", "Claimed skills are grounded in the job or resume data."),
        ("resume_consistency", "The output is consistent with the candidate resume."),
        ("contact_accuracy", "Contact details are accurate and not fabricated."),
        ("score_range_valid", "Numeric scores and ranges stay within valid bounds."),
    ]

    # Bulky inputs that are passed along unchanged; the check judges what a stage produced.
    _PASSTHROUGH = (
        "jd_text", "raw_text", "resume_text", "screenshot_b64", "research_results",
        "hallucination_check",  # an earlier stage's own check, not this stage's claims
        "confirmed_skills",  # the user's own list, a source for the check
    )
    _OUTPUT_LIMIT = 6000
    _SOURCE_LIMIT = 6000

    def __init__(self, client: LLMClient) -> None:
        self._client = client

    @classmethod
    def produced_by_stage(cls, output: Any, source_data: Any) -> Any:
        """The fields a stage added or changed: what it could have made up."""
        if not isinstance(output, dict):
            return output
        source = source_data if isinstance(source_data, dict) else {}
        return {
            key: value for key, value in output.items()
            if key not in cls._PASSTHROUGH and (key not in source or source[key] != value)
        } | {key: output[key] for key in ("company_name", "role_title") if key in output}

    async def score(self, output: Any, source_data: Any) -> dict[str, Any]:
        """
        One call judges every criterion. A criterion with nothing to judge
        passes. Raises if the check can't run; callers report that as
        "unavailable", never as a low score.
        """
        produced = self.produced_by_stage(output, source_data)
        # The candidate's real resume is the truth for resume claims; put it first
        # so the size limit never cuts it off.
        resume = output.get("resume_text") if isinstance(output, dict) else None
        if resume and isinstance(source_data, dict) and "resume_text" not in source_data:
            source_data = {"candidate_resume": resume, **source_data}
        confirmed = output.get("confirmed_skills") if isinstance(output, dict) else None
        if confirmed and isinstance(source_data, dict):
            # Skills the candidate confirmed having that the resume doesn't list yet.
            source_data = {"candidate_confirmed_skills": confirmed, **source_data}
        serialized_output = json.dumps(produced, default=str, ensure_ascii=False)[: self._OUTPUT_LIMIT]
        serialized_source = json.dumps(source_data, default=str, ensure_ascii=False)[: self._SOURCE_LIMIT]
        criteria = "\n".join(f"- {key}: {description}" for key, description in self.CRITERIA)
        prompt = (
            "Check a generated job-application artifact against its source data.\n"
            "For each criterion decide PASS or FAIL. FAIL only for something in the output that "
            "contradicts or is not supported by the source. If the output contains nothing the "
            "criterion applies to (e.g. no contact details), it is a PASS (not applicable).\n\n"
            f"Criteria:\n{criteria}\n\n"
            f"Source data:\n{serialized_source}\n\n"
            f"Generated output:\n{serialized_output}\n\n"
            'Return JSON only: {"<criterion key>": {"verdict": "PASS" or "FAIL", "reason": "..."}, ...}'
        )
        response = await self._client.complete(
            prompt=prompt,
            system="You are a strict factual verifier for job-application data. Return JSON only.",
            use_cache=False,
            model=settings.groq_check_model,
        )
        verdicts = self._parse_verdicts(response)

        score = 0
        breakdown: dict[str, dict[str, Any]] = {}
        for key, description in self.CRITERIA:
            verdict = verdicts.get(key) or {}
            passed = str(verdict.get("verdict", "")).strip().upper().startswith("PASS")
            reason = str(verdict.get("reason") or ("No verdict returned." if not verdict else "No reason provided."))
            breakdown[key] = {"description": description, "passed": passed, "reason": reason}
            score += passed

        max_score = len(self.CRITERIA)
        return {
            "score": score,
            "max_score": max_score,
            "breakdown": breakdown,
            "passed": (score / max_score) >= settings.hallucination_threshold,
        }

    @staticmethod
    def _parse_verdicts(response: str) -> dict[str, Any]:
        text = response.strip()
        fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
        if fenced:
            text = fenced.group(1)
        elif not text.startswith("{"):
            found = re.search(r"(\{.*\})", text, re.DOTALL)
            text = found.group(1) if found else text
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Fact check returned no JSON: {response[:200]}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Fact check JSON is not an object")
        return parsed


llm_client = LLMClient()
hallucination_scorer = HallucinationScorer(llm_client)


__all__ = [
    # "GeminiClient",
    "GroqClient",
    "OllamaClient",
    "HallucinationScorer",
    "LLMClient",
    "hallucination_scorer",
    "llm_client",
    "with_exponential_backoff",
]

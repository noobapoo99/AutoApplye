"""
Keep secrets out of logs and stored errors.

SerpAPI (and similar services) take the API key as a URL query parameter, and
HTTP errors quote the full URL, so the key ends up in exception messages,
tracebacks and request logs unless it is scrubbed.
"""
from __future__ import annotations

import logging
import re

_SECRET_PARAM = re.compile(
    r"(?i)\b((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|key)=)[^&\s'\"<>]+"
)
REDACTED = "REDACTED"


def redact(text: str | None) -> str | None:
    """Replace secret-looking query/form values (api_key=…, token=…) with REDACTED."""
    if not text:
        return text
    return _SECRET_PARAM.sub(lambda m: m.group(1) + REDACTED, text)


class RedactSecretsFilter(logging.Filter):
    """Logging filter that redacts secrets in the message and any traceback."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info:
            message = f"{message}\n{self._formatter.formatException(record.exc_info)}"
            record.exc_info = None
            record.exc_text = None
        record.msg = redact(message)
        record.args = None
        return True


def configure_logging_redaction() -> None:
    """Silence per-request HTTP logs (they print full URLs) and redact every root handler."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactSecretsFilter) for f in handler.filters):
            handler.addFilter(RedactSecretsFilter())


__all__ = ["REDACTED", "RedactSecretsFilter", "configure_logging_redaction", "redact"]

"""Log safety for run logs: secrets never reach disk, and giant API response dumps become one short line."""
from __future__ import annotations

import logging
import re

MAX_LINE = 600  # a run log line longer than this is cut; the [MATCH]/[RESULT] lines carry what matters

_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
# Authorization header in any scheme (Basic, Bearer, or bare): the value after the scheme word is hidden.
_AUTH_HEADER = re.compile(
    r"""(authorization['"]?\s*[:=]\s*['"]?(?:(?:bearer|basic)\s+)?)[^'",}\s]+""", re.IGNORECASE
)
_TOKEN_FIELD = re.compile(
    r"""((?:access_token|refresh_token|client_secret)['"]?\s*[:=]\s*['"]?)[^'",}\s]+""", re.IGNORECASE
)


def redact(text: str) -> str:
    """Hide bearer, Authorization and token values in any letter case. Never cuts length."""
    text = _BEARER.sub(r"\1[redacted]", text)
    text = _AUTH_HEADER.sub(r"\1[redacted]", text)
    text = _TOKEN_FIELD.sub(r"\1[redacted]", text)
    return text


def scrub(text: str) -> str:
    """Redact secrets, then cut an over-long line, saying how many characters were cut."""
    text = redact(text)
    if len(text) > MAX_LINE:
        text = f"{text[:MAX_LINE]} ...[{len(text) - MAX_LINE} chars cut]"
    return text


class SafeLogFilter(logging.Filter):
    """Rewrite each record through `scrub` before any handler formats it. Never drops a record.

    Tracebacks are redacted (not cut) and stored as exc_text, so a token inside an
    exception message reaches no handler. exc_info is cleared once rendered.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True

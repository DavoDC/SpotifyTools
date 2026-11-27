"""Log safety for run logs: secrets never reach disk, and giant API response dumps become one short line."""
from __future__ import annotations

import logging
import re

MAX_LINE = 600  # a run log line longer than this is cut; the [MATCH]/[RESULT] lines carry what matters

_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+")
_TOKEN_FIELD = re.compile(r"""((?:access_token|refresh_token|client_secret)['"]?\s*[:=]\s*['"]?)[^'",}\s]+""")


def scrub(text: str) -> str:
    """Hide bearer and token values, then cut an over-long line, saying how many characters were cut."""
    text = _BEARER.sub(r"\1[redacted]", text)
    text = _TOKEN_FIELD.sub(r"\1[redacted]", text)
    if len(text) > MAX_LINE:
        text = f"{text[:MAX_LINE]} ...[{len(text) - MAX_LINE} chars cut]"
    return text


class SafeLogFilter(logging.Filter):
    """Rewrite each record through `scrub` before any handler formats it. Never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = scrub(record.getMessage())
        record.args = ()
        return True

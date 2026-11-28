"""Rolling budget for Spotify search API calls.

Spotify bans accounts that search too fast. This module keeps a persisted
ledger of search attempts and refuses a search before it is sent once the
hourly or the daily cap is used up. A refused check makes no API call.

Caps: HOURLY_CAP per rolling hour and DAILY_CAP per rolling 24 hours.
SPOTIFY_HOURLY_CAP and SPOTIFY_DAILY_CAP override them; 0 means unlimited;
an invalid or negative value falls back to the default.

Ledger: data/search_ledger.json holds {"timestamps": [epoch seconds, ...]}.
A missing or corrupt file counts as empty. Saves go to a temp file that is
then os.replace'd over the ledger, so a crash never leaves a half-written file.
"""
import json
import logging
import math
import os
import tempfile
import time

from spotify_tools.paths import REPO_ROOT

HOURLY_CAP = 150
DAILY_CAP = 600
HOUR_S = 3600
DAY_S = 86400

SEARCH_LEDGER_PATH = os.path.join(REPO_ROOT, "data", "search_ledger.json")


class SearchBudgetExhausted(RuntimeError):
    """The rolling search budget is used up. No search was sent to Spotify."""


def _cap_from_env(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def _write_atomic(path: str, stamps: list[float]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".search_ledger.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"timestamps": stamps}, fh)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


class SearchBudget:
    """Counts search attempts over a rolling hour and a rolling day, persisted at path."""

    def __init__(self, path: str, now=time.time):
        self._path = path
        self._now = now
        self._hourly = _cap_from_env("SPOTIFY_HOURLY_CAP", HOURLY_CAP)
        self._daily = _cap_from_env("SPOTIFY_DAILY_CAP", DAILY_CAP)
        self._unsaved: list[float] = []  # attempts whose save failed; kept in memory so the cap still holds

    def _read(self) -> list[float]:
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return []
        stamps = data.get("timestamps") if isinstance(data, dict) else None
        if not isinstance(stamps, list):
            return []
        return [float(t) for t in stamps
                if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)]

    def blocked_until(self) -> float | None:
        """Epoch second when the next search becomes allowed, or None when one is allowed now."""
        now = self._now()
        entries = self._read() + self._unsaved
        until = None
        for cap, span in ((self._hourly, HOUR_S), (self._daily, DAY_S)):
            if cap == 0:
                continue
            recent = sorted(t for t in entries if t > now - span)
            if len(recent) >= cap:
                # The entry at index len - cap must age out before the count drops below the cap.
                candidate = recent[len(recent) - cap] + span
                until = candidate if until is None else max(until, candidate)
        return until

    def allowed(self) -> bool:
        return self.blocked_until() is None

    def record(self) -> None:
        """Log one search attempt and save. A save failure is logged, never raised."""
        now = self._now()
        self._unsaved.append(now)
        keep = [t for t in self._read() + self._unsaved if t > now - DAY_S]
        try:
            _write_atomic(self._path, keep)
        except OSError as e:
            logging.warning(f"Could not save search budget ledger {self._path}: {e}")
            return
        self._unsaved = []

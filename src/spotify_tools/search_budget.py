"""Adaptive rolling budget for Spotify search API calls.

Spotify bans accounts that search too fast. This module keeps a persisted
ledger of search attempts and refuses a search before it is sent once the
hourly or the daily cap is used up. A refused check makes no API call.

Caps are adaptive. A block (on_block, called by spotify_client on a long
Retry-After or repeated 429s) halves both caps, with floors of 20 per hour and
80 per day. Each full clean day after the last block lifts them 25 percent,
rounded up, until they reach the ceilings again.

Ceilings: 150 per rolling hour and 400 per rolling 24 hours by default.
SPOTIFY_HOURLY_CAP and SPOTIFY_DAILY_CAP set the ceiling. The hard maxima are
300 per hour and 1200 per day. A value above a maximum is clamped to it; 0, a
negative value or a non-number is rejected and the default ceiling applies.
Every clamp or rejection is logged as a warning. There is no unlimited mode.

Ledger: data/search_ledger.json holds {"timestamps": [epoch seconds, ...]}.
Cap state: data/cap_state.json holds {"hourly", "daily", "changed_at"}; a
missing or unusable file means the ceilings apply.
A missing or corrupt ledger counts as empty. Saves go to a temp file that is
then os.replace'd over the target, so a crash never leaves a half-written file.
"""
import json
import logging
import math
import os
import tempfile
import time

from spotify_tools.paths import REPO_ROOT

HOURLY_CAP = 150   # default hourly ceiling
DAILY_CAP = 400    # default daily ceiling (under the observed ~700 wall)
HOURLY_MAX = 300   # hard maximum for SPOTIFY_HOURLY_CAP
DAILY_MAX = 1200   # hard maximum for SPOTIFY_DAILY_CAP
HOURLY_FLOOR = 20  # a block never halves the hourly cap below this
DAILY_FLOOR = 80   # a block never halves the daily cap below this
HOUR_S = 3600
DAY_S = 86400

SEARCH_LEDGER_PATH = os.path.join(REPO_ROOT, "data", "search_ledger.json")
CAP_STATE_PATH = os.path.join(REPO_ROOT, "data", "cap_state.json")


class SearchBudgetExhausted(RuntimeError):
    """The rolling search budget is used up. No search was sent to Spotify."""


def _cap_from_env(name: str, default: int, hard_max: int) -> int:
    """The ceiling from the env var: clamped to hard_max, or the default when rejected. Warns on either."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        logging.warning(f"{name}={raw!r} is not a whole number; using the default ceiling {default}")
        return default
    if value <= 0:
        logging.warning(f"{name}={raw!r} must be a positive number; using the default ceiling {default}")
        return default
    if value > hard_max:
        logging.warning(f"{name}={raw!r} is above the hard maximum {hard_max}; clamped to {hard_max}")
        return hard_max
    return value


def _ramp_up(value: int) -> int:
    """ceil(value * 1.25) in whole numbers."""
    return -((-5 * value) // 4)


def caps_at(state: dict, now: float, hourly_ceiling: int | None = None,
            daily_ceiling: int | None = None) -> tuple[int, int]:
    """The (hourly, daily) caps in force at `now`. Pure: `state` is not changed.

    Each full 24 hours since state["changed_at"] lifts both caps by 25 percent,
    rounded up. Neither cap ever passes its ceiling.
    """
    h_ceil = HOURLY_CAP if hourly_ceiling is None else hourly_ceiling
    d_ceil = DAILY_CAP if daily_ceiling is None else daily_ceiling
    hourly = min(h_ceil, state["hourly"])
    daily = min(d_ceil, state["daily"])
    days = int(max(0.0, now - state["changed_at"]) // DAY_S)
    for _ in range(days):
        if hourly >= h_ceil and daily >= d_ceil:
            break
        hourly = min(h_ceil, _ramp_up(hourly))
        daily = min(d_ceil, _ramp_up(daily))
    return hourly, daily


def _is_count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _is_time(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _read_cap_state(path: str) -> dict | None:
    """The saved cap state, or None when it is missing, unreadable or not valid."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    hourly, daily, changed_at = data.get("hourly"), data.get("daily"), data.get("changed_at")
    if not (_is_count(hourly) and _is_count(daily) and _is_time(changed_at)):
        return None
    return {"hourly": hourly, "daily": daily, "changed_at": float(changed_at)}


def _write_json_atomic(path: str, payload: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".tmp_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


class SearchBudget:
    """Counts search attempts over a rolling hour and a rolling day, persisted at path.

    cap_state_path defaults to cap_state.json beside the ledger, so a budget
    built on a tmp_path never touches the real data/ folder.
    """

    def __init__(self, path: str, now=time.time, cap_state_path: str | None = None):
        self._path = path
        self._now = now
        if cap_state_path is None:
            cap_state_path = os.path.join(os.path.dirname(os.path.abspath(path)), "cap_state.json")
        self._cap_state_path = cap_state_path
        self._hourly_ceiling = _cap_from_env("SPOTIFY_HOURLY_CAP", HOURLY_CAP, HOURLY_MAX)
        self._daily_ceiling = _cap_from_env("SPOTIFY_DAILY_CAP", DAILY_CAP, DAILY_MAX)
        self._unsaved: list[float] = []  # attempts whose save failed; kept in memory so the cap still holds

    def caps(self) -> tuple[int, int]:
        """The (hourly, daily) caps in force right now."""
        state = _read_cap_state(self._cap_state_path)
        if state is None:
            return self._hourly_ceiling, self._daily_ceiling
        return caps_at(state, self._now(), self._hourly_ceiling, self._daily_ceiling)

    def on_block(self) -> None:
        """Halve both caps (from the caps in force now) and restart the ramp. Never raises."""
        now = self._now()
        hourly, daily = self.caps()
        state = {"hourly": max(HOURLY_FLOOR, hourly // 2),
                 "daily": max(DAILY_FLOOR, daily // 2),
                 "changed_at": now}
        try:
            _write_json_atomic(self._cap_state_path, state)
        except OSError as e:
            logging.warning(f"Could not save search cap state {self._cap_state_path}: {e}")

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
        hourly, daily = self.caps()
        until = None
        for cap, span in ((hourly, HOUR_S), (daily, DAY_S)):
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
            _write_json_atomic(self._path, {"timestamps": keep})
        except OSError as e:
            logging.warning(f"Could not save search budget ledger {self._path}: {e}")
            return
        self._unsaved = []

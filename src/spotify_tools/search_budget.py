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

Call ledger (RATE-6): data/call_ledger.json holds the same shape for every non-search API
attempt. CallBudget allows 400 per rolling hour by default; SPOTIFY_CALL_HOURLY_CAP sets the
ceiling, clamped to 800, with no unlimited mode. It has no adaptive halving.

Ledger: data/search_ledger.json holds {"timestamps": [epoch seconds, ...], "folded": [pending file names]}.
"folded" lists the <ledger>.<id>.pending files already counted in "timestamps", so a pending file that
cannot be deleted is never counted twice.
Cap state: data/cap_state.json holds {"hourly", "daily", "changed_at"}; a
missing or corrupt file means the ceilings apply. A file that exists but cannot be read
(OSError) means the floor caps apply, and on_block never overwrites it.
A missing ledger counts as empty. A corrupt one counts as empty and is saved over. A ledger that
exists but cannot be read (OSError) is never rewritten: reserve() refuses, and record() saves the
attempt to a pending file. Saves go to a temp file that is then os.replace'd over the target, so a
crash never leaves a half-written file.

Locking: more than one process uses these files, so every read and read-modify-write
takes an OS lock on <file>.lock. The OS frees it when its holder exits or is killed,
so there is never a stale lock to clear (the empty .lock file stays). Waiting stops
after LOCK_TIMEOUT_S, and every fallback errs towards counting more, not less:
- an attempt that cannot be saved under the lock goes to its own
  <ledger>.<id>.pending file, which every reader counts and the next locked save
  folds in. The shared ledger is never written without the lock.
- a block's halved caps are written anyway: that write only ever lowers the caps.
- a read goes ahead unlocked.

A caller takes its slot with reserve() before it sends: the check and the record happen
under one ledger lock, so two processes cannot both take the last slot. If the lock cannot
be taken, SearchBudget.reserve() returns False: nothing is recorded, nothing is sent, and one
warning names the lock. The caller treats that as budget exhausted. CallBudget.reserve() keeps
the fallbacks above (unlocked check, pending file), so only the call ledger can overshoot its cap.
"""
import contextlib
import glob
import json
import logging
import math
import os
import time
import uuid

from spotify_tools.atomic_io import atomic_write_json
from spotify_tools.paths import REPO_ROOT

HOURLY_CAP = 150   # default hourly ceiling
DAILY_CAP = 400    # default daily ceiling (under the observed ~700 wall)
HOURLY_MAX = 300   # hard maximum for SPOTIFY_HOURLY_CAP
DAILY_MAX = 1200   # hard maximum for SPOTIFY_DAILY_CAP
HOURLY_FLOOR = 20  # a block never halves the hourly cap below this
DAILY_FLOOR = 80   # a block never halves the daily cap below this
CALL_HOURLY_CAP = 400  # default ceiling for every non-search API call per rolling hour (RATE-6)
CALL_HOURLY_MAX = 800  # hard maximum for SPOTIFY_CALL_HOURLY_CAP
HOUR_S = 3600
DAY_S = 86400
LOCK_TIMEOUT_S = 5.0   # longest wait for a ledger lock; a holder needs milliseconds
LOCK_POLL_S = 0.01

if os.name == "nt":
    import msvcrt

    def _try_lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


@contextlib.contextmanager
def _file_lock(path: str):
    """Lock <path>.lock across processes. Yields True when held, False when it could not be taken.

    Not reentrant. Never raises for a lock failure.
    """
    fd = None
    held = False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o666)
        deadline = time.monotonic() + LOCK_TIMEOUT_S
        while not held:
            try:
                _try_lock(fd)
                held = True
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(LOCK_POLL_S)
    except OSError:
        pass  # the folder or the lock file cannot be opened: same as not getting the lock
    try:
        yield held
    finally:
        if fd is not None:
            if held:
                with contextlib.suppress(OSError):
                    _unlock(fd)
            os.close(fd)


SEARCH_LEDGER_PATH = os.path.join(REPO_ROOT, "data", "search_ledger.json")
CAP_STATE_PATH = os.path.join(REPO_ROOT, "data", "cap_state.json")
CALL_LEDGER_PATH = os.path.join(REPO_ROOT, "data", "call_ledger.json")


class SearchBudgetExhausted(RuntimeError):
    """The rolling search budget is used up. No search was sent to Spotify."""


class BudgetUnreadable(RuntimeError):
    """A budget ledger exists but cannot be read. Not a used-up budget: the run must end as an error."""


class _LedgerUnreadable(OSError):
    """A ledger file exists but cannot be read. Its history is unknown, so it must never be rewritten."""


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


class _CapStateUnreadable(Exception):
    """The cap state file exists but cannot be read (not a missing file). Its history is unknown."""


def _read_cap_state(path: str) -> dict | None:
    """The saved cap state; None when it is missing or its content is not valid.

    Raises _CapStateUnreadable when the file exists but the read fails (OSError other than missing).
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise _CapStateUnreadable(f"{path}: {e}") from e
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    hourly, daily, changed_at = data.get("hourly"), data.get("daily"), data.get("changed_at")
    if not (_is_count(hourly) and _is_count(daily) and _is_time(changed_at)):
        return None
    return {"hourly": hourly, "daily": daily, "changed_at": float(changed_at)}


class _RollingLedger:
    """Attempt timestamps in one JSON ledger, with the rolling-window check every budget shares.

    A subclass says which windows must hold (_windows) and how far back record() keeps entries.
    A missing or corrupt ledger counts as empty; an existing one that cannot be read is never rewritten
    (reserve refuses, record spills). A failed save is logged, and the attempt still
    counts in memory so the cap holds for the rest of the process.
    """

    KEEP_S = DAY_S               # record() drops entries older than this
    LABEL = "budget ledger"      # names the ledger in the save-failure warning
    REFUSE_WITHOUT_LOCK = False  # True: reserve() refuses when the ledger lock cannot be taken

    def __init__(self, path: str, now=time.time):
        self._path = path
        self._now = now
        self._unsaved: list[float] = []  # attempts whose save failed; kept in memory so the cap still holds
        self.unreadable_reason: str | None = None  # set by reserve() when the ledger exists but cannot be read

    def _windows(self) -> list[tuple[int, int]]:
        """(cap, span in seconds) pairs that must all hold for an attempt to be allowed."""
        raise NotImplementedError

    def _pending_files(self) -> list[str]:
        """Attempts saved beside the ledger because it could not be updated."""
        return glob.glob(glob.escape(self._path) + ".*.pending")

    def _read(self, pending: list[str] | None = None) -> list[float]:
        """Every saved attempt not already counted in the ledger."""
        return self._collect(self._pending_files() if pending is None else pending)[0]

    def _collect(self, pending: list[str]) -> tuple[list[float], list[str]]:
        """(attempts, folded): the attempts to count, and the names of the pending files now counted in the ledger.

        Pending files are read before the ledger: a save replaces the ledger before it deletes what it folded in.
        A pending file the ledger already lists in "folded" is counted once, through the ledger, never again.
        A pending file that cannot be read is neither counted nor listed, so it is not deleted either.
        Raises _LedgerUnreadable when the ledger exists but cannot be read: its history is unknown.
        """
        loaded = {path: self._read_file(path) for path in pending}
        ledger = self._read_file(self._path)
        if ledger is None and os.path.exists(self._path):
            raise _LedgerUnreadable(f"{self._path} exists but cannot be read")
        stamps, already = (ledger[0], ledger[1]) if ledger else ([], [])
        folded = []
        for path in pending:
            name = os.path.basename(path)
            if loaded[path] is None:
                if name in already:
                    folded.append(name)  # counted through the ledger; keep it listed while the file exists
                continue
            if name not in already:
                stamps = stamps + loaded[path][0]
            folded.append(name)
        return stamps, folded

    @staticmethod
    def _read_file(path: str) -> tuple[list[float], list[str]] | None:
        """(attempts, folded names) from one file; None when it cannot be read. A corrupt file is empty."""
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError:
            return None
        except ValueError:
            return [], []
        if not isinstance(data, dict):
            return [], []
        raw = data.get("timestamps")
        stamps = [float(t) for t in raw
                  if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)] \
            if isinstance(raw, list) else []
        names = data.get("folded")
        folded = [n for n in names if isinstance(n, str)] if isinstance(names, list) else []
        return stamps, folded

    def blocked_until(self) -> float | None:
        """Epoch second when the next attempt becomes allowed, or None when one is allowed now."""
        now = self._now()
        # Locked so a read never holds the file open while another process replaces it.
        with _file_lock(self._path):
            try:
                entries = self._read() + self._unsaved
            except _LedgerUnreadable as e:
                logging.warning(f"Could not read {self.LABEL}: {e}; treating the budget as blocked for an hour")
                return now + HOUR_S  # unknown history counts as full: the same refusal reserve() makes
        return self._until(entries, now)

    def _until(self, entries: list[float], now: float) -> float | None:
        """blocked_until for these attempts at `now`."""
        until = None
        for cap, span in self._windows():
            recent = sorted(t for t in entries if t > now - span)
            if len(recent) >= cap:
                # The entry at index len - cap must age out before the count drops below the cap.
                candidate = recent[len(recent) - cap] + span
                until = candidate if until is None else max(until, candidate)
        return until

    def allowed(self) -> bool:
        return self.blocked_until() is None

    def reserve(self) -> bool:
        """Take a slot for one attempt about to be sent: check and record under one ledger lock.

        False means over budget: nothing is recorded and nothing may be sent.
        Without the lock, a class with REFUSE_WITHOUT_LOCK refuses; any other reads unlocked and saves
        the attempt beside the ledger, so it still counts for everyone, but two processes can then
        both take the last slot.
        """
        self.unreadable_reason = None
        with _file_lock(self._path) as held:
            if not held and self.REFUSE_WITHOUT_LOCK:
                logging.warning(f"Could not lock {self.LABEL} {self._path}; refusing the attempt (no slot taken)")
                return False
            now = self._now()
            try:
                entries = self._read() + self._unsaved
            except _LedgerUnreadable as e:
                logging.warning(f"Could not read {self.LABEL}: {e}; refusing the attempt")
                self.unreadable_reason = str(e)  # callers tell this apart from a used-up budget
                return False  # the ledger is left as it is; nothing is recorded and nothing may be sent
            if self._until(entries, now) is not None:
                return False
            self._unsaved.append(now)
            self._save(now, held)
        return True

    def record(self) -> None:
        """Log one attempt and save, with no budget check. A save failure is logged, never raised."""
        now = self._now()
        self._unsaved.append(now)
        with _file_lock(self._path) as held:
            self._save(now, held)

    def _save(self, now: float, held: bool) -> None:
        """Save the unsaved attempts: into the ledger when its lock is held, else into a pending file."""
        if held:
            pending = self._pending_files()
            try:
                stamps, folded = self._collect(pending)
            except _LedgerUnreadable as e:
                logging.warning(f"Could not read {self.LABEL} {self._path}: {e}; saving the attempt beside it")
            else:
                keep = [t for t in stamps + self._unsaved if t > now - self.KEEP_S]
                try:
                    atomic_write_json(self._path, {"timestamps": keep, "folded": folded})
                except OSError as e:
                    logging.warning(f"Could not save {self.LABEL} {self._path}: {e}")
                else:
                    self._unsaved = []
                    for path in pending:
                        if os.path.basename(path) in folded:
                            with contextlib.suppress(OSError):
                                os.remove(path)  # left behind, it is listed in "folded" and never counted again
                    return
        else:
            logging.warning(f"Could not lock {self.LABEL} {self._path}; saving the attempt beside it")
        try:
            atomic_write_json(f"{self._path}.{uuid.uuid4().hex}.pending", {"timestamps": self._unsaved})
        except OSError as e:
            logging.warning(f"Could not save {self.LABEL} {self._path}: {e}")
            return
        self._unsaved = []


class SearchBudget(_RollingLedger):
    """Counts search attempts over a rolling hour and a rolling day, persisted at path.

    cap_state_path defaults to cap_state.json beside the ledger, so a budget
    built on a tmp_path never touches the real data/ folder.
    """

    LABEL = "search budget ledger"
    REFUSE_WITHOUT_LOCK = True

    def __init__(self, path: str, now=time.time, cap_state_path: str | None = None):
        super().__init__(path, now)
        if cap_state_path is None:
            cap_state_path = os.path.join(os.path.dirname(os.path.abspath(path)), "cap_state.json")
        self._cap_state_path = cap_state_path
        self._hourly_ceiling = _cap_from_env("SPOTIFY_HOURLY_CAP", HOURLY_CAP, HOURLY_MAX)
        self._daily_ceiling = _cap_from_env("SPOTIFY_DAILY_CAP", DAILY_CAP, DAILY_MAX)

    def _windows(self) -> list[tuple[int, int]]:
        hourly, daily = self.caps()
        return [(hourly, HOUR_S), (daily, DAY_S)]

    def caps(self) -> tuple[int, int]:
        """The (hourly, daily) caps in force right now. An unreadable cap state means the floors."""
        with _file_lock(self._cap_state_path):
            try:
                return self._caps_unlocked()
            except _CapStateUnreadable as e:
                logging.warning(f"Could not read search cap state {e}; applying the floor caps")
                return HOURLY_FLOOR, DAILY_FLOOR

    def _caps_unlocked(self) -> tuple[int, int]:
        """Raises _CapStateUnreadable when the cap state exists but cannot be read."""
        state = _read_cap_state(self._cap_state_path)
        if state is None:
            return self._hourly_ceiling, self._daily_ceiling
        return caps_at(state, self._now(), self._hourly_ceiling, self._daily_ceiling)

    def on_block(self) -> None:
        """Halve both caps (from the caps in force now) and restart the ramp. Never raises.

        An unreadable cap state is never overwritten: its history is unknown, so only a warning is logged.
        """
        now = self._now()
        with _file_lock(self._cap_state_path) as held:
            if not held:
                logging.warning(f"Could not lock search cap state {self._cap_state_path}; lowering it anyway")
            try:
                hourly, daily = self._caps_unlocked()
            except _CapStateUnreadable as e:
                logging.warning(f"Could not read search cap state {e}; leaving it unchanged on this block")
                return
            state = {"hourly": max(HOURLY_FLOOR, hourly // 2),
                     "daily": max(DAILY_FLOOR, daily // 2),
                     "changed_at": now}
            try:
                atomic_write_json(self._cap_state_path, state)
            except OSError as e:
                logging.warning(f"Could not save search cap state {self._cap_state_path}: {e}")


class CallBudget(_RollingLedger):
    """Counts non-search API attempts over a rolling hour, persisted at path (RATE-6).

    Same ledger format and rolling-hour rule as the search budget, with no adaptive halving.
    SPOTIFY_CALL_HOURLY_CAP sets the ceiling, clamped to CALL_HOURLY_MAX; 0 or a bad value means the default.
    """

    KEEP_S = HOUR_S
    LABEL = "call budget ledger"

    def __init__(self, path: str, now=time.time):
        super().__init__(path, now)
        self._ceiling = _cap_from_env("SPOTIFY_CALL_HOURLY_CAP", CALL_HOURLY_CAP, CALL_HOURLY_MAX)

    def _windows(self) -> list[tuple[int, int]]:
        return [(self._ceiling, HOUR_S)]

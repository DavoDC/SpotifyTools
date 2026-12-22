"""Rolling search budget, the budget gate in _retry_call, the per-kind cold abort (BL-36),
the block ledger (BL-38), and the search stage ending as done when the budget runs out.

Fakes only: a fake clock, a fake spotipy object, tmp_path ledgers. No network, no real data/ folder.
"""
import json
import logging
import os
from datetime import datetime

import pytest
import spotipy

from spotify_tools import search_budget
from spotify_tools import spotify_client as sc
from spotify_tools.history_store import HistoryStore
from spotify_tools.main import BUDGET_NOTE, run_pipeline
from spotify_tools.paths import REPO_ROOT
from spotify_tools.search_budget import (
    CALL_HOURLY_CAP, CALL_LEDGER_PATH, CallBudget, DAILY_CAP, HOURLY_CAP, SEARCH_LEDGER_PATH,
    SearchBudget, SearchBudgetExhausted,
)
from spotify_tools.spotify_client import RateLimitAbort
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.sync_status import read_status

FIXTURES_DIR = os.path.join(REPO_ROOT, "tests", "fixtures")
GOLDEN_LIBRARY = os.path.join(FIXTURES_DIR, "golden_library")
GOLDEN_RESPONSES = os.path.join(FIXTURES_DIR, "golden_spotify_responses.json")


class _Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class _FakeSp:
    """Stands in for spotipy.Spotify. search() plays a script: exceptions raise, anything else returns."""

    def __init__(self, search_script=()):
        self.script = list(search_script)
        self.search_calls = 0
        self.playlist_calls = 0

    def search(self, *a, **k):
        self.search_calls += 1
        step = self.script.pop(0) if self.script else {"tracks": {"items": []}}
        if isinstance(step, Exception):
            raise step
        return step

    def playlist(self, *a, **k):
        self.playlist_calls += 1
        return {"items": {"items": []}}


def _limited(retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return spotipy.exceptions.SpotifyException(429, -1, "limited", headers=headers)


def _lines(path):
    with open(path, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


@pytest.fixture(autouse=True)
def _no_env_caps(monkeypatch):
    monkeypatch.delenv("SPOTIFY_HOURLY_CAP", raising=False)
    monkeypatch.delenv("SPOTIFY_DAILY_CAP", raising=False)
    monkeypatch.delenv("SPOTIFY_MAX_SEARCHES", raising=False)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "_consecutive_429", 0)
    monkeypatch.setattr(sc, "_any_success", False)
    monkeypatch.setattr(sc, "_search_success", False)
    monkeypatch.setattr(sc, "_unblock_streak", 0, raising=False)


@pytest.fixture
def clock():
    return _Clock()


@pytest.fixture
def budget(tmp_path, clock, monkeypatch):
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    monkeypatch.setattr(sc, "_search_budget", b)
    return b


# ── SearchBudget: rolling windows ───────────────────────────────────────────

def test_default_ledger_path_is_under_repo_data():
    assert SEARCH_LEDGER_PATH == os.path.join(REPO_ROOT, "data", "search_ledger.json")


def test_default_daily_cap_sits_under_the_observed_700_wall():
    assert DAILY_CAP < 700
    assert DAILY_CAP == 400


def test_hourly_cap_allows_150_then_refuses_the_151st(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(HOURLY_CAP):
        assert b.allowed()
        b.record()
    assert not b.allowed()
    assert b.blocked_until() == pytest.approx(clock.t + 3600)


def test_hourly_cap_allows_again_after_the_clock_moves_3601_seconds(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(HOURLY_CAP):
        b.record()
    clock.t += 3601
    assert b.allowed()
    assert b.blocked_until() is None


def test_daily_cap_refuses_once_the_daily_cap_is_used_in_a_day(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    start = clock.t
    # Batches of up to 150, each an hour apart: no hourly violation, but the day total climbs.
    used = 0
    while used < DAILY_CAP:
        batch = min(HOURLY_CAP, DAILY_CAP - used)
        for _ in range(batch):
            b.record()
        used += batch
        clock.t += 3601
    assert not b.allowed()
    assert b.blocked_until() == pytest.approx(start + 86400)


def test_daily_cap_frees_up_once_the_oldest_entry_is_a_day_old(tmp_path, clock, monkeypatch):
    # Small caps keep the file writes few; the window arithmetic is the same at any cap.
    monkeypatch.setattr(search_budget, "HOURLY_CAP", 5)
    monkeypatch.setattr(search_budget, "DAILY_CAP", 10)
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(2):
        for _ in range(5):
            b.record()
        clock.t += 3601
    assert not b.allowed()
    clock.t += 86401 - 3601 * 2
    assert b.allowed()


def test_record_drops_entries_older_than_24_hours(tmp_path, clock):
    path = tmp_path / "s.json"
    b = SearchBudget(str(path), now=clock)
    b.record()
    clock.t += 86401
    b.record()
    assert json.loads(path.read_text(encoding="utf-8"))["timestamps"] == [clock.t]


def test_save_is_atomic_and_leaves_no_temp_file(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    b.record()
    assert sorted(os.listdir(tmp_path)) == ["s.json", "s.json.lock"]  # the empty lock file stays


@pytest.mark.parametrize("content", ["{not json", "", "[1, 2]", '{"timestamps": "nope"}'])
def test_corrupt_ledger_starts_empty_and_never_raises(tmp_path, clock, content):
    path = tmp_path / "s.json"
    path.write_text(content, encoding="utf-8")
    b = SearchBudget(str(path), now=clock)
    assert b.allowed()
    b.record()
    assert json.loads(path.read_text(encoding="utf-8"))["timestamps"] == [clock.t]


def test_missing_ledger_starts_empty(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "does_not_exist.json"), now=clock)
    assert b.allowed()
    assert b.blocked_until() is None


def test_count_persists_across_two_instances_on_one_path(tmp_path, clock):
    path = str(tmp_path / "s.json")
    first = SearchBudget(path, now=clock)
    for _ in range(HOURLY_CAP):
        first.record()
    second = SearchBudget(path, now=clock)
    assert not second.allowed()


def test_env_override_lowers_the_hourly_cap(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "3")
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(3):
        b.record()
    assert not b.allowed()


def test_zero_is_no_longer_unlimited_it_uses_the_default_ceiling(tmp_path, clock, monkeypatch, caplog):
    # The unlimited mode was removed: 0 is rejected with a warning and the default ceiling applies.
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "0")
    monkeypatch.setenv("SPOTIFY_DAILY_CAP", "0")
    with caplog.at_level(logging.WARNING):
        b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(HOURLY_CAP):
        b.record()
    assert not b.allowed()
    assert b.blocked_until() == pytest.approx(clock.t + 3600)


@pytest.mark.parametrize("raw", ["lots", "-5", ""])
def test_invalid_env_falls_back_to_the_default(tmp_path, clock, monkeypatch, raw):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", raw)
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    for _ in range(HOURLY_CAP):
        b.record()
    assert not b.allowed()


def test_save_failure_is_logged_not_raised_and_still_counts(tmp_path, clock, caplog):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so it cannot be a directory", encoding="utf-8")
    b = SearchBudget(str(blocker / "s.json"), now=clock)
    with caplog.at_level(logging.WARNING):
        for _ in range(HOURLY_CAP):
            b.record()
    assert not b.allowed()
    assert "search budget" in caplog.text.lower()


# ── _retry_call: the budget gate ────────────────────────────────────────────

def test_exhausted_budget_refuses_search_with_zero_api_calls(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    b.record()
    monkeypatch.setattr(sc, "_search_budget", b)
    sp = _FakeSp()
    with pytest.raises(SearchBudgetExhausted):
        sc._retry_call(sp, "search", q="x")
    assert sp.search_calls == 0


def test_budget_is_checked_before_each_retry_and_each_attempt_is_counted(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    monkeypatch.setattr(sc, "_search_budget", b)
    sp = _FakeSp([_limited("2")])  # first attempt is a 429; the retry must not reach Spotify
    with pytest.raises(SearchBudgetExhausted):
        sc._retry_call(sp, "search", q="x")
    assert sp.search_calls == 1
    assert json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["timestamps"] == [clock.t]


def test_every_search_attempt_is_recorded_including_retries(tmp_path, clock, monkeypatch):
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    monkeypatch.setattr(sc, "_search_budget", b)
    sp = _FakeSp([_limited("2"), {"tracks": {"items": []}}])
    sc._retry_call(sp, "search", q="x")
    assert sp.search_calls == 2
    assert len(json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["timestamps"]) == 2


def test_a_full_search_budget_does_not_block_non_search_calls(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    b = SearchBudget(str(tmp_path / "s.json"), now=clock)
    b.record()
    monkeypatch.setattr(sc, "_search_budget", b)
    sp = _FakeSp()
    sc._retry_call(sp, "playlist", "pl")
    assert sp.playlist_calls == 1


# ── RATE-6: the call ledger budgets every non-search call ───────────────────

class _PlaylistSp:
    """playlist() plays a script: exceptions raise, anything else returns."""

    def __init__(self, script=()):
        self.script = list(script)
        self.playlist_calls = 0

    def playlist(self, *a, **k):
        self.playlist_calls += 1
        step = self.script.pop(0) if self.script else {"items": {"items": []}}
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture
def call_budget(tmp_path, clock, monkeypatch):
    b = CallBudget(str(tmp_path / "call_ledger.json"), now=clock)
    monkeypatch.setattr(sc, "_call_budget_store", b)
    return b


def test_default_call_ledger_path_and_ceilings():
    assert CALL_LEDGER_PATH == os.path.join(REPO_ROOT, "data", "call_ledger.json")
    assert CALL_HOURLY_CAP == 400
    assert search_budget.CALL_HOURLY_MAX == 800


def test_call_cap_refuses_the_next_call_once_the_hour_is_full(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_CALL_HOURLY_CAP", "3")
    b = CallBudget(str(tmp_path / "c.json"), now=clock)
    for _ in range(3):
        assert b.allowed()
        b.record()
    assert not b.allowed()
    assert b.blocked_until() == pytest.approx(clock.t + 3600)
    clock.t += 3601
    assert b.allowed()


def test_call_cap_env_above_800_is_clamped_with_a_warning(tmp_path, clock, monkeypatch, caplog):
    monkeypatch.setenv("SPOTIFY_CALL_HOURLY_CAP", "5000")
    ledger = tmp_path / "c.json"
    with caplog.at_level(logging.WARNING):
        b = CallBudget(str(ledger), now=clock)
    # 799 attempts already in the ledger, written in one go (800 locked saves took ~38s).
    # The 800th slot is a real reserve() call, so the boundary is still exercised.
    ledger.write_text(json.dumps({"timestamps": [clock.t] * 799, "folded": []}), encoding="utf-8")
    assert b.reserve()
    assert not b.allowed()
    assert "SPOTIFY_CALL_HOURLY_CAP" in caplog.text


@pytest.mark.parametrize("raw", ["0", "-1", "lots"])
def test_call_cap_rejected_env_uses_the_default_400(tmp_path, clock, monkeypatch, raw):
    monkeypatch.setenv("SPOTIFY_CALL_HOURLY_CAP", raw)
    ledger = tmp_path / "c.json"
    b = CallBudget(str(ledger), now=clock)
    # 399 attempts written in one go (400 locked saves took ~15s per case). The 400th slot is a real
    # reserve() call, so the default ceiling is still exercised at its boundary.
    ledger.write_text(json.dumps({"timestamps": [clock.t] * (CALL_HOURLY_CAP - 1), "folded": []}),
                      encoding="utf-8")
    assert b.allowed()
    assert b.reserve()
    assert not b.allowed()


def test_non_search_call_over_the_cap_raises_before_any_request(call_budget):
    for _ in range(CALL_HOURLY_CAP):
        call_budget.record()
    sp = _PlaylistSp()
    with pytest.raises(SearchBudgetExhausted):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.playlist_calls == 0


def test_every_non_search_attempt_is_recorded_including_retries(call_budget):
    sp = _PlaylistSp([_limited("2"), {"items": {"items": []}}])
    sc._retry_call(sp, "playlist", "pl")
    assert sp.playlist_calls == 2
    assert len(json.loads(open(call_budget._path, encoding="utf-8").read())["timestamps"]) == 2


def test_call_budget_is_checked_before_each_non_search_retry(call_budget):
    call_budget._ceiling = 1  # the fixture budget was built with the default; one call fills it
    sp = _PlaylistSp([_limited("2")])  # the 429 is attempt 1; the retry must not reach Spotify
    with pytest.raises(SearchBudgetExhausted):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.playlist_calls == 1


def test_a_full_call_budget_does_not_block_searches(call_budget):
    for _ in range(CALL_HOURLY_CAP):
        call_budget.record()
    sp = _FakeSp()
    sc._retry_call(sp, "search", q="x")
    assert sp.search_calls == 1


# ── BL-36: cold limit applies to searches until a search has succeeded ──────

def test_bl36_search_429s_use_the_cold_limit_after_a_playlist_get_succeeded():
    sp = _FakeSp([_limited(), _limited(), _limited(), _limited(), _limited()])
    sc._retry_call(sp, "playlist", "pl")  # a GET succeeds: _any_success is now True
    assert sc._any_success
    with pytest.raises(RateLimitAbort):
        sc._retry_call(sp, "search", q="x")
    assert sp.search_calls == sc.ABORT_CONSECUTIVE_429_COLD == 2


def test_bl36_warm_search_keeps_the_five_429_limit_once_a_search_succeeded():
    sp = _FakeSp([{"tracks": {"items": []}}] + [_limited("2")] * 5)
    sc._retry_call(sp, "search", q="x")
    assert sc._search_success
    with pytest.raises(RateLimitAbort):
        sc._retry_call(sp, "search", q="y")
    assert sp.search_calls == 1 + sc.ABORT_CONSECUTIVE_429


# ── BL-38: block ledger ─────────────────────────────────────────────────────

def test_block_then_unblock_lines_are_written(tmp_path):
    ledger = sc.BLOCK_LEDGER_PATH
    sp = _FakeSp([_limited("68167")])
    with pytest.raises(RateLimitAbort):
        sc._retry_call(sp, "search", q="x")
    rows = _lines(ledger)
    assert [r["event"] for r in rows] == ["block"]
    assert "68167" in rows[0]["reason"]
    datetime.fromisoformat(rows[0]["at"])

    sc._retry_call(_FakeSp(), "search", q="y")  # one success after the block is not enough
    assert [r["event"] for r in _lines(ledger)] == ["block"]
    sc._retry_call(_FakeSp(), "search", q="z")  # the second consecutive success
    rows = _lines(ledger)
    assert [r["event"] for r in rows] == ["block", "unblock"]
    datetime.fromisoformat(rows[1]["at"])


def test_unblock_is_written_once_not_on_every_success(tmp_path):
    ledger = sc.BLOCK_LEDGER_PATH
    with pytest.raises(RateLimitAbort):
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="x")
    sc._retry_call(_FakeSp(), "search", q="y")
    sc._retry_call(_FakeSp(), "search", q="z")
    sc._retry_call(_FakeSp(), "search", q="w")
    assert [r["event"] for r in _lines(ledger)] == ["block", "unblock"]


def test_one_success_then_a_429_writes_no_unblock_and_halves_once(tmp_path):
    ledger = sc.BLOCK_LEDGER_PATH
    budget = sc._budget()
    with pytest.raises(RateLimitAbort):
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="x")
    sc._retry_call(_FakeSp(), "search", q="y")  # one success after the block
    with pytest.raises(RateLimitAbort):
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="z")  # a block again, straight after
    assert [r["event"] for r in _lines(ledger)] == ["block", "block"]
    assert budget.caps() == (75, 200)  # halved once by the first block, not again by the second


def test_a_429_resets_the_consecutive_success_count(tmp_path):
    ledger = sc.BLOCK_LEDGER_PATH
    with pytest.raises(RateLimitAbort):
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="x")
    sc._retry_call(_FakeSp(), "search", q="a")  # success 1 of 2
    sc._retry_call(_FakeSp([_limited("2"), {"tracks": {"items": []}}]), "search", q="b")  # 429, then success: the run restarts
    assert [r["event"] for r in _lines(ledger)] == ["block"]
    sc._retry_call(_FakeSp(), "search", q="c")  # success 2 of 2 since the 429
    assert [r["event"] for r in _lines(ledger)] == ["block", "unblock"]


def test_a_playlist_success_does_not_write_an_unblock(tmp_path):
    ledger = sc.BLOCK_LEDGER_PATH
    with pytest.raises(RateLimitAbort):
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="x")
    sc._retry_call(_FakeSp(), "playlist", "pl")
    assert [r["event"] for r in _lines(ledger)] == ["block"]


def test_ledger_io_errors_never_raise(tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file", encoding="utf-8")
    monkeypatch.setattr(sc, "BLOCK_LEDGER_PATH", str(blocker / "block_ledger.jsonl"))
    with pytest.raises(RateLimitAbort):  # the abort itself still surfaces, not an OSError
        sc._retry_call(_FakeSp([_limited("68167")]), "search", q="x")
    sc._retry_call(_FakeSp(), "search", q="y")  # unblock write fails quietly


# ── Search stage: budget exhaustion ends the run as done, not error ─────────

def _golden_config():
    return {
        "spotify_client_id": "test",
        "spotify_client_secret": "test",
        "spotify_redirect_uri": "http://localhost:8888",
        "spotify_playlist_id": "test_playlist",
        "audiomirror_path": GOLDEN_LIBRARY,
    }


class _BudgetOutClient(SimulatedSpotifyClient):
    """Simulated client whose search raises SearchBudgetExhausted after `allow` searches."""

    def __init__(self, fixture_data, allow):
        super().__init__(fixture_data=fixture_data)
        self.allow = allow
        self.search_calls = 0

    def search_track(self, track):
        self.search_calls += 1
        if self.search_calls > self.allow:
            raise SearchBudgetExhausted("budget gone")
        return super().search_track(track)


class _CallBudgetOutClient(SimulatedSpotifyClient):
    """Simulated client whose playlist read raises SearchBudgetExhausted (call budget spent, RATE-9)."""

    def get_playlist_uris(self, playlist_id):
        raise SearchBudgetExhausted("Call budget used up (hourly cap); no request was sent.")


class _AddBudgetOutClient(SimulatedSpotifyClient):
    """Simulated client whose add_tracks raises SearchBudgetExhausted (call budget spent, RATE-9)."""

    refused = False

    def add_tracks(self, playlist_id, uris):
        self.refused = True
        raise SearchBudgetExhausted("Call budget used up (hourly cap); no request was sent.")


class _RemoveBudgetOutClient(SimulatedSpotifyClient):
    """Simulated client whose remove_tracks raises SearchBudgetExhausted (call budget spent, RATE-9)."""

    refused = False

    def remove_tracks(self, playlist_id, uris):
        self.refused = True
        raise SearchBudgetExhausted("Call budget used up (hourly cap); no request was sent.")


def test_call_budget_exhaustion_outside_search_ends_done_not_error(tmp_path):
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    status_path = str(tmp_path / "status.json")
    history_path = str(tmp_path / "history.json")

    run_pipeline(
        client=_CallBudgetOutClient(fixture_data=fixture),
        config=_golden_config(),
        history_store=HistoryStore(history_path),
        history_path=history_path,
        report_dir=str(tmp_path / "reports"),
        search_delay=0,
        interactive=False,
        status_path=status_path,
    )

    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["summary"]["note"] == "Search budget used up, resuming later"


def test_call_budget_exhaustion_during_add_ends_done_with_resume_note(tmp_path):
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    fixture["initial_playlist"] = []  # empty playlist, so the final add runs and is refused
    status_path = str(tmp_path / "status.json")
    history_path = str(tmp_path / "history.json")

    client = _AddBudgetOutClient(fixture_data=fixture)
    result = run_pipeline(
        client=client,
        config=_golden_config(),
        history_store=HistoryStore(history_path),
        history_path=history_path,
        report_dir=str(tmp_path / "reports"),
        search_delay=0,
        interactive=False,
        status_path=status_path,
    )

    assert client.refused, "the write under test was never reached"
    assert result["note"] == BUDGET_NOTE
    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["summary"]["note"] == BUDGET_NOTE


def test_call_budget_exhaustion_during_remove_ends_done(tmp_path):
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    # A URI no library track owns, so the plan has something to remove and remove_tracks is reached.
    fixture["initial_playlist"] = ["spotify:track:not_in_library_budget_test"]
    status_path = str(tmp_path / "status.json")
    history_path = str(tmp_path / "history.json")

    client = _RemoveBudgetOutClient(fixture_data=fixture)
    result = run_pipeline(
        client=client,
        config=_golden_config(),
        history_store=HistoryStore(history_path),
        history_path=history_path,
        report_dir=str(tmp_path / "reports"),
        search_delay=0,
        interactive=False,
        status_path=status_path,
    )

    assert client.refused, "the write under test was never reached"
    assert result["note"] == BUDGET_NOTE
    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["summary"]["note"] == BUDGET_NOTE


def test_budget_exhaustion_in_search_ends_done_with_resume_note(tmp_path, caplog):
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    fixture["initial_playlist"] = []
    client = _BudgetOutClient(fixture, allow=2)
    history_path = str(tmp_path / "history.json")
    status_path = str(tmp_path / "status.json")

    with caplog.at_level(logging.INFO):
        result = run_pipeline(
            client=client,
            config=_golden_config(),
            history_store=HistoryStore(history_path),
            history_path=history_path,
            report_dir=str(tmp_path / "reports"),
            search_delay=0,
            interactive=False,
            status_path=status_path,
        )

    assert client.search_calls == 3  # the third search raised and the stage stopped there
    assert result["queued"] == 10
    assert result["searched"] == 2  # the third was refused before it was sent
    assert "Search budget used up, resuming later" in caplog.text
    with open(history_path, "r", encoding="utf-8") as fh:
        assert len(json.load(fh)["tracks"]) == 2

    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["summary"]["note"] == "Search budget used up, resuming later"

"""Adaptive search caps: halve on a block, ramp back 25 percent per clean day, hard env ceilings.

Fakes only: a fake clock and tmp_path state files. Never touches the real data/ folder.
"""
import json
import logging
import os

import pytest

from spotify_tools import search_budget as sb
from spotify_tools import spotify_client as sc
from spotify_tools.paths import REPO_ROOT
from spotify_tools.search_budget import CAP_STATE_PATH, SEARCH_LEDGER_PATH, SearchBudget, caps_at

DAY = 86400
T0 = 1_000_000.0


class _Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def _no_env_caps(monkeypatch):
    monkeypatch.delenv("SPOTIFY_HOURLY_CAP", raising=False)
    monkeypatch.delenv("SPOTIFY_DAILY_CAP", raising=False)


@pytest.fixture
def clock():
    return _Clock()


def _read_state(tmp_path):
    with open(tmp_path / "cap_state.json", "r", encoding="utf-8") as fh:
        return json.load(fh)


def _state(hourly=20, daily=80, changed_at=T0):
    return {"hourly": hourly, "daily": daily, "changed_at": changed_at}


# ── paths ───────────────────────────────────────────────────────────────────

def test_cap_state_and_search_ledger_sit_under_repo_data():
    data = os.path.join(REPO_ROOT, "data")
    assert os.path.dirname(CAP_STATE_PATH) == data
    assert os.path.dirname(SEARCH_LEDGER_PATH) == data


# ── halving on a block ──────────────────────────────────────────────────────

def test_block_halves_both_caps_once_and_stamps_the_clock(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (150, 400)
    b.on_block()
    assert b.caps() == (75, 200)
    assert _read_state(tmp_path) == {"hourly": 75, "daily": 200, "changed_at": clock.t}


def test_repeated_blocks_halve_down_to_the_floors_and_stay_there(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    hourly, daily = [], []
    for _ in range(4):
        b.on_block()
        h, d = b.caps()
        hourly.append(h)
        daily.append(d)
    assert hourly == [75, 37, 20, 20]  # 18 would be under the 20/h floor
    assert daily == [200, 100, 80, 80]  # 50 would be under the 80/d floor


def test_a_block_halves_the_caps_in_force_not_the_ceiling(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    b.on_block()  # 75 / 200 at T0
    clock.t += 2 * DAY  # two clean days ramp 75 -> 94 -> 118 and 200 -> 250 -> 313
    assert b.caps() == (118, 313)
    b.on_block()  # halves what is in force now
    assert b.caps() == (59, 156)


def test_on_block_never_raises_when_the_state_cannot_be_written(tmp_path, clock, caplog):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so it cannot be a directory", encoding="utf-8")
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock,
                     cap_state_path=str(blocker / "cap_state.json"))
    with caplog.at_level(logging.WARNING):
        b.on_block()  # must not raise
    assert "cap state" in caplog.text.lower()
    assert b.caps() == (150, 400)  # nothing saved, so the ceilings still apply


# ── caps_at: the pure ramp ──────────────────────────────────────────────────

def test_ramp_is_25_percent_per_full_clean_day_rounded_up():
    s = _state(hourly=20, daily=80)
    assert caps_at(s, T0 + 1 * DAY) == (25, 100)
    assert caps_at(s, T0 + 2 * DAY) == (32, 125)
    assert caps_at(s, T0 + 8 * DAY) == (124, 400)


def test_ramp_reaches_the_ceilings_and_never_goes_past_them():
    s = _state(hourly=20, daily=80)
    assert caps_at(s, T0 + 9 * DAY) == (150, 400)
    assert caps_at(s, T0 + 30 * DAY) == (150, 400)


def test_a_partial_day_does_not_ramp():
    assert caps_at(_state(), T0 + DAY - 1) == (20, 80)


def test_ramp_is_a_pure_function_that_does_not_mutate_its_state():
    s = _state()
    before = dict(s)
    caps_at(s, T0 + 3 * DAY)
    assert s == before


def test_ramp_stops_at_an_env_ceiling_lower_than_the_default(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "100")
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    b.on_block()  # hourly 100 in force, halved to 50; daily 400 halved to 200
    clock.t += 3 * DAY
    assert b.caps() == (99, 392)
    clock.t += DAY
    assert b.caps() == (100, 400)  # the env ceiling holds the hourly cap at 100


def test_budget_uses_the_ramped_caps_at_call_time(tmp_path, clock):
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    b.on_block()  # hourly 75
    clock.t += DAY  # one clean day: 94 per hour
    assert b.caps() == (94, 250)
    for _ in range(93):
        b.record()
    assert b.allowed()
    b.record()
    assert not b.allowed()


# ── corrupt or unusable state means the ceilings ────────────────────────────

@pytest.mark.parametrize("content", [
    "{not json",
    "[]",
    '{"hourly": "x", "daily": 1, "changed_at": 1}',
    '{"hourly": 0, "daily": 400, "changed_at": 1}',
    '{"hourly": 75, "daily": 300}',
    '{"hourly": true, "daily": 300, "changed_at": 1}',
])
def test_unusable_cap_state_means_the_ceilings(tmp_path, clock, content):
    (tmp_path / "cap_state.json").write_text(content, encoding="utf-8")
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (150, 400)
    assert b.allowed()


# ── hard env ceilings ───────────────────────────────────────────────────────

def test_env_ceiling_below_the_hard_maximum_is_used(tmp_path, clock, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "250")
    monkeypatch.setenv("SPOTIFY_DAILY_CAP", "900")
    b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (250, 900)


def test_env_above_the_hard_maximum_is_clamped_with_a_warning(tmp_path, clock, monkeypatch, caplog):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "999")
    monkeypatch.setenv("SPOTIFY_DAILY_CAP", "5000")
    with caplog.at_level(logging.WARNING):
        b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (300, 1200)
    assert "SPOTIFY_HOURLY_CAP" in caplog.text and "SPOTIFY_DAILY_CAP" in caplog.text


@pytest.mark.parametrize("raw", ["0", "-5", "lots", ""])
def test_rejected_env_uses_the_default_ceiling_with_a_warning(tmp_path, clock, monkeypatch, caplog, raw):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", raw)
    with caplog.at_level(logging.WARNING):
        b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (150, 400)
    assert "SPOTIFY_HOURLY_CAP" in caplog.text


def test_unset_env_gives_the_defaults_with_no_warning(tmp_path, clock, caplog):
    with caplog.at_level(logging.WARNING):
        b = SearchBudget(str(tmp_path / "search_ledger.json"), now=clock)
    assert b.caps() == (150, 400)
    assert caplog.text == ""


# ── BL-38 path: the halving happens in _retry_call, once per block ──────────

def _limited():
    import spotipy
    return spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "68167"})


class _FakeSp:
    def __init__(self, script=()):
        self.script = list(script)

    def search(self, *a, **k):
        step = self.script.pop(0) if self.script else {"tracks": {"items": []}}
        if isinstance(step, Exception):
            raise step
        return step


@pytest.fixture
def clean_sc(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "_consecutive_429", 0)
    monkeypatch.setattr(sc, "_any_success", False)
    monkeypatch.setattr(sc, "_search_success", False)


def test_a_block_halves_the_caps_through_retry_call(tmp_path, clean_sc):
    budget = sc._budget()
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(_FakeSp([_limited()]), "search", q="x")
    assert budget.caps() == (75, 200)


def test_a_probe_abort_during_an_ongoing_block_does_not_halve_again(clean_sc):
    budget = sc._budget()
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(_FakeSp([_limited()]), "search", q="x")
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(_FakeSp([_limited()]), "search", q="y")
    assert budget.caps() == (75, 200)
    assert [r["event"] for r in _ledger_rows()] == ["block", "block"]


def test_a_block_after_an_unblock_halves_again(clean_sc):
    budget = sc._budget()
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(_FakeSp([_limited()]), "search", q="x")
    sc._retry_call(_FakeSp(), "search", q="ok")  # first success after the block
    sc._retry_call(_FakeSp(), "search", q="ok2")  # second consecutive success: unblock
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(_FakeSp([_limited()]), "search", q="z")
    assert budget.caps() == (37, 100)


def _ledger_rows():
    with open(sc.BLOCK_LEDGER_PATH, "r", encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]

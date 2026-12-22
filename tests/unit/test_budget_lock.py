"""The rolling ledgers and the cap state are shared by processes, so each read-modify-write is locked.

Interleaves are forced: the second writer starts inside the first one's write, after the first has read.
Fakes and tmp_path only. No network, no real data/ folder.
"""
import json
import logging
import os
import subprocess
import sys
import threading

import pytest

from spotify_tools import search_budget as sb
from spotify_tools import spotify_client as sc
from spotify_tools.paths import REPO_ROOT

NOW = 1_000_000.0


@pytest.fixture(autouse=True)
def _no_env_caps(monkeypatch):
    for name in ("SPOTIFY_HOURLY_CAP", "SPOTIFY_DAILY_CAP", "SPOTIFY_CALL_HOURLY_CAP"):
        monkeypatch.delenv(name, raising=False)


def _clock():
    return NOW


def _stamps(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)["timestamps"]


def _interleave(monkeypatch, first, second):
    """Run first(); inside its first save, start second() on another thread and give it time to finish.

    Without a lock second() completes there and first() then overwrites it. With a lock second()
    cannot finish until first() is done. Either way the outcome does not depend on timing.
    """
    real_write = sb.atomic_write_json
    errors = []

    def run_second():
        try:
            second()
        except BaseException as e:  # surfaced on the test thread below
            errors.append(e)

    other = threading.Thread(target=run_second, daemon=True)
    started = []

    def write(path, data, *args, **kwargs):
        if not started:
            started.append(True)
            other.start()
            other.join(0.5)
        real_write(path, data, *args, **kwargs)

    monkeypatch.setattr(sb, "atomic_write_json", write)
    first()
    other.join(10)
    assert started and not other.is_alive()
    assert not errors


@pytest.mark.parametrize("cls", [sb.SearchBudget, sb.CallBudget])
def test_two_writers_on_one_ledger_lose_no_record(tmp_path, monkeypatch, cls):
    path = str(tmp_path / "ledger.json")
    a, b = cls(path, now=_clock), cls(path, now=_clock)
    _interleave(monkeypatch, a.record, b.record)
    assert _stamps(path) == [NOW, NOW]


def test_two_blocks_at_once_both_halve_the_caps(tmp_path, monkeypatch):
    path = str(tmp_path / "s.json")
    a, b = sb.SearchBudget(path, now=_clock), sb.SearchBudget(path, now=_clock)
    _interleave(monkeypatch, a.on_block, b.on_block)
    assert a.caps() == (sb.HOURLY_CAP // 4, sb.DAILY_CAP // 4)


_HOLDER = """
import sys, time
from spotify_tools import search_budget as sb
from spotify_tools import spotify_client as sc
with sb._file_lock(sys.argv[1]) as held:
    print("held" if held else "not held", flush=True)
    time.sleep(60)
"""


def _start_holder(path):
    env = dict(os.environ, PYTHONPATH=os.path.join(REPO_ROOT, "src"))
    child = subprocess.Popen([sys.executable, "-c", _HOLDER, path], stdout=subprocess.PIPE, text=True, env=env)
    assert child.stdout.readline().strip() == "held"
    return child


def _stop(child):
    child.kill()
    child.wait(10)
    child.stdout.close()


def test_a_lock_held_by_another_process_is_respected_and_freed_when_it_is_killed(tmp_path, monkeypatch):
    path = str(tmp_path / "s.json")
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.2)
    child = _start_holder(path)
    try:
        with sb._file_lock(path) as held:
            assert not held
    finally:
        _stop(child)
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 10)
    with sb._file_lock(path) as held:
        assert held


def test_record_without_the_lock_is_kept_on_disk_and_seen_by_others(tmp_path, monkeypatch, caplog):
    path = str(tmp_path / "s.json")
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "2")
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.05)
    a, b = sb.SearchBudget(path, now=_clock), sb.SearchBudget(path, now=_clock)
    a.record()
    with sb._file_lock(path) as held, caplog.at_level(logging.WARNING):
        assert held
        a.record()
        assert _stamps(path) == [NOW]  # the shared ledger is never written without the lock
        assert not b.allowed()         # yet another instance counts the attempt
    assert "search budget" in caplog.text.lower()
    b.record()                         # the next locked save folds the spilled record in
    assert _stamps(path) == [NOW, NOW, NOW]
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".pending")]


def test_a_failed_replace_still_leaves_the_record_on_disk(tmp_path, monkeypatch):
    path = str(tmp_path / "s.json")
    real_write = sb.atomic_write_json

    def write(target, data, *args, **kwargs):
        if target == path:
            raise PermissionError("in use")
        real_write(target, data, *args, **kwargs)

    monkeypatch.setattr(sb, "atomic_write_json", write)
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    sb.SearchBudget(path, now=_clock).record()
    assert not sb.SearchBudget(path, now=_clock).allowed()


def test_a_block_is_saved_even_when_the_lock_cannot_be_taken(tmp_path, monkeypatch, caplog):
    b = sb.SearchBudget(str(tmp_path / "s.json"), now=_clock)
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.05)
    with sb._file_lock(str(tmp_path / "cap_state.json")) as held, caplog.at_level(logging.WARNING):
        assert held
        b.on_block()
    assert b.caps() == (sb.HOURLY_CAP // 2, sb.DAILY_CAP // 2)
    assert "cap state" in caplog.text.lower()


def test_a_pending_file_that_cannot_be_removed_is_folded_once(tmp_path, monkeypatch):
    path = str(tmp_path / "s.json")
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.05)
    # One attempt lands in a pending file because the lock is held elsewhere.
    with sb._file_lock(path) as held:
        assert held
        sb.SearchBudget(path, now=_clock).record()
    real_remove = os.remove

    def remove(target, *args, **kwargs):
        if ".pending" in os.path.basename(target):
            raise PermissionError("in use")
        real_remove(target, *args, **kwargs)

    monkeypatch.setattr(sb.os, "remove", remove)
    # Five more attempts, each a locked save that folds the same undeletable pending file in again.
    for _ in range(5):
        sb.SearchBudget(path, now=_clock).record()
    assert len(_stamps(path)) == 6
    assert len(sb.SearchBudget(path, now=_clock)._read()) == 6


# -- reserve: the check and the record are one step --

@pytest.mark.parametrize("method, budget_attr, env", [
    ("search", "_search_budget", "SPOTIFY_HOURLY_CAP"),
    ("playlist", "_call_budget_store", "SPOTIFY_CALL_HOURLY_CAP"),
])
def test_a_second_caller_cannot_take_the_last_slot_while_the_first_call_is_in_flight(
        tmp_path, monkeypatch, method, budget_attr, env):
    monkeypatch.setenv(env, "2")
    path = str(tmp_path / "ledger.json")
    cls = sb.SearchBudget if method == "search" else sb.CallBudget
    cls(path, now=_clock).record()  # one slot left
    monkeypatch.setattr(sc, budget_attr, cls(path, now=_clock))
    sent, refused = [], []

    class Sp:
        """The first request starts a second caller (its own budget instance) before it returns."""

        def _request(self, *args, **kwargs):
            sent.append(True)
            if len(sent) == 1:
                monkeypatch.setattr(sc, budget_attr, cls(path, now=_clock))
                try:
                    sc._retry_call(self, method)
                except sb.SearchBudgetExhausted:
                    refused.append(True)
            return {}

        search = playlist = _request

    sc._retry_call(Sp(), method)
    assert (len(sent), len(refused)) == (1, 1)
    assert _stamps(path) == [NOW, NOW]


@pytest.mark.parametrize("cls, env", [
    (sb.SearchBudget, "SPOTIFY_HOURLY_CAP"), (sb.CallBudget, "SPOTIFY_CALL_HOURLY_CAP"),
])
def test_two_reservations_at_once_get_one_slot_between_them(tmp_path, monkeypatch, cls, env):
    monkeypatch.setenv(env, "1")
    path = str(tmp_path / "ledger.json")
    a, b = cls(path, now=_clock), cls(path, now=_clock)
    got = []
    _interleave(monkeypatch, lambda: got.append(a.reserve()), lambda: got.append(b.reserve()))
    assert sorted(got) == [False, True]
    assert _stamps(path) == [NOW]


def test_a_search_reservation_without_the_lock_is_refused_and_recorded_nowhere(tmp_path, monkeypatch, caplog):
    path = str(tmp_path / "s.json")
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "2")
    monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.05)
    a, b = sb.SearchBudget(path, now=_clock), sb.SearchBudget(path, now=_clock)
    a.record()
    with sb._file_lock(path) as held, caplog.at_level(logging.WARNING):
        assert held
        assert a.reserve() is False    # no slot without the ledger lock: the caller treats it as exhausted
        assert _stamps(path) == [NOW]  # nothing recorded, not even beside the ledger
    assert [n for n in os.listdir(tmp_path) if n.endswith(".pending")] == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "search budget ledger" in warnings[0].getMessage().lower()
    assert b.allowed()                 # the refused attempt was never counted by anyone


def test_a_reservation_whose_ledger_save_fails_is_spilled_before_the_lock_is_freed(tmp_path, monkeypatch):
    path = str(tmp_path / "s.json")
    real_write = sb.atomic_write_json
    lock_free = []

    def write(target, data, *args, **kwargs):
        if target == path:
            raise PermissionError("in use")
        monkeypatch.setattr(sb, "LOCK_TIMEOUT_S", 0.0)
        with sb._file_lock(path) as held:
            lock_free.append(held)
        real_write(target, data, *args, **kwargs)

    monkeypatch.setattr(sb, "atomic_write_json", write)
    assert sb.SearchBudget(path, now=_clock).reserve()
    assert lock_free == [False]
    assert len(sb.SearchBudget(path, now=_clock)._read()) == 1


# -- an existing ledger that cannot be read is never rewritten --

FULL_LEDGER = json.dumps({"timestamps": [NOW - 10], "folded": []})


def _unreadable_ledger(tmp_path, monkeypatch):
    """A ledger file that exists with one attempt in it, and a read of it that fails with OSError."""
    path = str(tmp_path / "s.json")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(FULL_LEDGER)
    real_open = open

    def open_ledger(target, *args, **kwargs):
        if os.path.abspath(str(target)) == os.path.abspath(path):
            raise PermissionError("locked by another program")
        return real_open(target, *args, **kwargs)

    monkeypatch.setattr(sb, "open", open_ledger, raising=False)
    return path


def test_reserve_refuses_when_the_existing_ledger_cannot_be_read_and_leaves_it_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    path = _unreadable_ledger(tmp_path, monkeypatch)
    assert sb.SearchBudget(path, now=_clock).reserve() is False
    monkeypatch.undo()
    with open(path, "r", encoding="utf-8") as fh:
        assert fh.read() == FULL_LEDGER
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".pending")]


def test_record_on_an_unreadable_ledger_keeps_the_ledger_and_spills_the_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    path = _unreadable_ledger(tmp_path, monkeypatch)
    sb.SearchBudget(path, now=_clock).record()
    monkeypatch.undo()
    with open(path, "r", encoding="utf-8") as fh:
        assert fh.read() == FULL_LEDGER
    pending = [n for n in os.listdir(tmp_path) if n.endswith(".pending")]
    assert len(pending) == 1
    with open(os.path.join(tmp_path, pending[0]), "r", encoding="utf-8") as fh:
        assert json.load(fh)["timestamps"] == [NOW]


def test_a_missing_ledger_still_counts_as_empty_and_reserve_succeeds(tmp_path, monkeypatch):
    monkeypatch.setenv("SPOTIFY_HOURLY_CAP", "1")
    path = str(tmp_path / "s.json")
    assert sb.SearchBudget(path, now=_clock).reserve() is True
    assert _stamps(path) == [NOW]

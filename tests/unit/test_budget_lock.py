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

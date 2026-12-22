"""Single-run lock (run_lock.py) and main's refusal when a live run holds data/run.lock.

Never kills a process. The dead pid comes from a child this test started and waited for.
No network: RealSpotifyClient and run_pipeline are replaced by recorders.
"""
import json
import os
import subprocess
import sys
import time

import pytest

from spotify_tools import main as main_mod
from spotify_tools import run_lock
from spotify_tools import spotify_client


def _dead_pid():
    proc = subprocess.Popen([sys.executable, "-V"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc.wait()
    return proc.pid


def _write_lock(path, pid, epoch=None):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"pid": pid, "epoch": time.time() if epoch is None else epoch}, fh)


def _read_lock(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


# ── acquire and release ─────────────────────────────────────────────────────

def test_acquire_creates_the_lock_with_our_pid_and_an_epoch(tmp_path):
    path = tmp_path / "run.lock"
    assert run_lock.acquire(str(path)) is True
    data = _read_lock(path)
    assert data["pid"] == os.getpid()
    assert abs(data["epoch"] - time.time()) < 60


def test_second_acquire_is_refused_while_the_holder_is_alive(tmp_path):
    path = str(tmp_path / "run.lock")
    assert run_lock.acquire(path) is True
    assert run_lock.acquire(path) is False


def test_dead_holder_is_taken_over(tmp_path):
    path = tmp_path / "run.lock"
    _write_lock(path, _dead_pid())
    assert run_lock.acquire(str(path)) is True
    assert _read_lock(path)["pid"] == os.getpid()


def test_a_fresh_live_lock_is_kept_even_at_five_hours(tmp_path):
    path = tmp_path / "run.lock"
    _write_lock(path, os.getpid(), epoch=time.time() - 5 * 3600)
    assert run_lock.acquire(str(path)) is False


def test_a_lock_older_than_six_hours_is_taken_over_even_if_its_pid_is_alive(tmp_path):
    path = tmp_path / "run.lock"
    _write_lock(path, os.getpid(), epoch=time.time() - 6 * 3600 - 60)
    assert run_lock.acquire(str(path)) is True


def test_stale_takeover_never_removes_a_live_lock_that_appears_mid_takeover(tmp_path, monkeypatch):
    # Run A reads a dead holder's lock. Before A removes it, run B takes over and holds a live lock.
    path = tmp_path / "run.lock"
    _write_lock(path, _dead_pid())
    real_holder = run_lock._holder
    b_epoch = time.time() - 10
    raced = []

    def racing_holder(p):
        holder = real_holder(p)
        if p == str(path) and not raced:
            raced.append(True)
            _write_lock(path, os.getpid(), epoch=b_epoch)  # B's live lock lands after A's read
        return holder

    monkeypatch.setattr(run_lock, "_holder", racing_holder)
    assert run_lock.acquire(str(path)) is False
    assert _read_lock(path) == {"pid": os.getpid(), "epoch": b_epoch}  # B's live lock survives
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run.lock"]  # no takeover leftovers


@pytest.mark.parametrize("content", ["", "not json", "[1, 2]", '{"pid": "x", "epoch": 1}'])
def test_an_unreadable_lock_is_taken_over(tmp_path, content):
    path = tmp_path / "run.lock"
    path.write_text(content, encoding="utf-8")
    assert run_lock.acquire(str(path)) is True


def test_release_removes_our_own_lock(tmp_path):
    path = tmp_path / "run.lock"
    assert run_lock.acquire(str(path)) is True
    run_lock.release(str(path))
    assert not path.exists()


def test_release_leaves_a_lock_that_holds_another_pid(tmp_path):
    path = tmp_path / "run.lock"
    _write_lock(path, _dead_pid())
    run_lock.release(str(path))
    assert path.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="the no-os.kill rule is about Windows")
def test_liveness_check_never_calls_os_kill_on_windows(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("os.kill must not be called on Windows")
    monkeypatch.setattr(os, "kill", boom)
    path = tmp_path / "run.lock"
    _write_lock(path, os.getpid())
    assert run_lock.acquire(str(path)) is False


# ── main: a real run refuses cleanly and releases its own lock ──────────────

def _patch_main(monkeypatch, tmp_path, lock_path, calls):
    status = tmp_path / "status.json"
    monkeypatch.setattr(main_mod, "LOCK_PATH", str(lock_path))
    monkeypatch.setattr(main_mod, "HISTORY_PATH", str(tmp_path / "history.json"))
    monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: str(tmp_path / "run.log"))
    monkeypatch.setattr(main_mod, "load_config", lambda path: {"spotify_client_id": "x"})
    monkeypatch.setattr(main_mod, "validate_config", lambda cfg: [])
    monkeypatch.setattr(sys, "argv", ["main", "--no-prompt", "--status-file", str(status)])
    monkeypatch.setattr(spotify_client, "RealSpotifyClient", lambda cfg: calls.append("client") or object())
    return status


def test_main_refuses_with_no_api_call_when_a_live_run_holds_the_lock(tmp_path, monkeypatch, capsys):
    lock = tmp_path / "run.lock"
    _write_lock(lock, os.getpid())
    calls = []
    status = _patch_main(monkeypatch, tmp_path, lock, calls)
    monkeypatch.setattr(main_mod, "run_pipeline", lambda **kw: calls.append("pipeline"))

    main_mod.main()

    assert calls == []  # no Spotify client, no pipeline, so no API call
    assert not status.exists()  # the live run's status file is not clobbered
    assert _read_lock(lock)["pid"] == os.getpid()  # and the live lock is not removed
    assert "already" in capsys.readouterr().out.lower()


def test_a_real_run_releases_its_lock_even_when_the_pipeline_raises(tmp_path, monkeypatch):
    lock = tmp_path / "run.lock"
    calls = []
    _patch_main(monkeypatch, tmp_path, lock, calls)

    def boom(**kwargs):
        calls.append("pipeline")
        raise RuntimeError("boom")
    monkeypatch.setattr(main_mod, "run_pipeline", boom)

    with pytest.raises(RuntimeError, match="boom"):
        main_mod.main()
    assert calls == ["client", "pipeline"]
    assert not lock.exists()

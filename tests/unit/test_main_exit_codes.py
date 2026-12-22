"""Config failures in main() must exit non-zero with a readable message.

A run that fails (library, auth, playlist read, rate-limit abort, connect) must also exit 1.
A clean run, a dry run and a run with nothing to do exit 0.
"""
import importlib
import os
import sys

import pytest

from spotify_tools import spotify_client
from spotify_tools.paths import REPO_ROOT
from spotify_tools.spotify_client import RateLimitAbort
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.sync_status import read_status

main_mod = importlib.import_module("spotify_tools.main")

GOLDEN_LIBRARY = os.path.join(REPO_ROOT, "tests", "fixtures", "golden_library")


def _argv(monkeypatch):
    monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: "run.log")
    monkeypatch.setattr(sys, "argv", ["main", "--no-prompt"])


def test_main_missing_config_exits_nonzero(monkeypatch, capsys):
    _argv(monkeypatch)
    monkeypatch.setattr(main_mod, "load_config", lambda path: {})
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    assert "Config not found" in capsys.readouterr().out


def test_main_missing_keys_exits_nonzero(monkeypatch, capsys):
    _argv(monkeypatch)
    monkeypatch.setattr(main_mod, "load_config", lambda path: {"spotify_client_id": ""})
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    assert "Config missing keys" in capsys.readouterr().out


def test_main_malformed_config_json_exits_nonzero_with_readable_message(monkeypatch, capsys, tmp_path):
    _argv(monkeypatch)
    bad = tmp_path / "config.json"
    bad.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(main_mod, "CONFIG_PATH", str(bad))
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    out = capsys.readouterr().out
    assert "not valid JSON" in out
    assert str(bad) in out
    assert "JSONDecodeError" not in out


def _golden_config(library):
    return {
        "spotify_client_id": "test",
        "spotify_client_secret": "test",
        "spotify_redirect_uri": "http://localhost:8888",
        "spotify_playlist_id": "test_playlist",
        "audiomirror_path": library,
    }


def _run_main(monkeypatch, tmp_path, *argv, library=GOLDEN_LIBRARY):
    """Run main() with every data path under tmp_path. Returns the exit code (0 when main returns)."""
    monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: str(tmp_path / "run.log"))
    monkeypatch.setattr(main_mod, "load_config", lambda path: _golden_config(library))
    monkeypatch.setattr(main_mod, "validate_config", lambda cfg: [])
    monkeypatch.setattr(main_mod, "HISTORY_PATH", str(tmp_path / "history.json"))
    monkeypatch.setattr(main_mod, "REPORT_DIR", str(tmp_path / "reports"))
    monkeypatch.setattr(main_mod, "LOCK_PATH", str(tmp_path / "run.lock"))
    monkeypatch.setattr(main_mod, "SEARCH_DELAY_S", 0)
    monkeypatch.setattr(sys, "argv", ["main", "--no-prompt", *argv])
    try:
        main_mod.main()
    except SystemExit as e:
        return e.code
    return 0


def test_clean_simulated_run_exits_zero(monkeypatch, tmp_path):
    assert _run_main(monkeypatch, tmp_path, "--simulate") == 0


def test_missing_library_run_exits_nonzero(monkeypatch, tmp_path):
    missing = str(tmp_path / "no_such_library")
    assert _run_main(monkeypatch, tmp_path, "--simulate", library=missing) == 1


def test_auth_failure_run_exits_nonzero_and_writes_error_status(monkeypatch, tmp_path):
    def boom(self):
        raise RuntimeError("token expired")
    monkeypatch.setattr(SimulatedSpotifyClient, "current_user", boom)
    status = tmp_path / "status.json"
    assert _run_main(monkeypatch, tmp_path, "--simulate", "--status-file", str(status)) == 1
    assert read_status(str(status))["state"] == "error"


def test_playlist_read_failure_run_exits_nonzero(monkeypatch, tmp_path):
    def boom(self, playlist_id):
        raise RuntimeError("playlist 404")
    monkeypatch.setattr(SimulatedSpotifyClient, "get_playlist_uris", boom)
    assert _run_main(monkeypatch, tmp_path, "--simulate") == 1


def test_rate_limit_abort_run_exits_nonzero_and_writes_error_status(monkeypatch, tmp_path):
    def throttled(self, track):
        raise RateLimitAbort("Retry-After 3600s")
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", throttled)
    status = tmp_path / "status.json"
    assert _run_main(monkeypatch, tmp_path, "--simulate", "--status-file", str(status)) == 1
    assert read_status(str(status))["error"] == "Retry-After 3600s"


def test_rate_limit_abort_with_empty_message_exits_nonzero(monkeypatch, tmp_path):
    def throttled(self, track):
        raise RateLimitAbort("")
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", throttled)
    status = tmp_path / "status.json"
    assert _run_main(monkeypatch, tmp_path, "--simulate", "--status-file", str(status)) == 1
    assert read_status(str(status))["state"] == "error"


def _run_real_path_on_simulator(monkeypatch, tmp_path, *argv, library=GOLDEN_LIBRARY):
    """A real (non-simulated) run whose Spotify client is the offline simulator, so no network is used."""
    fixture = os.path.join(REPO_ROOT, "tests", "fixtures", "golden_spotify_responses.json")
    monkeypatch.setattr(spotify_client, "RealSpotifyClient",
                        lambda cfg: SimulatedSpotifyClient(fixture_path=fixture))
    monkeypatch.setattr(main_mod, "_pause", lambda prompt: None)
    return _run_main(monkeypatch, tmp_path, *argv, library=library)


def test_every_search_failing_exits_nonzero_and_writes_error_status(monkeypatch, tmp_path):
    def every_search_raises(self, track):
        raise RuntimeError("search 500")
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", every_search_raises)
    status = tmp_path / "status.json"
    assert _run_real_path_on_simulator(monkeypatch, tmp_path, "--status-file", str(status)) == 1
    assert read_status(str(status))["state"] == "error"


def test_the_only_searched_track_failing_exits_zero(monkeypatch, tmp_path):
    """One track that always errors must not fail every later run."""
    def raises(self, track):
        raise RuntimeError("search 500")
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", raises)
    library = tmp_path / "lib"
    library.mkdir()
    (library / "a.xml").write_text(
        "<Track><Title>One</Title><Artists>Band</Artists><Album>A</Album><Year>2024</Year></Track>", encoding="utf-8")
    status = tmp_path / "status.json"
    assert _run_real_path_on_simulator(monkeypatch, tmp_path, "--status-file", str(status),
                                       library=str(library)) == 0
    assert read_status(str(status))["state"] == "done"


def test_some_searches_failing_exits_zero(monkeypatch, tmp_path):
    original = SimulatedSpotifyClient.search_track
    calls = {"n": 0}

    def first_raises_rest_work(self, track):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("one search 500")
        return original(self, track)
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", first_raises_rest_work)
    assert _run_real_path_on_simulator(monkeypatch, tmp_path) == 0
    assert calls["n"] > 1


def test_dry_run_with_every_search_failing_still_exits_zero(monkeypatch, tmp_path):
    def every_search_raises(self, track):
        raise RuntimeError("search 500")
    monkeypatch.setattr(SimulatedSpotifyClient, "search_track", every_search_raises)
    assert _run_main(monkeypatch, tmp_path, "--simulate") == 0


def test_spotify_connect_failure_exits_nonzero_and_releases_lock(monkeypatch, tmp_path):
    def no_client(cfg):
        raise RuntimeError("bad client secret")
    monkeypatch.setattr(spotify_client, "RealSpotifyClient", no_client)
    assert _run_main(monkeypatch, tmp_path) == 1
    assert not (tmp_path / "run.lock").exists()

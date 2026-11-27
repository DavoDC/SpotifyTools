"""Tests for the sync status file (sync_status) and its run_pipeline wiring.

Status-file cases use pytest's tmp_path. Pipeline cases run the golden fixture
through SimulatedSpotifyClient only: no network, no real Spotify auth.
"""

import json
import os
from unittest.mock import patch

import pytest

from spotify_tools import PUBLIC_API, sync_status
from spotify_tools.main import _status_file_from_argv, run_pipeline
from spotify_tools.history_store import HistoryStore
from spotify_tools.paths import REPO_ROOT
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.sync_status import DEFAULT_STATUS_PATH, read_status, write_status

FIXTURES_DIR = os.path.join(REPO_ROOT, "tests", "fixtures")
GOLDEN_LIBRARY = os.path.join(FIXTURES_DIR, "golden_library")
GOLDEN_RESPONSES = os.path.join(FIXTURES_DIR, "golden_spotify_responses.json")


# ── write_status / read_status ───────────────────────────────────────────────

def test_roundtrip_keeps_every_field(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="running", stage="search", done=3, total=10,
                 started_at="2026-11-27T10:00:00", summary=None, error=None,
                 log_file="run.log")
    got = read_status(path)
    assert set(got) == set(sync_status.STATUS_FIELDS)
    assert got["state"] == "running"
    assert got["stage"] == "search"
    assert (got["done"], got["total"]) == (3, 10)
    assert got["started_at"] == "2026-11-27T10:00:00"
    assert isinstance(got["updated_at"], str) and got["updated_at"]
    assert got["summary"] is None and got["error"] is None
    assert got["log_file"] == "run.log"


def test_defaults_fill_missing_fields(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="done")
    got = read_status(path)
    assert got["stage"] == "" and got["done"] == 0 and got["total"] == 0
    assert got["summary"] is None and got["error"] is None and got["log_file"] is None
    assert got["started_at"] and got["updated_at"]


def test_non_ascii_text_roundtrips_as_utf8(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="error", stage="Café", error="Beyoncé failed")
    assert read_status(path)["error"] == "Beyoncé failed"
    with open(path, "rb") as fh:
        assert "Café".encode("utf-8") in fh.read()


def test_summary_dict_roundtrips(tmp_path):
    path = str(tmp_path / "status.json")
    counts = {"library_total": 10, "added": 5, "report_path": "r.md"}
    write_status(path, state="done", summary=counts)
    assert read_status(path)["summary"] == counts


def test_unknown_state_is_rejected(tmp_path):
    path = str(tmp_path / "status.json")
    with pytest.raises(ValueError):
        write_status(path, state="almost")
    assert not os.path.exists(path)


def test_unknown_field_is_rejected(tmp_path):
    path = str(tmp_path / "status.json")
    with pytest.raises(TypeError):
        write_status(path, state="running", bogus=1)
    assert not os.path.exists(path)


def test_write_creates_parent_directory(tmp_path):
    path = str(tmp_path / "nested" / "deeper" / "status.json")
    write_status(path, state="running")
    assert read_status(path)["state"] == "running"


def test_write_leaves_no_temp_file(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="running")
    write_status(path, state="done")
    assert sorted(os.listdir(tmp_path)) == ["status.json"]


def test_failed_replace_keeps_old_file_and_removes_temp(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="running", stage="old")
    with patch("spotify_tools.sync_status.os.replace", side_effect=OSError("disk gone")):
        with pytest.raises(OSError):
            write_status(path, state="done", stage="new")
    assert read_status(path)["stage"] == "old"
    assert sorted(os.listdir(tmp_path)) == ["status.json"]


def test_unserialisable_value_keeps_old_file_and_removes_temp(tmp_path):
    path = str(tmp_path / "status.json")
    write_status(path, state="running", stage="old")
    with pytest.raises(TypeError):
        write_status(path, state="done", summary={"bad": object()})
    assert read_status(path)["stage"] == "old"
    assert sorted(os.listdir(tmp_path)) == ["status.json"]


def test_read_missing_file_is_never(tmp_path):
    assert read_status(str(tmp_path / "absent.json")) == {"state": "never"}


def test_read_corrupt_file_is_unreadable(tmp_path):
    path = tmp_path / "status.json"
    path.write_bytes(b"{not json")
    assert read_status(str(path)) == {"state": "unreadable"}


def test_read_non_object_json_is_unreadable(tmp_path):
    path = tmp_path / "status.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_status(str(path)) == {"state": "unreadable"}


def test_default_status_path_is_under_repo_data():
    assert DEFAULT_STATUS_PATH == os.path.join(REPO_ROOT, "data", "sync_status.json")


def test_new_names_are_public():
    for name in ("write_status", "read_status", "DEFAULT_STATUS_PATH"):
        assert name in PUBLIC_API


# ── --status-file flag parsing ───────────────────────────────────────────────

def test_status_flag_absent_means_no_status_file():
    assert _status_file_from_argv(["prog"]) is None


def test_status_flag_without_value_uses_default():
    assert _status_file_from_argv(["prog", "--status-file"]) == DEFAULT_STATUS_PATH
    assert _status_file_from_argv(["prog", "--status-file", "--no-prompt"]) == DEFAULT_STATUS_PATH


def test_status_flag_with_value_uses_value():
    assert _status_file_from_argv(["prog", "--status-file", "x.json"]) == "x.json"


# ── run_pipeline wiring ──────────────────────────────────────────────────────

def _golden_config(library=GOLDEN_LIBRARY):
    return {
        "spotify_client_id": "test",
        "spotify_client_secret": "test",
        "spotify_redirect_uri": "http://localhost:8888",
        "spotify_playlist_id": "test_playlist",
        "audiomirror_path": library,
    }


def _run(tmp_path, status_path, library=GOLDEN_LIBRARY, client=None):
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    if client is None:
        client = SimulatedSpotifyClient(fixture_data=fixture)
    store = HistoryStore(str(tmp_path / "history.json"))
    return run_pipeline(
        client=client,
        config=_golden_config(library),
        history_store=store,
        history_path=str(tmp_path / "history.json"),
        report_dir=str(tmp_path / "reports"),
        search_delay=0,
        interactive=False,
        status_path=status_path,
    )


def test_pipeline_writes_done_status_with_summary(tmp_path):
    status_path = str(tmp_path / "status.json")
    result = _run(tmp_path, status_path)
    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None
    assert status["summary"] == {k: v for k, v in result.items()
                                 if k not in ("history", "playlist_uris")}
    assert status["summary"]["library_total"] == 10
    assert status["summary"]["added"] == 5
    assert status["started_at"] and status["updated_at"]


def test_pipeline_reports_search_progress_every_ten(tmp_path):
    status_path = str(tmp_path / "status.json")
    calls = []
    real_write = sync_status.write_status

    def spy(path, **fields):
        calls.append(fields)
        return real_write(path, **fields)

    with patch("spotify_tools.main.write_status", side_effect=spy):
        result = _run(tmp_path, status_path)

    searched = result["searched"]
    progress = [c for c in calls if c.get("stage") == "search"
                and c.get("state") == "running" and c.get("done", 0) > 0]
    assert progress, "no search progress written"
    assert all(c["total"] == searched for c in progress)
    assert [c["done"] for c in progress] == list(range(10, searched + 1, 10))
    stages = [c["stage"] for c in calls if c.get("state") == "running"]
    assert "parse_library" in stages and "reconcile" in stages


def test_early_error_writes_error_state(tmp_path):
    status_path = str(tmp_path / "status.json")
    missing_library = str(tmp_path / "no_such_library")
    result = _run(tmp_path, status_path, library=missing_library)
    assert result == {"error": "no tracks found"}
    status = read_status(status_path)
    assert status["state"] == "error"
    assert status["error"] == "no tracks found"
    assert status["summary"] is None


def test_exception_writes_error_state_then_reraises(tmp_path):
    status_path = str(tmp_path / "status.json")
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        client = SimulatedSpotifyClient(fixture_data=json.load(fh))
    with patch.object(client, "find_duplicates", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError, match="boom"):
            _run(tmp_path, status_path, client=client)
    status = read_status(status_path)
    assert status["state"] == "error"
    assert status["error"] == "boom"


def test_no_status_path_writes_nothing(tmp_path):
    result = _run(tmp_path, None)
    assert result["added"] == 5
    assert not os.path.exists(tmp_path / "status.json")

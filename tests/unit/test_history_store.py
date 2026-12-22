"""Tests for src/history_store.py - atomic writes, backup, migration, schema."""

import json
import logging
import os
import tempfile

import pytest

from spotify_tools.history_store import HistoryStore, CURRENT_VERSION


# ── Helpers ──────────────────────────────────────────────────────────────────

def _tmp_path():
    """Return a temp file path (not created)."""
    d = tempfile.mkdtemp()
    return os.path.join(d, "history.json")


def _v1_history():
    """Sample v1 format history (flat dict, no version key)."""
    return {
        "Eminem|Lose Yourself": {
            "state": "added",
            "track": "Eminem - Lose Yourself",
            "spotify_uri": "spotify:track:abc123",
            "decided_at": "2026-03-10T15:38:48.159954",
        },
        "Unknown|Ghost": {
            "state": "unmatched",
            "track": "Unknown - Ghost",
            "spotify_uri": None,
            "decided_at": "2026-03-10T16:00:00.000000",
        },
    }


def _v2_history(tracks=None):
    """Sample v2 format history."""
    if tracks is None:
        tracks = {
            "Eminem|Lose Yourself": {
                "state": "added",
                "display": "Eminem - Lose Yourself",
                "spotify_uri": "spotify:track:abc123",
                "spotify_id": "abc123",
                "match_confidence": "exact",
                "search_attempts": 1,
                "first_seen": "2026-03-10T15:00:00",
                "last_updated": "2026-03-10T15:38:48",
                "source_file": None,
            }
        }
    return {"version": CURRENT_VERSION, "tracks": tracks}


# ── load ─────────────────────────────────────────────────────────────────────

def test_load_returns_empty_v2_when_no_file():
    store = HistoryStore("/nonexistent/path/history.json")
    result = store.load()
    assert result["version"] == CURRENT_VERSION
    assert result["tracks"] == {}


def test_load_reads_v2_format():
    path = _tmp_path()
    with open(path, "w") as f:
        json.dump(_v2_history(), f)

    store = HistoryStore(path)
    result = store.load()

    assert result["version"] == CURRENT_VERSION
    assert "Eminem|Lose Yourself" in result["tracks"]
    assert result["tracks"]["Eminem|Lose Yourself"]["spotify_id"] == "abc123"


def test_load_migrates_v1_to_v2():
    path = _tmp_path()
    with open(path, "w") as f:
        json.dump(_v1_history(), f)

    store = HistoryStore(path)
    result = store.load()

    assert result["version"] == CURRENT_VERSION
    assert "Eminem|Lose Yourself" in result["tracks"]
    entry = result["tracks"]["Eminem|Lose Yourself"]
    assert entry["state"] == "added"
    assert entry["spotify_uri"] == "spotify:track:abc123"
    assert entry["spotify_id"] == "abc123"
    assert entry["search_attempts"] == 1
    assert entry["display"] == "Eminem - Lose Yourself"


def test_load_migrates_v1_unmatched():
    path = _tmp_path()
    with open(path, "w") as f:
        json.dump(_v1_history(), f)

    store = HistoryStore(path)
    result = store.load()

    entry = result["tracks"]["Unknown|Ghost"]
    assert entry["state"] == "unmatched"
    assert entry["spotify_uri"] is None
    assert entry["spotify_id"] is None


def test_load_keeps_entries_of_versionless_v2_file():
    """A file with "tracks" but no "version" is v2 missing its key: keep every entry."""
    path = _tmp_path()
    tracks = _v2_history()["tracks"]
    with open(path, "w") as f:
        json.dump({"tracks": tracks}, f)

    result = HistoryStore(path).load()

    assert result["version"] == CURRENT_VERSION
    assert result["tracks"] == tracks


def test_load_versionless_v2_keeps_bare_entry():
    path = _tmp_path()
    with open(path, "w") as f:
        json.dump({"tracks": {"Band|Song": {"state": "added", "spotify_uri": "spotify:track:1"}}}, f)

    result = HistoryStore(path).load()

    assert result["tracks"] == {"Band|Song": {"state": "added", "spotify_uri": "spotify:track:1"}}


def test_load_versionless_v2_keeps_top_level_markers():
    """Every top-level key of a versionless v2 file survives load, not only "tracks"."""
    path = _tmp_path()
    tracks = _v2_history()["tracks"]
    with open(path, "w") as f:
        json.dump({"tracks": tracks, "version_checked": ["A|B"], "query_checked": ["A|B"]}, f)

    store = HistoryStore(path)
    result = store.load()

    assert result["version"] == CURRENT_VERSION
    assert result["tracks"] == tracks
    assert result["version_checked"] == ["A|B"]
    assert result["query_checked"] == ["A|B"]

    store.save(result)
    reloaded = store.load()
    assert reloaded["version_checked"] == ["A|B"]
    assert reloaded["query_checked"] == ["A|B"]


def test_load_versionless_v2_drops_null_entries_and_stays_current():
    """A "tracks" dict whose values are dicts or null is v2, not v1: no entry named "tracks"."""
    path = _tmp_path()
    live = _v2_history()["tracks"]["Eminem|Lose Yourself"]
    with open(path, "w") as f:
        json.dump({"tracks": {"Eminem|Lose Yourself": live, "C|D": None}}, f)

    result = HistoryStore(path).load()

    assert result == {"version": CURRENT_VERSION, "tracks": {"Eminem|Lose Yourself": live}}


def test_load_versionless_v2_with_stray_string_entry_keeps_good_entries(caplog):
    """One non-dict value next to real entries still makes the file v2: keep the entries, drop the stray."""
    path = _tmp_path()
    live = _v2_history()["tracks"]["Eminem|Lose Yourself"]
    with open(path, "w") as f:
        json.dump({"tracks": {"Eminem|Lose Yourself": live, "Stray|Key": "oops"},
                   "version_checked": ["A|B"]}, f)

    with caplog.at_level("WARNING"):
        result = HistoryStore(path).load()

    assert result == {"version": CURRENT_VERSION,
                      "tracks": {"Eminem|Lose Yourself": live},
                      "version_checked": ["A|B"]}
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len([w for w in warnings if "dropped 1" in w]) == 1


def test_load_versioned_v2_drops_null_entries_and_keeps_markers():
    """A file that has "version" must not hand readers null entries: drop them, keep the markers."""
    path = _tmp_path()
    live = _v2_history()["tracks"]["Eminem|Lose Yourself"]
    with open(path, "w") as f:
        json.dump({"version": CURRENT_VERSION,
                   "tracks": {"Eminem|Lose Yourself": live, "C|D": None, "E|F": "stray"},
                   "query_checked": ["A|B"]}, f)

    result = HistoryStore(path).load()

    assert result == {"version": CURRENT_VERSION,
                      "tracks": {"Eminem|Lose Yourself": live},
                      "query_checked": ["A|B"]}


def test_load_versionless_v1_track_keyed_tracks_still_migrates():
    """v1 entries hold string fields, so a "tracks" key with string values is still v1, not the v2 shape."""
    path = _tmp_path()
    v1 = {"tracks": {"state": "added", "track": "Band - Tracks", "spotify_uri": "spotify:track:9",
                     "decided_at": "2026-03-10T15:00:00"}}
    with open(path, "w") as f:
        json.dump(v1, f)

    result = HistoryStore(path).load()

    assert result["version"] == CURRENT_VERSION
    assert result["tracks"]["tracks"]["spotify_id"] == "9"
    assert result["tracks"]["tracks"]["display"] == "Band - Tracks"


def test_load_falls_back_to_backup_on_corruption():
    path = _tmp_path()
    backup_path = path + ".bak"

    # Write corrupt primary
    with open(path, "w") as f:
        f.write("{invalid json!!!")

    # Write valid backup
    with open(backup_path, "w") as f:
        json.dump(_v2_history(), f)

    store = HistoryStore(path)
    result = store.load()

    assert result["version"] == CURRENT_VERSION
    assert "Eminem|Lose Yourself" in result["tracks"]


def test_load_falls_back_to_backup_when_primary_not_utf8(tmp_path):
    path = str(tmp_path / "history.json")
    with open(path, "wb") as f:
        f.write(b"\xff\xfe\x00{\x80 not utf-8")
    with open(path + ".bak", "w", encoding="utf-8") as f:
        json.dump(_v2_history(), f)

    result = HistoryStore(path).load()

    assert result["version"] == CURRENT_VERSION
    assert "Eminem|Lose Yourself" in result["tracks"]


def test_load_returns_empty_when_both_corrupt():
    path = _tmp_path()
    backup_path = path + ".bak"

    with open(path, "w") as f:
        f.write("broken")
    with open(backup_path, "w") as f:
        f.write("also broken")

    store = HistoryStore(path)
    result = store.load()

    assert result == {"version": CURRENT_VERSION, "tracks": {}, "rebuilding": True}


# ── save ─────────────────────────────────────────────────────────────────────

def test_save_writes_valid_json():
    path = _tmp_path()
    store = HistoryStore(path)
    history = _v2_history()

    store.save(history)

    with open(path, "r", encoding="utf-8") as f:
        loaded = json.load(f)
    assert loaded == history


def test_save_is_atomic_no_temp_leftover():
    path = _tmp_path()
    store = HistoryStore(path)

    store.save(_v2_history())

    assert os.path.exists(path)
    assert not os.path.exists(path + ".tmp")


def test_save_creates_parent_dirs():
    d = tempfile.mkdtemp()
    path = os.path.join(d, "sub", "dir", "history.json")
    store = HistoryStore(path)

    store.save(_v2_history())

    assert os.path.exists(path)


def test_save_then_load_roundtrip():
    path = _tmp_path()
    store = HistoryStore(path)
    history = _v2_history()

    store.save(history)
    loaded = store.load()

    assert loaded == history


# ── create_backup ────────────────────────────────────────────────────────────

def test_create_backup_copies_file():
    path = _tmp_path()
    store = HistoryStore(path)
    store.save(_v2_history())

    store.create_backup()

    assert os.path.exists(path + ".bak")
    with open(path + ".bak", "r", encoding="utf-8") as f:
        backup = json.load(f)
    assert backup == _v2_history()


def test_create_backup_noop_when_no_file():
    path = _tmp_path()
    store = HistoryStore(path)

    # Should not raise
    store.create_backup()
    assert not os.path.exists(path + ".bak")


def test_create_backup_keeps_good_backup_when_primary_corrupt(tmp_path):
    path = str(tmp_path / "history.json")
    backup_path = path + ".bak"
    good = json.dumps(_v2_history())
    with open(backup_path, "w", encoding="utf-8") as f:
        f.write(good)
    with open(path, "w", encoding="utf-8") as f:
        f.write("{invalid json!!!")

    HistoryStore(path).create_backup()

    with open(backup_path, "r", encoding="utf-8") as f:
        assert f.read() == good


def test_create_backup_skips_corrupt_primary_without_backup(tmp_path):
    path = str(tmp_path / "history.json")
    with open(path, "w", encoding="utf-8") as f:
        f.write("broken")

    HistoryStore(path).create_backup()

    assert not os.path.exists(path + ".bak")


# ── set_track ────────────────────────────────────────────────────────────────

def test_set_track_creates_new_entry():
    history = _v2_history(tracks={})
    store = HistoryStore("/tmp/test.json")

    store.set_track(history, "Artist|Title",
                    state="added",
                    display="Artist - Title",
                    spotify_uri="spotify:track:xyz",
                    match_confidence="exact")

    entry = history["tracks"]["Artist|Title"]
    assert entry["state"] == "added"
    assert entry["spotify_id"] == "xyz"
    assert entry["match_confidence"] == "exact"
    assert entry["search_attempts"] == 1


def test_set_track_increments_search_attempts():
    history = _v2_history(tracks={
        "A|B": {
            "state": "unmatched",
            "display": "A - B",
            "spotify_uri": None,
            "spotify_id": None,
            "match_confidence": None,
            "search_attempts": 3,
            "first_seen": "2026-01-01T00:00:00",
            "last_updated": "2026-01-01T00:00:00",
            "source_file": None,
        }
    })
    store = HistoryStore("/tmp/test.json")

    store.set_track(history, "A|B",
                    state="unmatched",
                    display="A - B")

    assert history["tracks"]["A|B"]["search_attempts"] == 4


def test_set_track_preserves_first_seen():
    history = _v2_history(tracks={
        "A|B": {
            "state": "unmatched",
            "display": "A - B",
            "spotify_uri": None,
            "spotify_id": None,
            "match_confidence": None,
            "search_attempts": 1,
            "first_seen": "2025-01-01T00:00:00",
            "last_updated": "2025-06-01T00:00:00",
            "source_file": None,
        }
    })
    store = HistoryStore("/tmp/test.json")

    store.set_track(history, "A|B",
                    state="added",
                    display="A - B",
                    spotify_uri="spotify:track:xyz",
                    match_confidence="high")

    assert history["tracks"]["A|B"]["first_seen"] == "2025-01-01T00:00:00"


def test_set_track_extracts_spotify_id():
    history = _v2_history(tracks={})
    store = HistoryStore("/tmp/test.json")

    store.set_track(history, "A|B",
                    state="added",
                    display="A - B",
                    spotify_uri="spotify:track:abc123")

    assert history["tracks"]["A|B"]["spotify_id"] == "abc123"


def test_set_track_null_uri_gives_null_id():
    history = _v2_history(tracks={})
    store = HistoryStore("/tmp/test.json")

    store.set_track(history, "A|B",
                    state="unmatched",
                    display="A - B",
                    spotify_uri=None)

    assert history["tracks"]["A|B"]["spotify_id"] is None

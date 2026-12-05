"""Tests for playlist_check: history tracks vs the playlist URIs the run already read (no API calls)."""
from spotify_tools.main import playlist_check, ADDED, UNMATCHED


def _history(entries: dict) -> dict:
    return {"tracks": {k: {"state": s, "spotify_uri": u} for k, (s, u) in entries.items()}}


def test_equal_history_and_playlist():
    history = _history({"a|x": (ADDED, "uri:1"), "b|y": (ADDED, "uri:2")})
    result = playlist_check(history, {"uri:1", "uri:2"})
    assert result == {"history_tracks": 2, "playlist_tracks": 2, "missing_keys": [], "unowned_uris": []}


def test_key_missing_from_playlist():
    history = _history({"a|x": (ADDED, "uri:1"), "b|y": (ADDED, "uri:2")})
    result = playlist_check(history, {"uri:1"})
    assert result["history_tracks"] == 2
    assert result["playlist_tracks"] == 1
    assert result["missing_keys"] == ["b|y"]
    assert result["unowned_uris"] == []


def test_playlist_track_no_key_owns():
    history = _history({"a|x": (ADDED, "uri:1")})
    result = playlist_check(history, {"uri:1", "uri:9"})
    assert result["missing_keys"] == []
    assert result["unowned_uris"] == ["uri:9"]


def test_two_keys_sharing_one_uri_count_as_one_distinct_track():
    history = _history({"a|x": (ADDED, "uri:1"), "a|x (Album Version)": (ADDED, "uri:1")})
    result = playlist_check(history, {"uri:1"})
    assert result["history_tracks"] == 1
    assert result["missing_keys"] == []
    assert result["unowned_uris"] == []


def test_shared_uri_missing_from_playlist_lists_each_key():
    history = _history({"a|x": (ADDED, "uri:1"), "a|x (Album Version)": (ADDED, "uri:1")})
    result = playlist_check(history, set())
    assert result["history_tracks"] == 1
    assert result["missing_keys"] == ["a|x", "a|x (Album Version)"]


def test_only_added_entries_count_as_owned():
    history = _history({"a|x": (UNMATCHED, None), "b|y": (ADDED, "uri:2")})
    result = playlist_check(history, {"uri:2"})
    assert result["history_tracks"] == 1
    assert result["missing_keys"] == []
    assert result["unowned_uris"] == []

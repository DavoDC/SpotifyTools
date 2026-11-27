"""Tests for history_store.lookup and open_playlist.track_url (additive public helpers)."""

from spotify_tools import history_store, open_playlist


def _entry(state="added", spotify_id="abc123", **extra):
    entry = {"state": state, "display": "x", "spotify_uri": None, "spotify_id": spotify_id}
    if spotify_id:
        entry["spotify_uri"] = f"spotify:track:{spotify_id}"
    entry.update(extra)
    return entry


def _history(tracks):
    return {"version": 2, "tracks": tracks}


def test_exact_hit_returns_state_and_ids():
    h = _history({"Artist|Title": _entry()})
    assert history_store.lookup(h, "Artist", "Title") == {
        "state": "added",
        "spotify_id": "abc123",
        "spotify_uri": "spotify:track:abc123",
    }


def test_primary_artist_hit_for_multi_artist_input():
    h = _history({"Artist|Title": _entry(state="added", spotify_id="p1")})
    result = history_store.lookup(h, "Artist & Guest", "Title")
    assert result["state"] == "added"
    assert result["spotify_id"] == "p1"


def test_content_key_fallback_matches_differently_formatted_keys():
    # Stored key is split by ", "; the query is the bare primary artist with different casing.
    h = _history({"Mura Masa, Lil Uzi Vert|bbycakes": _entry(state="added", spotify_id="fb1")})
    result = history_store.lookup(h, "MURA MASA", "BBYCAKES")
    assert result == {
        "state": "added",
        "spotify_id": "fb1",
        "spotify_uri": "spotify:track:fb1",
    }


def test_miss_returns_none_fields():
    h = _history({"Artist|Title": _entry()})
    assert history_store.lookup(h, "Someone Else", "Other") == {
        "state": None,
        "spotify_id": None,
        "spotify_uri": None,
    }


def test_duplicate_content_key_prefers_entry_with_spotify_id():
    # Both keys share content_key "mura masa:bbycakes"; the first one has no spotify_id.
    h = _history({
        "Mura Masa, Lil Uzi Vert|bbycakes": _entry(state="unmatched", spotify_id=None),
        "Mura Masa; Lil Uzi Vert|bbycakes": _entry(state="added", spotify_id="dup9"),
    })
    result = history_store.lookup(h, "Mura Masa", "bbycakes")
    assert result["state"] == "added"
    assert result["spotify_id"] == "dup9"


def test_entry_without_spotify_id_returns_state_and_none_ids():
    h = _history({"Artist|Title": {"state": "unmatched", "display": "Artist - Title"}})
    assert history_store.lookup(h, "Artist", "Title") == {
        "state": "unmatched",
        "spotify_id": None,
        "spotify_uri": None,
    }


def test_full_dict_and_tracks_dict_shapes_give_same_result():
    tracks = {"Artist|Title": _entry(spotify_id="same1")}
    full = _history(tracks)
    assert history_store.lookup(full, "Artist", "Title") == history_store.lookup(tracks, "Artist", "Title")
    assert history_store.lookup(tracks, "Artist", "Title")["spotify_id"] == "same1"


def test_index_is_rebuilt_when_tracks_grow():
    tracks = {}
    assert history_store.lookup(tracks, "Mura Masa", "bbycakes")["state"] is None
    tracks["Mura Masa, Lil Uzi Vert|bbycakes"] = _entry(spotify_id="late1")
    assert history_store.lookup(tracks, "Mura Masa", "bbycakes")["spotify_id"] == "late1"


def test_track_url_builds_open_spotify_link():
    assert open_playlist.track_url("abc123") == "https://open.spotify.com/track/abc123"


def test_track_url_empty_or_none_id_returns_empty_string():
    assert open_playlist.track_url("") == ""
    assert open_playlist.track_url(None) == ""

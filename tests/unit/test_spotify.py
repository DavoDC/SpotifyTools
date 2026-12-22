"""
Tests for src/spotify_client.py (RealSpotifyClient) and src/spotify_simulator.py.
All Spotify API calls are mocked - no real network access.

IMPORTANT: Spotify API returns playlist items under an "item" key (as of 2026),
NOT "track". Tests must use the current format.
"""
import pytest
from unittest.mock import MagicMock, patch
import spotipy

from spotify_tools.spotify_client import RealSpotifyClient, _get_track_obj
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.spotify_interface import AddResult, RemoveResult


# ── Helpers ──────────────────────────────────────────────────────────────────

def sp_track(name, artist, album, uri="spotify:track:abc", track_id="abc"):
    return {
        "id": track_id,
        "name": name,
        "artists": [{"name": artist}],
        "album": {"name": album},
        "uri": uri,
    }


def search_response(items):
    return {"tracks": {"items": items}}


def playlist_page(ids, next_url=None):
    """Current Spotify API format: each item uses "item" key (NOT "track")."""
    return {
        "items": [{"item": {"id": i, "uri": f"spotify:track:{i}"}} for i in ids],
        "next": next_url,
    }


def playlist_page_old_format(ids, next_url=None):
    """Old Spotify API format: each item uses "track" key."""
    return {
        "items": [{"track": {"id": i, "uri": f"spotify:track:{i}"}} for i in ids],
        "next": next_url,
    }


# ── _get_track_obj ───────────────────────────────────────────────────────────

def test_get_track_obj_new_format():
    item = {"item": {"id": "abc", "uri": "spotify:track:abc"}}
    assert _get_track_obj(item)["id"] == "abc"

def test_get_track_obj_old_format():
    item = {"track": {"id": "abc", "uri": "spotify:track:abc"}}
    assert _get_track_obj(item)["id"] == "abc"

def test_get_track_obj_prefers_item_over_track():
    item = {"item": {"id": "new"}, "track": {"id": "old"}}
    assert _get_track_obj(item)["id"] == "new"

def test_get_track_obj_returns_none_when_neither_key():
    item = {"added_at": "2024-01-01"}
    assert _get_track_obj(item) is None

def test_get_track_obj_returns_none_for_null_item():
    item = {"item": None, "track": None}
    assert _get_track_obj(item) is None


# ── SimulatedSpotifyClient ───────────────────────────────────────────────────

def test_simulator_empty_fixture():
    client = SimulatedSpotifyClient()
    assert client.get_playlist_uris("any") == set()
    assert client.playlist_contents == []


def test_simulator_search_returns_fixture_data():
    fixture = {
        "search_responses": {
            "Eminem|Lose Yourself": [
                {"spotify_id": "abc", "name": "Lose Yourself", "artist": "Eminem",
                 "album": "8 Mile", "confidence": "exact", "uri": "spotify:track:abc"}
            ]
        }
    }
    client = SimulatedSpotifyClient(fixture_data=fixture)
    results = client.search_track({"primary_artist": "Eminem", "title": "Lose Yourself"})
    assert len(results) == 1
    assert results[0]["confidence"] == "exact"


def test_simulator_search_no_match():
    fixture = {"search_responses": {"Unknown|Ghost": []}}
    client = SimulatedSpotifyClient(fixture_data=fixture)
    results = client.search_track({"primary_artist": "Unknown", "title": "Ghost"})
    assert results == []


def test_simulator_add_tracks():
    client = SimulatedSpotifyClient()
    result = client.add_tracks("pl", ["spotify:track:a", "spotify:track:b"])
    assert result.succeeded == ["spotify:track:a", "spotify:track:b"]
    assert set(client.playlist_contents) == {"spotify:track:a", "spotify:track:b"}


def test_simulator_remove_tracks():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:a", "spotify:track:b"]})
    result = client.remove_tracks("pl", ["spotify:track:a"])
    assert result.removed_count == 1
    assert client.playlist_contents == ["spotify:track:b"]


def test_simulator_operations_logged():
    client = SimulatedSpotifyClient()
    client.search_track({"primary_artist": "A", "title": "B"})
    client.get_playlist_uris("pl")
    assert len(client.operations) == 2
    assert client.operations[0]["type"] == "search"
    assert client.operations[1]["type"] == "get_playlist"


def test_simulator_error_scenario_timeout():
    fixture = {"error_scenarios": {"Bad|Track": "timeout"}}
    client = SimulatedSpotifyClient(fixture_data=fixture)
    with pytest.raises(RuntimeError, match="Simulated timeout"):
        client.search_track({"primary_artist": "Bad", "title": "Track"})


def test_simulator_error_scenario_empty():
    fixture = {
        "search_responses": {"A|B": [{"spotify_id": "x", "name": "B", "artist": "A",
                                       "album": "C", "confidence": "exact", "uri": "u:x"}]},
        "error_scenarios": {"A|B": "empty"}
    }
    client = SimulatedSpotifyClient(fixture_data=fixture)
    # Error scenario overrides search_responses
    assert client.search_track({"primary_artist": "A", "title": "B"}) == []


def test_simulator_find_duplicates():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_playlist": ["spotify:track:a", "spotify:track:b", "spotify:track:a"]
    })
    dupes = client.find_duplicates("pl")
    assert dupes == {"spotify:track:a": 1}


def test_simulator_remove_deletes_every_copy_like_spotify():
    """Spotify's DELETE by URI removes all occurrences, so a dedup that removes a duplicated URI must re-add it."""
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:a", "spotify:track:a", "spotify:track:b"]})
    client.remove_tracks("pl", ["spotify:track:a"])
    assert client._playlist == ["spotify:track:b"]


def test_simulator_add_allows_a_second_copy_like_spotify():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:a"]})
    client.add_tracks("pl", ["spotify:track:a"])
    assert client._playlist == ["spotify:track:a", "spotify:track:a"]


def test_simulator_current_user():
    client = SimulatedSpotifyClient()
    user = client.current_user()
    assert user["id"] == "testuser123"


def test_simulator_error_scenario_rate_limit():
    fixture = {"error_scenarios": {"Busy|Track": "rate_limit"}}
    client = SimulatedSpotifyClient(fixture_data=fixture)
    with pytest.raises(RuntimeError, match="Simulated rate limit"):
        client.search_track({"primary_artist": "Busy", "title": "Track"})


def test_simulator_add_count_property():
    client = SimulatedSpotifyClient()
    assert client.add_count == 0
    client.add_tracks("pl", ["spotify:track:x"])
    client.add_tracks("pl", ["spotify:track:y"])
    assert client.add_count == 2


def test_simulator_remove_count_property():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_playlist": ["spotify:track:a", "spotify:track:b"]
    })
    assert client.remove_count == 0
    client.remove_tracks("pl", ["spotify:track:a"])
    assert client.remove_count == 1


def test_simulator_get_liked_track_uris():
    client = SimulatedSpotifyClient(fixture_data={"initial_liked": ["spotify:track:a", "spotify:track:b"]})
    assert client.get_liked_track_uris() == {"spotify:track:a", "spotify:track:b"}


def test_simulator_remove_liked_tracks():
    client = SimulatedSpotifyClient(fixture_data={"initial_liked": ["spotify:track:a", "spotify:track:b"]})
    result = client.remove_liked_tracks(["spotify:track:a"])
    assert result.removed_count == 1
    assert client.get_liked_track_uris() == {"spotify:track:b"}


def test_simulator_remove_liked_tracks_empty():
    client = SimulatedSpotifyClient()
    result = client.remove_liked_tracks([])
    assert result.removed_count == 0


def test_simulator_get_or_create_playlist_creates_new():
    client = SimulatedSpotifyClient()
    playlist_id = client.get_or_create_playlist("Inbox")
    assert playlist_id
    assert client.operations[-1]["created"] is True


def test_simulator_get_or_create_playlist_reuses_existing():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlists": {"Inbox": "pl_existing"}})
    playlist_id = client.get_or_create_playlist("Inbox")
    assert playlist_id == "pl_existing"
    assert client.operations[-1]["created"] is False


# ── simulator read/browse methods (the ABC's read side) ─────────────────────
# Added 2026-09-05 with the four read methods moving onto SpotifyInterface;
# before that they existed on RealSpotifyClient only, so a consumer's fetch
# paths could not be run against the simulator at all.

DETAIL_KEYS = {"artist", "title", "album", "year", "duration_ms",
               "id", "uri", "url", "isrc", "popularity", "explicit",
               "album_id", "artist_ids", "preview_url"}


def test_interface_declares_every_public_real_client_method():
    """Guard against a fifth undeclared method: anything public on
    RealSpotifyClient must also be declared on SpotifyInterface, or a caller
    typed as the interface is really depending on the concrete class."""
    from spotify_tools.spotify_interface import SpotifyInterface
    real_methods = {
        name for name in vars(RealSpotifyClient)
        if not name.startswith("_") and callable(vars(RealSpotifyClient)[name])
    }
    declared = {name for name in dir(SpotifyInterface) if not name.startswith("_")}
    assert real_methods - declared == set()


def test_simulator_implements_the_whole_interface():
    """No abstract method left unimplemented - instantiating proves it."""
    assert SimulatedSpotifyClient() is not None


def test_simulator_playlist_tracks_detailed_rows_are_obviously_synthetic():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:aaa"]})
    rows = client.get_playlist_tracks_detailed("pl1")
    assert len(rows) == 1
    assert set(rows[0]) == DETAIL_KEYS
    assert rows[0]["artist"] == "Simulated Artist aaa"
    assert rows[0]["title"] == "Simulated Track aaa"


def test_simulator_playlist_tracks_detailed_reflects_added_tracks():
    """Rows derive from live in-memory state, not a frozen fixture list."""
    client = SimulatedSpotifyClient()
    client.add_tracks("pl1", ["spotify:track:new1"])
    assert client.get_playlist_tracks_detailed("pl1")[0]["title"] == "Simulated Track new1"


def test_simulator_track_details_fixture_overrides_the_synthetic_row():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_playlist": ["spotify:track:aaa"],
        "track_details": {"spotify:track:aaa": {
            "artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile",
            "year": "2002", "duration_ms": 320000,
        }},
    })
    assert client.get_playlist_tracks_detailed("pl1")[0]["title"] == "Lose Yourself"


def test_simulator_playlist_tracks_returns_artist_title_tuples():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:aaa"]})
    assert client.get_playlist_tracks("pl1") == [("Simulated Artist aaa", "Simulated Track aaa")]


def test_simulator_liked_tracks_detailed_matches_playlist_row_shape():
    client = SimulatedSpotifyClient(fixture_data={"initial_liked": ["spotify:track:bbb"]})
    rows = client.get_liked_tracks_detailed()
    assert set(rows[0]) == DETAIL_KEYS
    assert rows[0]["artist"] == "Simulated Artist bbb"


def test_simulator_liked_tracks_detailed_honours_limit():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_liked": ["spotify:track:a", "spotify:track:b", "spotify:track:c"],
    })
    assert len(client.get_liked_tracks_detailed(limit=2)) == 2
    assert client.get_liked_tracks_detailed(limit=0) == []


def test_simulator_get_playlist_name_uses_fixture_then_created_then_fallback():
    client = SimulatedSpotifyClient(fixture_data={"playlist_names": {"pl1": "My Mix"}})
    assert client.get_playlist_name("pl1") == "My Mix"

    created_id = client.get_or_create_playlist("Inbox")
    assert client.get_playlist_name(created_id) == "Inbox"

    assert client.get_playlist_name("pl_unknown") == "Simulated Playlist pl_unknown"


# ── RealSpotifyClient (mocked spotipy) ──────────────────────────────────────
# These test the class methods with a mocked spotipy.Spotify instance.

def _mock_real_client():
    """Create a RealSpotifyClient with mocked internals."""
    with patch.object(RealSpotifyClient, '__init__', lambda self, config: None):
        client = RealSpotifyClient.__new__(RealSpotifyClient)
        client._sp = MagicMock()
        return client


def test_real_client_search_returns_scored():
    client = _mock_real_client()
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile"}
    client._sp.search.return_value = search_response([
        sp_track("Lose Yourself", "Eminem", "8 Mile", uri="spotify:track:xyz")
    ])

    results = client.search_track(track)
    assert len(results) == 1
    assert results[0]["uri"] == "spotify:track:xyz"


def test_real_client_search_fallback():
    client = _mock_real_client()
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile"}
    client._sp.search.side_effect = [
        search_response([]),
        search_response([sp_track("Lose Yourself", "Eminem", "8 Mile")]),
    ]

    results = client.search_track(track)
    assert len(results) == 1
    assert client._sp.search.call_count == 2


def test_real_client_search_skips_none_items_and_defaults_missing_artist_names():
    """A null search item or an artist dict without a name must not crash the whole track."""
    client = _mock_real_client()
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile"}
    client._sp.search.return_value = {"tracks": {"items": [
        None,
        {"id": "x", "uri": "spotify:track:x", "name": "Lose Yourself",
         "artists": [{"id": "a1"}, None], "album": {"name": "8 Mile"}},
    ]}}

    results = client.search_track(track)
    assert len(results) == 1
    assert results[0]["uri"] == "spotify:track:x"
    assert results[0]["artists"] == [""]


def test_real_client_search_versioned_query_skips_none_items():
    client = _mock_real_client()
    track = {"primary_artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile",
             "versioned": True, "all_artists": ["Eminem"]}
    client._sp.search.side_effect = [
        search_response([sp_track("Lose Yourself", "Eminem", "8 Mile", uri="spotify:track:a", track_id="a")]),
        {"tracks": {"items": [None, sp_track("Lose Yourself", "Eminem", "8 Mile", uri="spotify:track:b", track_id="b")]}},
    ]

    results = client.search_track(track)
    assert sorted(r["uri"] for r in results) == ["spotify:track:a", "spotify:track:b"]


def _playlist_list(items):
    return {"items": items, "next": None}


def test_get_or_create_skips_a_same_named_playlist_owned_by_someone_else():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "theirs", "name": "Inbox", "owner": {"id": "them"}, "collaborative": False},
        {"id": "mine", "name": "Inbox", "owner": {"id": "me"}, "collaborative": False},
    ])
    client._sp.current_user.return_value = {"id": "me"}

    assert client.get_or_create_playlist("Inbox") == "mine"
    assert client._sp.current_user.call_count == 1


def test_get_or_create_reuses_a_collaborative_playlist_owned_by_someone_else():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "collab", "name": "Inbox", "owner": {"id": "them"}, "collaborative": True},
    ])
    client._sp.current_user.return_value = {"id": "me"}

    assert client.get_or_create_playlist("Inbox") == "collab"
    assert client._sp.current_user.call_count == 1


def test_get_or_create_prefers_my_own_playlist_over_a_collaborative_one_listed_first():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "collab", "name": "Inbox", "owner": {"id": "them"}, "collaborative": True},
        {"id": "mine", "name": "Inbox", "owner": {"id": "me"}, "collaborative": False},
    ])
    client._sp.current_user.return_value = {"id": "me"}

    assert client.get_or_create_playlist("Inbox") == "mine"
    assert client._sp.current_user.call_count == 1


def test_get_or_create_prefers_my_own_collaborative_playlist_over_someone_elses_collaborative_one():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "theirs", "name": "Inbox", "owner": {"id": "them"}, "collaborative": True},
        {"id": "mine", "name": "Inbox", "owner": {"id": "me"}, "collaborative": True},
    ])
    client._sp.current_user.return_value = {"id": "me"}

    assert client.get_or_create_playlist("Inbox") == "mine"
    assert client._sp.current_user.call_count == 1


def test_get_or_create_finds_my_own_playlist_on_a_later_page():
    client = _mock_real_client()
    client._sp.current_user_playlists.side_effect = [
        {"items": [{"id": "collab", "name": "Inbox", "owner": {"id": "them"}, "collaborative": True}], "next": "page2"},
        {"items": [{"id": "mine", "name": "Inbox", "owner": {"id": "me"}, "collaborative": False}], "next": None},
    ]
    client._sp.current_user.return_value = {"id": "me"}

    assert client.get_or_create_playlist("Inbox") == "mine"
    assert client._sp.current_user.call_count == 1


def test_get_or_create_reuses_a_same_named_item_without_owner_data():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "plain", "name": "Inbox"},
    ])

    assert client.get_or_create_playlist("Inbox") == "plain"
    assert client._sp.current_user.call_count == 0


def test_get_or_create_creates_when_every_match_is_foreign_and_fetches_the_user_once():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "theirs", "name": "Inbox", "owner": {"id": "them"}, "collaborative": False},
        {"id": "theirs2", "name": "Inbox", "owner": {"id": "them"}, "collaborative": False},
    ])
    client._sp.current_user.return_value = {"id": "me"}
    client._sp.user_playlist_create.return_value = {"id": "new"}

    assert client.get_or_create_playlist("Inbox") == "new"
    assert client._sp.current_user.call_count == 1
    client._sp.user_playlist_create.assert_called_once_with("me", "Inbox", public=False)


def test_get_or_create_skips_null_items_on_a_page():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([None, {"id": "pl1", "name": "Inbox"}])
    assert client.get_or_create_playlist("Inbox") == "pl1"


def test_get_or_create_creates_without_a_name_match_and_fetches_the_user_once():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = _playlist_list([
        {"id": "other", "name": "Unrelated", "owner": {"id": "them"}},
    ])
    client._sp.current_user.return_value = {"id": "me"}
    client._sp.user_playlist_create.return_value = {"id": "new"}

    assert client.get_or_create_playlist("Inbox") == "new"
    assert client._sp.current_user.call_count == 1


def test_real_client_get_playlist_uris_new_format():
    client = _mock_real_client()
    client._sp.playlist.return_value = {"items": playlist_page(["id1", "id2"])}

    uris = client.get_playlist_uris("playlist123")
    assert uris == {"spotify:track:id1", "spotify:track:id2"}


def test_real_client_get_playlist_uris_pagination():
    client = _mock_real_client()
    client._sp.playlist.return_value = {"items": playlist_page(["id1"], next_url="http://next")}
    client._sp.next.return_value = playlist_page(["id2"])

    uris = client.get_playlist_uris("playlist123")
    assert uris == {"spotify:track:id1", "spotify:track:id2"}


def test_real_client_get_playlist_uris_logs_unplayable_and_empty_items(caplog):
    """Spotify keeps greyed-out (unplayable) and removed tracks in a playlist; the run log must count them
    so a gap between the playlist size and the synced count is explained."""
    import logging
    client = _mock_real_client()
    page = playlist_page(["id1", "id2"])
    page["items"][1]["item"]["is_playable"] = False
    page["items"].append({"item": None})
    client._sp.playlist.return_value = {"items": page}

    with caplog.at_level(logging.INFO):
        uris = client.get_playlist_uris("playlist123")

    assert uris == {"spotify:track:id1", "spotify:track:id2"}
    assert "1 unplayable" in caplog.text and "1 without a track" in caplog.text


def test_real_client_get_playlist_uris_always_logs_the_full_breakdown(caplog):
    """One line per read, even when nothing is odd, so the playlist size can always be reconciled."""
    import logging
    client = _mock_real_client()
    page = playlist_page(["id1", "id1", "id2"])
    client._sp.playlist.return_value = {"items": page}

    with caplog.at_level(logging.INFO):
        client.get_playlist_uris("playlist123")

    assert "Playlist breakdown: 3 items, 2 unique tracks, 1 extra copies, 0 unplayable, 0 without a track" in caplog.text


def test_real_client_get_playlist_uris_old_format():
    client = _mock_real_client()
    client._sp.playlist.return_value = {"items": playlist_page_old_format(["id1"])}

    uris = client.get_playlist_uris("playlist123")
    assert uris == {"spotify:track:id1"}


def test_real_client_add_tracks_batches():
    client = _mock_real_client()
    client._sp._get_id.return_value = "pl123"
    uris = [f"spotify:track:{i}" for i in range(250)]

    result = client.add_tracks("pl123", uris)

    assert len(result.succeeded) == 250
    assert client._sp._post.call_count == 3


def test_real_client_add_tracks_empty():
    client = _mock_real_client()
    result = client.add_tracks("pl123", [])
    assert result.succeeded == []
    assert result.failed == []


def test_real_client_add_uses_items_endpoint():
    client = _mock_real_client()
    client._sp._get_id.return_value = "pl123"

    client.add_tracks("pl123", ["spotify:track:a"])

    call_url = client._sp._post.call_args[0][0]
    assert call_url.endswith("/items")


def test_real_client_remove_tracks():
    client = _mock_real_client()
    client._sp._get_id.return_value = "pl123"

    result = client.remove_tracks("pl123", ["spotify:track:a", "spotify:track:b"])

    assert result.removed_count == 2
    client._sp._delete.assert_called_once()


def test_real_client_get_liked_track_uris():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = {
        "items": [{"track": {"uri": "spotify:track:a"}}, {"track": {"uri": "spotify:track:b"}}],
        "next": None,
    }

    uris = client.get_liked_track_uris()
    assert uris == {"spotify:track:a", "spotify:track:b"}


def test_real_client_get_liked_track_uris_pagination():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.side_effect = [
        {"items": [{"track": {"uri": "spotify:track:a"}}], "next": "http://next"},
        {"items": [{"track": {"uri": "spotify:track:b"}}], "next": None},
    ]

    uris = client.get_liked_track_uris()
    assert uris == {"spotify:track:a", "spotify:track:b"}
    assert client._sp.current_user_saved_tracks.call_count == 2


def test_real_client_remove_liked_tracks():
    client = _mock_real_client()
    result = client.remove_liked_tracks(["spotify:track:a", "spotify:track:b"])
    assert result.removed_count == 2
    client._sp.current_user_saved_tracks_delete.assert_called_once_with(tracks=["spotify:track:a", "spotify:track:b"])


def test_real_client_remove_liked_tracks_empty():
    client = _mock_real_client()
    result = client.remove_liked_tracks([])
    assert result.removed_count == 0
    client._sp.current_user_saved_tracks_delete.assert_not_called()


def test_real_client_get_or_create_playlist_reuses_existing():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = {
        "items": [{"name": "Inbox", "id": "pl_existing"}], "next": None,
    }

    playlist_id = client.get_or_create_playlist("Inbox")
    assert playlist_id == "pl_existing"
    client._sp.user_playlist_create.assert_not_called()


def test_real_client_get_or_create_playlist_creates_new():
    client = _mock_real_client()
    client._sp.current_user_playlists.return_value = {"items": [], "next": None}
    client._sp.current_user.return_value = {"id": "user1"}
    client._sp.user_playlist_create.return_value = {"id": "pl_new"}

    playlist_id = client.get_or_create_playlist("Inbox")
    assert playlist_id == "pl_new"
    client._sp.user_playlist_create.assert_called_once_with("user1", "Inbox", public=False)


# ── detailed track reads (playlist + Liked Songs) ───────────────────────────
# Both return the same row shape, because a consumer feeds
# either source into the same table. The shared shape is asserted here so the
# two can never drift apart.

DETAIL_KEYS = {"artist", "title", "album", "year", "duration_ms",
               "id", "uri", "url", "isrc", "popularity", "explicit",
               "album_id", "artist_ids", "preview_url"}


def detailed_track(name="Song", artists=("Artist",), album="Album",
                   release_date="1999-02-23", duration_ms=210000, track_id="t1"):
    return {
        "id": track_id,
        "name": name,
        "artists": [{"name": a} for a in artists],
        "album": {"name": album, "release_date": release_date},
        "duration_ms": duration_ms,
    }


def saved_page(tracks, next_url=None):
    """Shape of GET /me/tracks: items are {"added_at":..., "track": {...}}."""
    return {"items": [{"track": t} for t in tracks], "next": next_url}


def test_get_playlist_tracks_detailed_shape():
    client = _mock_real_client()
    client._sp.playlist.return_value = {
        "items": {"items": [{"item": detailed_track()}], "next": None}
    }

    rows = client.get_playlist_tracks_detailed("pl1")
    assert len(rows) == 1
    assert set(rows[0]) == DETAIL_KEYS
    assert rows[0]["year"] == "1999"
    assert rows[0]["duration_ms"] == 210000


def test_get_liked_tracks_detailed_shape_matches_playlist_rows():
    """Liked Songs rows must be interchangeable with playlist rows."""
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = saved_page([detailed_track()])

    rows = client.get_liked_tracks_detailed()
    assert len(rows) == 1
    assert set(rows[0]) == DETAIL_KEYS
    assert rows[0] == {
        "artist": "Artist", "title": "Song", "album": "Album",
        "year": "1999", "duration_ms": 210000,
        "id": "t1", "uri": "", "url": "https://open.spotify.com/track/t1",
        "isrc": "", "popularity": 0, "explicit": False,
        "album_id": "", "artist_ids": [], "preview_url": "",
    }


def test_get_liked_tracks_detailed_joins_multiple_artists():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = saved_page(
        [detailed_track(artists=("KYLE", "Joshua Golden"))]
    )

    rows = client.get_liked_tracks_detailed()
    assert rows[0]["artist"] == "KYLE & Joshua Golden"


def test_get_liked_tracks_detailed_paginates():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.side_effect = [
        saved_page([detailed_track(name="A", track_id="a")], next_url="http://next"),
        saved_page([detailed_track(name="B", track_id="b")]),
    ]

    rows = client.get_liked_tracks_detailed()
    assert [r["title"] for r in rows] == ["A", "B"]
    assert client._sp.current_user_saved_tracks.call_count == 2


def test_get_liked_tracks_detailed_preserves_order():
    """Spotify returns Liked Songs most-recently-added first; keep that order."""
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = saved_page([
        detailed_track(name="newest", track_id="1"),
        detailed_track(name="older", track_id="2"),
        detailed_track(name="oldest", track_id="3"),
    ])

    rows = client.get_liked_tracks_detailed()
    assert [r["title"] for r in rows] == ["newest", "older", "oldest"]


def test_get_liked_tracks_detailed_skips_malformed_items():
    """Defensive: null items, null tracks and id-less tracks are dropped."""
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = {
        "items": [
            None,
            {"track": None},
            {"track": {"name": "no id", "artists": []}},
            {"track": detailed_track(name="good", track_id="ok")},
        ],
        "next": None,
    }

    rows = client.get_liked_tracks_detailed()
    assert [r["title"] for r in rows] == ["good"]


def test_get_liked_tracks_detailed_missing_fields_do_not_raise():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = {
        "items": [{"track": {"id": "x", "artists": []}}],
        "next": None,
    }

    rows = client.get_liked_tracks_detailed()
    assert rows == [{"artist": "Unknown", "title": "Unknown", "album": "",
                     "year": "", "duration_ms": 0,
                     "id": "x", "uri": "", "url": "https://open.spotify.com/track/x",
                     "isrc": "", "popularity": 0, "explicit": False,
                     "album_id": "", "artist_ids": [], "preview_url": ""}]


def test_get_liked_tracks_detailed_limit_caps_and_stops_paging():
    """limit=2 must return 2 rows and not request a second page."""
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.side_effect = [
        saved_page([detailed_track(name=n, track_id=n) for n in ("a", "b", "c")],
                   next_url="http://next"),
        saved_page([detailed_track(name="d", track_id="d")]),
    ]

    rows = client.get_liked_tracks_detailed(limit=2)
    assert [r["title"] for r in rows] == ["a", "b"]
    assert client._sp.current_user_saved_tracks.call_count == 1


def test_get_liked_tracks_detailed_empty_library():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = {"items": [], "next": None}
    assert client.get_liked_tracks_detailed() == []


# ── extra fields kept from the same page (zero extra API calls) ─────────────
# id/uri/external_urls arrive in the playlist and liked pages already, so the
# detailed rows keep them. A consumer can build an exact track link without a
# second lookup. Partial responses must still produce every key, defaulted.

def full_track(track_id="t1"):
    return {
        "id": track_id,
        "uri": f"spotify:track:{track_id}",
        "name": "Song",
        "artists": [{"name": "A", "id": "ar1"}, {"name": "B", "id": "ar2"}],
        "album": {"name": "Album", "id": "al1", "release_date": "1999-02-23"},
        "duration_ms": 210000,
        "explicit": True,
        "popularity": 77,
        "external_ids": {"isrc": "USRC17607839"},
        "external_urls": {"spotify": f"https://open.spotify.com/track/{track_id}"},
        "preview_url": "https://p.scdn.co/x.mp3",
    }


def test_playlist_detailed_row_keeps_id_uri_url_and_extra_fields():
    client = _mock_real_client()
    client._sp.playlist.return_value = {
        "items": {"items": [{"item": full_track("t1")}], "next": None}
    }
    row = client.get_playlist_tracks_detailed("pl1")[0]
    assert set(row) == DETAIL_KEYS
    assert row["id"] == "t1"
    assert row["uri"] == "spotify:track:t1"
    assert row["url"] == "https://open.spotify.com/track/t1"
    assert row["isrc"] == "USRC17607839"
    assert row["popularity"] == 77
    assert row["explicit"] is True
    assert row["album_id"] == "al1"
    assert row["artist_ids"] == ["ar1", "ar2"]
    assert row["preview_url"] == "https://p.scdn.co/x.mp3"


def test_liked_row_keeps_the_original_five_values_unchanged():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = saved_page([full_track("t1")])
    row = client.get_liked_tracks_detailed()[0]
    assert (row["artist"], row["title"], row["album"], row["year"], row["duration_ms"]) == (
        "A & B", "Song", "Album", "1999", 210000)


def test_detail_row_url_falls_back_to_built_link_when_external_urls_missing():
    client = _mock_real_client()
    client._sp.current_user_saved_tracks.return_value = saved_page(
        [{"id": "t9", "name": "X", "artists": [{"name": "A"}]}])
    row = client.get_liked_tracks_detailed()[0]
    assert row["url"] == "https://open.spotify.com/track/t9"
    assert row["uri"] == ""
    assert row["isrc"] == ""
    assert row["popularity"] == 0
    assert row["explicit"] is False
    assert row["album_id"] == ""
    assert row["artist_ids"] == []
    assert row["preview_url"] == ""


def test_detail_row_without_id_has_empty_id_uri_and_url():
    from spotify_tools.spotify_client import _detail_row
    row = _detail_row({"name": "X"})
    assert set(row) == DETAIL_KEYS
    assert row["id"] == ""
    assert row["uri"] == ""
    assert row["url"] == ""


def test_simulator_detail_row_carries_extended_keys_and_link():
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": ["spotify:track:aaa"]})
    row = client.get_playlist_tracks_detailed("pl1")[0]
    assert set(row) == DETAIL_KEYS
    assert row["id"] == "aaa"
    assert row["uri"] == "spotify:track:aaa"
    assert row["url"] == "https://open.spotify.com/track/aaa"


def test_simulator_track_details_override_still_gets_extended_keys():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_playlist": ["spotify:track:aaa"],
        "track_details": {"spotify:track:aaa": {
            "artist": "Eminem", "title": "Lose Yourself", "album": "8 Mile",
            "year": "2002", "duration_ms": 320000,
        }},
    })
    row = client.get_playlist_tracks_detailed("pl1")[0]
    assert set(row) == DETAIL_KEYS
    assert row["title"] == "Lose Yourself"
    assert row["url"] == "https://open.spotify.com/track/aaa"


def test_simulator_uses_the_assigned_history_key():
    """BL-53: a version with its own key (assign_keys) matches fixtures by that key, not the plain artist|title."""
    fixture = {"error_scenarios": {"A|Song|A; B": "timeout"}}
    client = SimulatedSpotifyClient(fixture_data=fixture)
    track = {"primary_artist": "A", "title": "Song", "key": "A|Song|A; B"}
    with pytest.raises(RuntimeError, match="Simulated timeout"):
        client.search_track(track)
    assert client.search_track({"primary_artist": "A", "title": "Song"}) == []

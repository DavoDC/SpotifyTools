"""Tests for src/acquire.py (Liked Songs -> inbox playlist)."""

import spotipy

from spotify_tools import spotify_client as sc
from spotify_tools.acquire import move_liked_to_playlist, INBOX_PLAYLIST_NAME
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

BLOCK = "Spotify rate limit: test block"


class _BlockedAddClient(SimulatedSpotifyClient):
    """Every add is cut short by a rate-limit block; removal is recorded so the test can see it was never called."""

    def __init__(self):
        super().__init__(fixture_data={"initial_liked": ["spotify:track:a"]})
        self.remove_calls = 0

    def add_tracks(self, playlist_id, uris):
        return sc.BlockedAddResult(succeeded=[], failed=list(uris), abort=BLOCK)

    def remove_liked_tracks(self, uris):
        self.remove_calls += 1
        return super().remove_liked_tracks(uris)


class _BlockedRemoveClient(SimulatedSpotifyClient):
    """The add succeeds, then the removal from Liked Songs is blocked."""

    def __init__(self):
        super().__init__(fixture_data={"initial_liked": ["spotify:track:a"]})

    def remove_liked_tracks(self, uris):
        return sc.BlockedRemoveResult(removed_count=0, failed=True, abort=BLOCK)


class _LikedDeleteSp:
    """Spotipy stand-in: removing from Liked Songs is rate limited with a long Retry-After."""

    def current_user_saved_tracks_delete(self, *a, **k):
        raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "68167"})


def test_blocked_add_never_calls_remove_liked_tracks():
    client = _BlockedAddClient()

    result = move_liked_to_playlist(client)

    assert client.remove_calls == 0
    assert result.moved_count == 0
    assert any("add blocked" in e and "nothing was removed" in e for e in result.errors), result.errors


def test_remove_liked_tracks_returns_the_abort_text_on_a_rate_limit_abort(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = _LikedDeleteSp()

    result = client.remove_liked_tracks(["spotify:track:a"])

    assert isinstance(result, sc.BlockedRemoveResult)
    assert "Retry-After=68167" in result.abort
    assert result.failed and result.removed_count == 0


def test_acquire_reports_the_remove_abort_text():
    result = move_liked_to_playlist(_BlockedRemoveClient())

    assert any(BLOCK in e for e in result.errors), result.errors
    assert result.moved_count == 0


def test_moves_all_liked_tracks_to_new_playlist():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_liked": ["spotify:track:a", "spotify:track:b"],
    })

    result = move_liked_to_playlist(client)

    assert result.moved_count == 2
    assert result.errors == []
    assert set(client.playlist_contents) == {"spotify:track:a", "spotify:track:b"}
    assert client.get_liked_track_uris() == set()


def test_reuses_existing_inbox_playlist():
    client = SimulatedSpotifyClient(fixture_data={
        "initial_liked": ["spotify:track:a"],
        "initial_playlists": {INBOX_PLAYLIST_NAME: "pl_existing"},
    })

    result = move_liked_to_playlist(client)

    assert result.playlist_id == "pl_existing"
    assert result.moved_count == 1


def test_empty_liked_songs_is_a_no_op():
    client = SimulatedSpotifyClient()

    result = move_liked_to_playlist(client)

    assert result.moved_count == 0
    assert result.errors == []
    assert result.playlist_id  # playlist still created/reused so the consumer has somewhere to point


def test_custom_playlist_name():
    client = SimulatedSpotifyClient(fixture_data={"initial_liked": ["spotify:track:a"]})

    result = move_liked_to_playlist(client, playlist_name="Custom Inbox")

    assert result.playlist_name == "Custom Inbox"
    assert client.get_or_create_playlist("Custom Inbox") == result.playlist_id

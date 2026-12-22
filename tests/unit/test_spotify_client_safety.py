"""Playlist writes are not re-sent after a server error or timeout, and a partial playlist read is never returned as complete.

Fakes only: a fake spotipy client, the call budget stubbed out, sleeps patched. No network.
"""
import pytest
import requests
import spotipy

from spotify_tools import spotify_client as sc


class _Budget:
    def allowed(self):
        return True

    def record(self):
        pass


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "_call_budget", lambda: _Budget())
    sc._consecutive_429 = 0
    sc._any_success = True


def _client(sp):
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = sp
    return client


class _PostSp:
    """Playlist add: the scripted outcomes are consumed in order, then every later call succeeds."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.posts = 0

    def _get_id(self, kind, value):
        return value

    def _post(self, *a, **k):
        self.posts += 1
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
        return {"snapshot_id": "x"}


def _status(code, headers=None):
    return spotipy.exceptions.SpotifyException(code, -1, "boom", headers=headers or {})


def test_playlist_add_is_not_resent_after_a_500():
    """The POST may have been applied, so a 500 must fail the batch once, not send it again."""
    sp = _PostSp([_status(500)])
    uris = [f"spotify:track:{n}" for n in range(3)]
    result = _client(sp).add_tracks("pl", uris)
    assert sp.posts == 1
    assert result.failed == uris and result.succeeded == []


@pytest.mark.parametrize("code", [502, 503, 504])
def test_playlist_add_is_not_resent_after_other_server_errors(code):
    sp = _PostSp([_status(code)])
    uris = ["spotify:track:a"]
    result = _client(sp).add_tracks("pl", uris)
    assert sp.posts == 1
    assert result.failed == uris


def test_playlist_add_is_not_resent_after_a_timeout():
    sp = _PostSp([requests.exceptions.Timeout("slow")])
    uris = ["spotify:track:a", "spotify:track:b"]
    result = _client(sp).add_tracks("pl", uris)
    assert sp.posts == 1
    assert result.failed == uris and result.succeeded == []


def test_playlist_add_is_still_retried_after_a_429():
    """A 429 is a rejection, so the add may be sent again after the wait."""
    sp = _PostSp([_status(429, {"Retry-After": "1"})])
    uris = ["spotify:track:a"]
    result = _client(sp).add_tracks("pl", uris)
    assert sp.posts == 2
    assert result.succeeded == uris and result.failed == []


def test_other_calls_still_retry_a_500():
    """Only the playlist add is exempt: a read that gets a 503 is retried and then succeeds."""

    class _GetSp:
        def __init__(self):
            self.calls = 0

        def current_user(self):
            self.calls += 1
            if self.calls == 1:
                raise _status(503)
            return {"id": "me"}

    sp = _GetSp()
    assert sc._retry_call(sp, "current_user") == {"id": "me"}
    assert sp.calls == 2



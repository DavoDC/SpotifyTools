"""Playlist writes are not re-sent after a server error or timeout, and a partial playlist read is never returned as complete.

Fakes only: a fake spotipy client, the call budget stubbed out, sleeps patched. No network.
"""
import pytest
import requests
import spotipy

from spotify_tools import spotify_client as sc


class _Budget:
    def reserve(self):
        return True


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


class _AlwaysFailSp:
    """Every playlist call fails with the given error, so _retry_call uses up all its attempts."""

    def __init__(self, error):
        self.error = error
        self.calls = 0

    def playlist(self, *a, **k):
        self.calls += 1
        raise self.error


def _record_sleeps(monkeypatch):
    calls = []
    monkeypatch.setattr(sc.time, "sleep", lambda s: calls.append(s))
    return calls


def test_retry_does_not_sleep_after_the_final_server_error(monkeypatch):
    """The last attempt gives up at once: no backoff is slept after it."""
    sleeps = _record_sleeps(monkeypatch)
    sp = _AlwaysFailSp(_status(503))
    with pytest.raises(RuntimeError, match="failed after"):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.calls == sc.MAX_RETRY
    assert sleeps == [2 ** n for n in range(sc.MAX_RETRY - 1)]


def test_retry_does_not_sleep_after_the_final_timeout(monkeypatch):
    sleeps = _record_sleeps(monkeypatch)
    sp = _AlwaysFailSp(requests.exceptions.Timeout("slow"))
    with pytest.raises(RuntimeError, match="failed after"):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.calls == sc.MAX_RETRY
    assert sleeps == [5 * (n + 1) for n in range(sc.MAX_RETRY - 1)]


def test_retry_sleeps_the_capped_wait_after_a_final_429(monkeypatch):
    """A 429 on the last attempt still waits its Retry-After (capped) before the call gives up."""
    sleeps = _record_sleeps(monkeypatch)
    monkeypatch.setattr(sc, "ABORT_CONSECUTIVE_429", 99)  # keep the abort out of the way: this is the retry loop's end
    sp = _AlwaysFailSp(_status(429, {"Retry-After": "1"}))
    with pytest.raises(RuntimeError, match="failed after"):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.calls == sc.MAX_RETRY
    assert sleeps == [2] * sc.MAX_RETRY


class _ScriptedSp:
    """Each playlist call raises the next scripted error; the calls are counted."""

    def __init__(self, errors):
        self.errors = list(errors)
        self.calls = 0

    def playlist(self, *a, **k):
        self.calls += 1
        raise self.errors.pop(0)


def test_retry_waits_out_a_final_429_after_503s(monkeypatch):
    """Mixed run: 503 on every attempt but the last, then a 429 with Retry-After 60 on the last.
    The 503 waits keep their 2**n schedule; the final 429 waits the whole 60 + 1 before raising."""
    sleeps = _record_sleeps(monkeypatch)
    monkeypatch.setattr(sc, "ABORT_CONSECUTIVE_429", 99)
    errors = [_status(503)] * (sc.MAX_RETRY - 1) + [_status(429, {"Retry-After": "60"})]
    sp = _ScriptedSp(errors)
    with pytest.raises(RuntimeError, match="failed after"):
        sc._retry_call(sp, "playlist", "pl")
    assert sp.calls == sc.MAX_RETRY
    assert sleeps == [2 ** n for n in range(sc.MAX_RETRY - 1)] + [61]


class _PagedSp:
    """Two pages: the second page's fetch fails with the given error."""

    def __init__(self, next_error):
        self.next_error = next_error
        self.next_calls = 0

    def playlist(self, *a, **k):
        return {"items": {"total": 2, "items": [{"track": {"uri": "spotify:track:a"}}], "next": "n"}}

    def next(self, page):
        self.next_calls += 1
        raise self.next_error


def test_playlist_uris_raise_when_a_later_page_cannot_be_read():
    """A partial URI set must never come back as the complete playlist, so the error propagates."""
    sp = _PagedSp(_status(404))
    with pytest.raises(spotipy.exceptions.SpotifyException):
        _client(sp).get_playlist_uris("pl")
    assert sp.next_calls == 1


def test_playlist_uris_raise_on_a_server_error_on_a_later_page():
    """A 500 is retried by _retry_call, then gives up with its own RuntimeError; the partial set still must not return."""
    sp = _PagedSp(_status(500))
    with pytest.raises(RuntimeError, match="next failed after"):
        _client(sp).get_playlist_uris("pl")


def test_playlist_tracks_read_keeps_the_partial_result_on_a_later_page_error():
    """Read-only callers keep their old behaviour: a later-page error ends the walk with what was read."""
    sp = _PagedSp(_status(404))
    tracks = _client(sp).get_playlist_tracks("pl")
    assert tracks == []
    assert sp.next_calls == 1


def test_strict_playlist_tracks_read_raises_on_a_later_page_error():
    """The open_playlist path reads strictly, so a partial track list raises and nothing gets cached."""
    sp = _PagedSp(_status(404))
    with pytest.raises(spotipy.exceptions.SpotifyException):
        _client(sp).get_playlist_tracks("pl", strict=True)
    assert sp.next_calls == 1


def test_find_duplicates_raises_when_a_later_page_cannot_be_read():
    """A partial scan would miss duplicates on the unread pages, so the error propagates instead of a short dupes dict."""
    sp = _PagedSp(_status(404))
    with pytest.raises(spotipy.exceptions.SpotifyException):
        _client(sp).find_duplicates("pl")
    assert sp.next_calls == 1


def test_playlist_tracks_detailed_raises_when_a_later_page_cannot_be_read():
    """A partial detailed list must never come back as the whole playlist, so the error propagates."""
    sp = _PagedSp(_status(404))
    with pytest.raises(spotipy.exceptions.SpotifyException):
        _client(sp).get_playlist_tracks_detailed("pl")
    assert sp.next_calls == 1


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



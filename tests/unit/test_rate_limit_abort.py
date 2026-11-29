"""_retry_call stops the run on a long Retry-After or repeated 429s instead of retrying into a block."""
import pytest
import spotipy

from spotify_tools import spotify_client as sc


class _Sp:
    def __init__(self, header):
        self.header = header
        self.calls = 0

    def search(self, *a, **k):
        self.calls += 1
        headers = {"Retry-After": self.header} if self.header is not None else {}
        raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers=headers)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    sc._consecutive_429 = 0
    sc._any_success = True  # warm run: these cases test the 5-429 limit, not the cold 2-429 limit
    sc._search_success = True  # BL-36: a search limit is warm only after a search succeeded


def test_long_retry_after_aborts_at_once():
    sp = _Sp("68167")
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(sp, "search")
    assert sp.calls == 1


def test_repeated_short_429s_abort_after_the_limit():
    sp = _Sp("2")
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(sp, "search")
    assert sp.calls == sc.ABORT_CONSECUTIVE_429


def test_missing_header_is_assumed_short_but_still_counts():
    sp = _Sp(None)
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(sp, "search")
    assert sp.calls == sc.ABORT_CONSECUTIVE_429


class _PagedSp:
    """A playlist with a second page whose fetch is rate limited with a long Retry-After."""

    def __init__(self):
        self.next_calls = 0

    def playlist(self, *a, **k):
        return {"items": {"total": 2, "items": [{"track": {"uri": "spotify:track:a"}}], "next": "n"}}

    def next(self, page):
        self.next_calls += 1
        raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "68167"})


def test_playlist_pagination_hits_the_block_guard_and_stops_the_run(monkeypatch):
    """A 429 while paging a playlist must abort the run (shared guard), not silently end the page walk."""
    monkeypatch.setattr(sc, "_call_budget", lambda: type("B", (), {"allowed": lambda s: True, "record": lambda s: None})())
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = _PagedSp()
    with pytest.raises(sc.RateLimitAbort):
        client.get_playlist_uris("pl")
    assert client._sp.next_calls == 1


class _PostSp:
    """Every playlist write is rate limited with a long Retry-After."""

    def __init__(self):
        self.posts = 0

    def _get_id(self, kind, value):
        return value

    def _post(self, *a, **k):
        self.posts += 1
        raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "68167"})


def test_add_tracks_stops_after_a_block_and_marks_the_rest_failed(monkeypatch):
    """A block on the first add batch must not send the later batches; all tracks come back failed for next run."""
    monkeypatch.setattr(sc, "_call_budget", lambda: type("B", (), {"allowed": lambda s: True, "record": lambda s: None})())
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = _PostSp()
    uris = [f"spotify:track:{n}" for n in range(sc.BATCH_SIZE * 3)]
    result = client.add_tracks("pl", uris)
    assert client._sp.posts == 1
    assert result.failed == uris and result.succeeded == []

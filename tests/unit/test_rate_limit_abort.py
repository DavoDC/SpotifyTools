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

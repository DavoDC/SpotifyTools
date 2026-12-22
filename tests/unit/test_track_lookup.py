"""lookup_track: exact/high matches only, cached on disk, fake client only (never Spotify, never data/)."""
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from spotify_tools import track_lookup
from spotify_tools.paths import REPO_ROOT
from spotify_tools.search_budget import SearchBudgetExhausted


class FakeClient:
    """Returns the candidates it was given, shaped like RealSpotifyClient.search_track output."""

    def __init__(self, candidates=None, error=None):
        self.candidates = candidates or []
        self.error = error
        self.calls = []

    def search_track(self, track):
        self.calls.append(track)
        if self.error is not None:
            raise self.error
        return list(self.candidates)


def _candidate(spotify_id="TRK1", confidence="high"):
    return {
        "spotify_id": spotify_id,
        "name": "Title",
        "artist": "Artist",
        "album": "",
        "confidence": confidence,
        "uri": f"spotify:track:{spotify_id}",
        "artists": ["Artist"],
    }


@pytest.fixture
def cache(tmp_path):
    return str(tmp_path / "lookup" / "cache.json")


@pytest.fixture
def clock(monkeypatch):
    now = {"at": datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(track_lookup, "_utc_now", lambda: now["at"])
    return now


def test_exact_or_high_match_returns_id_and_url(cache):
    client = FakeClient([_candidate("TRK1", "high")])
    result = track_lookup.lookup_track(client, "Artist", "Title", cache)
    assert result == {"id": "TRK1", "url": "https://open.spotify.com/track/TRK1"}
    assert len(client.calls) == 1


def test_exact_match_is_accepted(cache):
    client = FakeClient([_candidate("TRK2", "exact")])
    assert track_lookup.lookup_track(client, "Artist", "Title", cache)["id"] == "TRK2"


def test_low_or_no_match_returns_none(cache):
    assert track_lookup.lookup_track(FakeClient([_candidate("X", "low")]), "Artist", "Title", cache) is None
    assert track_lookup.lookup_track(FakeClient([]), "Artist", "Other", cache) is None


def test_only_the_top_candidate_is_considered(cache):
    # The sync takes matches[0] (already ordered by the client); a later high candidate does not rescue a low top.
    client = FakeClient([_candidate("LOW", "low"), _candidate("HIGH", "high")])
    assert track_lookup.lookup_track(client, "Artist", "Title", cache) is None


def test_second_call_same_pair_makes_no_client_call(cache):
    client = FakeClient([_candidate("TRK1", "high")])
    first = track_lookup.lookup_track(client, "Artist", "Title", cache)
    second = track_lookup.lookup_track(client, "Artist", "Title", cache)
    assert first == second
    assert len(client.calls) == 1


def test_case_and_spacing_do_not_change_the_cache_key(cache):
    client = FakeClient([_candidate("TRK1", "high")])
    track_lookup.lookup_track(client, "Artist Name", "Some Title", cache)
    result = track_lookup.lookup_track(client, "  artist   NAME ", "some   title ", cache)
    assert result["id"] == "TRK1"
    assert len(client.calls) == 1


def test_cached_miss_is_served_without_a_call(cache):
    client = FakeClient([])
    assert track_lookup.lookup_track(client, "Artist", "Title", cache) is None
    assert track_lookup.lookup_track(client, "Artist", "Title", cache) is None
    assert len(client.calls) == 1


def test_cached_miss_expires_after_30_days(cache, clock):
    client = FakeClient([])
    track_lookup.lookup_track(client, "Artist", "Title", cache)
    clock["at"] += timedelta(days=29)
    track_lookup.lookup_track(client, "Artist", "Title", cache)
    assert len(client.calls) == 1
    clock["at"] += timedelta(days=2)
    client.candidates = [_candidate("TRK9", "high")]
    assert track_lookup.lookup_track(client, "Artist", "Title", cache)["id"] == "TRK9"
    assert len(client.calls) == 2


def test_cached_hit_does_not_expire(cache, clock):
    client = FakeClient([_candidate("TRK1", "high")])
    track_lookup.lookup_track(client, "Artist", "Title", cache)
    clock["at"] += timedelta(days=90)
    assert track_lookup.lookup_track(client, "Artist", "Title", cache)["id"] == "TRK1"
    assert len(client.calls) == 1


@pytest.mark.parametrize("error", [RuntimeError("network"), SearchBudgetExhausted("budget used up")])
def test_client_error_propagates_and_caches_nothing(cache, error):
    client = FakeClient(error=error)
    with pytest.raises(type(error)):
        track_lookup.lookup_track(client, "Artist", "Title", cache)
    assert not os.path.exists(cache)


def test_error_after_a_good_cache_keeps_the_cache_unchanged(cache):
    track_lookup.lookup_track(FakeClient([_candidate("TRK1", "high")]), "Artist", "Title", cache)
    before = open(cache, encoding="utf-8").read()
    with pytest.raises(SearchBudgetExhausted):
        track_lookup.lookup_track(FakeClient(error=SearchBudgetExhausted("cap")), "Other", "Song", cache)
    assert open(cache, encoding="utf-8").read() == before


def test_corrupt_cache_file_is_treated_as_empty(cache):
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        fh.write("{not json")
    client = FakeClient([_candidate("TRK1", "high")])
    assert track_lookup.lookup_track(client, "Artist", "Title", cache)["id"] == "TRK1"
    assert len(client.calls) == 1
    with open(cache, encoding="utf-8") as fh:
        assert json.load(fh)  # rewritten as valid JSON


def test_non_dict_cache_file_is_treated_as_empty(cache):
    os.makedirs(os.path.dirname(cache), exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        json.dump(["not", "a", "dict"], fh)
    client = FakeClient([_candidate("TRK1", "high")])
    assert track_lookup.lookup_track(client, "Artist", "Title", cache)["id"] == "TRK1"


def test_default_cache_path_sits_under_repo_data_folder():
    assert track_lookup.DEFAULT_CACHE_PATH == os.path.join(REPO_ROOT, "data", "track_lookup_cache.json")

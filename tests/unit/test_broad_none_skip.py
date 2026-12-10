"""Opt-in skip: a broad fallback query that found nothing on an earlier run is not sent again while it is unchanged.

Default OFF. Only SPOTIFY_SKIP_KNOWN_NONE_BROAD=1 turns the skip on. Fakes only, never a live search.
"""
from datetime import date, timedelta

from spotify_tools import spotify_client as sc
from spotify_tools.matcher import search_query

FLAG = "SPOTIFY_SKIP_KNOWN_NONE_BROAD"
ARTIST, TITLE = "Charli XCX", "360"
BROAD = search_query(ARTIST, TITLE, strict=False)


def _track(**extra):
    base = {"primary_artist": ARTIST, "all_artists": [ARTIST], "title": TITLE, "album": "Album", "source_file": "a.xml"}
    return dict(base, **extra)


def _item(uri, artists, name="360"):
    return {"id": uri.rsplit(":", 1)[-1], "uri": uri, "name": name, "artists": [{"name": a} for a in artists],
            "album": {"name": "Album"}}


def _client(monkeypatch, per_query):
    queries = []

    def fake_retry(sp, method, **kwargs):
        queries.append(kwargs["q"])
        return {"tracks": {"items": per_query(len(queries))}}

    monkeypatch.setattr(sc, "_retry_call", fake_retry)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = object()
    return client, queries


def test_a_broad_none_is_recorded_and_searched_when_the_flag_is_off(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    client, queries = _client(monkeypatch, lambda n: [])
    track = _track()
    assert client.search_track(track) == []
    assert len(queries) == 2
    assert track["broad_none_query"] == BROAD


def test_a_known_none_broad_query_is_skipped_when_the_flag_is_on(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    client, queries = _client(monkeypatch, lambda n: [])
    track = _track(broad_none_query=BROAD, broad_none_date=date.today().isoformat())
    assert client.search_track(track) == []
    assert len(queries) == 1  # strict only; the broad query is known to find nothing


def test_a_changed_broad_query_is_searched_even_with_the_flag_on(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    client, queries = _client(monkeypatch, lambda n: [])
    client.search_track(_track(broad_none_query="an older broad query"))
    assert len(queries) == 2


def test_the_skip_does_not_happen_when_the_flag_is_off(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    client, queries = _client(monkeypatch, lambda n: [])
    client.search_track(_track(broad_none_query=BROAD))
    assert len(queries) == 2


def test_a_broad_hit_clears_the_recorded_none(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    hit = _item("spotify:track:hit", [ARTIST])
    client, queries = _client(monkeypatch, lambda n: [] if n == 1 else [hit])
    track = _track(broad_none_query=BROAD)
    client.search_track(track)
    assert len(queries) == 2
    assert "broad_none_query" not in track


def test_expiry_a_broad_none_older_than_30_days_is_searched_again(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    client, queries = _client(monkeypatch, lambda n: [])
    old = (date.today() - timedelta(days=31)).isoformat()
    client.search_track(_track(broad_none_query=BROAD, broad_none_date=old))
    assert BROAD in queries


def test_expiry_a_broad_none_within_30_days_is_still_skipped(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    client, queries = _client(monkeypatch, lambda n: [])
    recent = (date.today() - timedelta(days=5)).isoformat()
    client.search_track(_track(broad_none_query=BROAD, broad_none_date=recent))
    assert BROAD not in queries
    assert len(queries) == 1


def test_expiry_a_broad_none_with_no_date_is_searched(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    client, queries = _client(monkeypatch, lambda n: [])
    client.search_track(_track(broad_none_query=BROAD))
    assert BROAD in queries


def test_expiry_an_unparsable_or_non_string_date_is_searched(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    for bad in ("not-a-date", 12345):
        client, queries = _client(monkeypatch, lambda n: [])
        client.search_track(_track(broad_none_query=BROAD, broad_none_date=bad))
        assert BROAD in queries, bad


def test_expiry_a_new_broad_none_records_today_when_the_flag_is_off(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    client, queries = _client(monkeypatch, lambda n: [])
    track = _track()
    client.search_track(track)
    assert track["broad_none_date"] == date.today().isoformat()

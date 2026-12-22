"""Tests for src/spotify_tools/open_playlist.py: playlist helpers only."""

import pytest

from spotify_tools import open_playlist
from spotify_tools.open_playlist import (
    build_search_url,
    extract_playlist_id,
    format_track_lines,
)


def test_main_caches_nothing_when_the_track_read_is_partial(monkeypatch):
    """A later-page failure must not write a partial track list to the cache."""
    saved = []

    class _Client:
        def __init__(self, config):
            pass

        def get_playlist_tracks(self, playlist_id, strict=False):
            if strict:
                raise RuntimeError("later page failed")
            return [("Akon", "Alpha")]  # the old non-strict walk: a partial list, no error

    monkeypatch.setattr(open_playlist, "RealSpotifyClient", _Client)
    monkeypatch.setattr(open_playlist, "load_config", lambda path: {"id": "x"})
    monkeypatch.setattr(open_playlist, "_load_cache", lambda playlist_id: None)
    monkeypatch.setattr(open_playlist, "_save_cache", lambda playlist_id, tracks: saved.append(tracks))
    monkeypatch.setattr("builtins.input", lambda prompt="": "EXAMPLEPLAYLISTID0000")

    with pytest.raises(RuntimeError):
        open_playlist.main()
    assert saved == []


def test_format_track_lines_sorts_by_primary_artist_then_title():
    tracks = [
        ("Zara Larsson", "Last"),
        ("Akon", "Zeta"),
        ("Akon", "Alpha"),
        ("KYLE & Joshua Golden", "But Cha"),
    ]
    assert format_track_lines(tracks) == [
        "Akon - Alpha",
        "Akon - Zeta",
        "KYLE & Joshua Golden - But Cha",
        "Zara Larsson - Last",
    ]


def test_format_track_lines_empty_list():
    assert format_track_lines([]) == []


def test_format_track_lines_does_not_mutate_input():
    tracks = [("Zara Larsson", "Last"), ("Akon", "First")]
    format_track_lines(tracks)
    assert tracks == [("Zara Larsson", "Last"), ("Akon", "First")]


def test_no_external_opening_code_remains():
    leftovers = [n for n in dir(open_playlist)
                 if "open_in" in n.lower() or n == "webbrowser"]
    assert leftovers == []


def test_extract_playlist_id_from_url():
    url = "https://open.spotify.com/playlist/EXAMPLEPLAYLISTID0000?si=abc"
    assert extract_playlist_id(url) == "EXAMPLEPLAYLISTID0000"


def test_extract_playlist_id_raw_id_passthrough():
    assert extract_playlist_id("  EXAMPLEPLAYLISTID0000 ") == "EXAMPLEPLAYLISTID0000"


def test_build_search_url_escapes_slash_and_ampersand():
    url = build_search_url("AC/DC", "Rock & Roll")
    assert url == "https://open.spotify.com/search/AC%2FDC%20Rock%20%26%20Roll"


def test_build_search_url_is_public():
    from spotify_tools import PUBLIC_API
    assert "build_search_url" in PUBLIC_API

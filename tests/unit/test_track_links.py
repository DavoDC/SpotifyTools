"""One builder for Spotify track URLs and URI track ids."""

from spotify_tools import open_playlist, spotify_interface
from spotify_tools.spotify_interface import track_id_from_uri, track_url


def test_track_url_builds_link():
    assert track_url("abc") == "https://open.spotify.com/track/abc"


def test_track_url_empty_or_none_returns_empty():
    assert track_url("") == ""
    assert track_url(None) == ""


def test_track_id_from_uri_returns_last_part():
    assert track_id_from_uri("spotify:track:abc") == "abc"


def test_track_id_from_uri_empty_or_none_returns_none():
    assert track_id_from_uri("") is None
    assert track_id_from_uri(None) is None


def test_open_playlist_reexports_track_url():
    assert open_playlist.track_url is spotify_interface.track_url

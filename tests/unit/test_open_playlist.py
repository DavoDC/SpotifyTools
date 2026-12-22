"""Tests for src/spotify_tools/open_playlist.py: playlist helpers only."""

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from spotify_tools import open_playlist
from spotify_tools.open_playlist import (
    build_search_url,
    extract_playlist_id,
    format_track_lines,
)

SRC_DIR = Path(__file__).resolve().parents[2] / "src"


def test_import_leaves_root_logger_untouched():
    """Importing the module must not reconfigure logging for whoever imports it."""
    probe = (
        "import logging, json\n"
        "root = logging.getLogger()\n"
        "before = [root.level, len(root.handlers)]\n"
        "import spotify_tools.open_playlist\n"
        "after = [root.level, len(root.handlers)]\n"
        "print(json.dumps([before, after]))\n"
    )
    env = dict(os.environ, PYTHONPATH=str(SRC_DIR))
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                         text=True, timeout=60, env=env, check=True).stdout
    before, after = json.loads(out.strip().splitlines()[-1])
    assert before == after
    assert after[0] == logging.WARNING
    assert after[1] == 0


def test_module_logger_is_named_after_module_and_has_no_handlers_at_import():
    assert open_playlist.logger.name == "spotify_tools.open_playlist"
    assert open_playlist.logger.handlers == []


def test_main_sets_up_logging_only_when_run(monkeypatch):
    calls = []
    monkeypatch.setattr(open_playlist, "_setup_logging", lambda: calls.append(1))
    monkeypatch.setattr("builtins.input", lambda prompt="": "")
    with pytest.raises(SystemExit):
        open_playlist.main()
    assert calls == [1]


@pytest.mark.parametrize("raw, expected", [
    ("https://open.spotify.com/playlist/EXAMPLEPLAYLISTID0000?si=abc", "EXAMPLEPLAYLISTID0000"),
    ("spotify:playlist:EXAMPLEPLAYLISTID0000", "EXAMPLEPLAYLISTID0000"),
    ("EXAMPLEPLAYLISTID0000", "EXAMPLEPLAYLISTID0000"),
])
def test_extract_reduces_url_uri_and_bare_id_to_id(raw, expected):
    assert extract_playlist_id(raw) == expected


@pytest.mark.parametrize("raw", [
    "../../etc/passwd",
    "..\\..\\secret",
    "abc/def",
    "https://example.com/playlist/../x",
    "bad id with spaces",
    "",
])
def test_extract_rejects_ids_that_are_not_plain_alphanumeric(raw):
    with pytest.raises(ValueError):
        extract_playlist_id(raw)


def test_main_rejects_bad_playlist_before_any_api_call(monkeypatch, capsys):
    touched = []

    class _Client:
        def __init__(self, config):
            touched.append("client")

    monkeypatch.setattr(open_playlist, "_setup_logging", lambda: None)
    monkeypatch.setattr(open_playlist, "RealSpotifyClient", _Client)
    monkeypatch.setattr(open_playlist, "load_config", lambda path: touched.append("config") or {})
    monkeypatch.setattr(open_playlist, "_load_cache", lambda pid: touched.append("cache") or None)
    monkeypatch.setattr("builtins.input", lambda prompt="": "../../etc/passwd")

    with pytest.raises(SystemExit) as exc:
        open_playlist.main()
    assert exc.value.code != 0
    assert touched == []
    assert "playlist" in capsys.readouterr().out.lower()


def test_load_cache_corrupt_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(open_playlist, "CACHE_DIR", str(tmp_path))
    (tmp_path / "EXAMPLEPLAYLISTID0000.json").write_text("{not json", encoding="utf-8")
    assert open_playlist._load_cache("EXAMPLEPLAYLISTID0000") is None


@pytest.mark.parametrize("payload", ['{"a": 1}', '"text"', "42", "null"])
def test_load_cache_non_list_returns_none(tmp_path, monkeypatch, payload):
    monkeypatch.setattr(open_playlist, "CACHE_DIR", str(tmp_path))
    (tmp_path / "EXAMPLEPLAYLISTID0000.json").write_text(payload, encoding="utf-8")
    assert open_playlist._load_cache("EXAMPLEPLAYLISTID0000") is None


def test_load_cache_valid_list_is_returned(tmp_path, monkeypatch):
    monkeypatch.setattr(open_playlist, "CACHE_DIR", str(tmp_path))
    (tmp_path / "EXAMPLEPLAYLISTID0000.json").write_text('[["Akon", "Alpha"]]', encoding="utf-8")
    assert open_playlist._load_cache("EXAMPLEPLAYLISTID0000") == [["Akon", "Alpha"]]


def test_save_cache_uses_atomic_write_json(tmp_path, monkeypatch):
    monkeypatch.setattr(open_playlist, "CACHE_DIR", str(tmp_path))
    written = []
    monkeypatch.setattr(open_playlist, "atomic_write_json",
                        lambda path, data, indent=None: written.append((path, data, indent)))
    open_playlist._save_cache("EXAMPLEPLAYLISTID0000", [("Akon", "Alpha")])
    assert written == [(str(tmp_path / "EXAMPLEPLAYLISTID0000.json"), [("Akon", "Alpha")], 2)]


def test_save_cache_round_trips_through_load(tmp_path, monkeypatch):
    monkeypatch.setattr(open_playlist, "CACHE_DIR", str(tmp_path))
    open_playlist._save_cache("EXAMPLEPLAYLISTID0000", [["Akon", "Alpha"]])
    assert open_playlist._load_cache("EXAMPLEPLAYLISTID0000") == [["Akon", "Alpha"]]
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".tmp"]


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

    monkeypatch.setattr(open_playlist, "_setup_logging", lambda: None)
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

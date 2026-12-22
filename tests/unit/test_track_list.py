"""Tests for src/spotify_tools/track_list.py - loading a library from a directory, JSON, or CSV."""

import json
import os

import pytest

from spotify_tools.track_list import load_tracks
from spotify_tools.xml_parser import parse_library


MINIMAL_XML = """<?xml version="1.0" encoding="utf-8"?>
<Track>
  <Title>Song A</Title>
  <Artists>Artist One; Artist Two</Artists>
  <Album>Album A</Album>
  <Year>2001</Year>
  <Length>00:03:21.500</Length>
</Track>
"""


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


# ── directory: delegates to parse_library unchanged ──────────────────────────

def test_directory_delegates_to_parse_library(tmp_path):
    (tmp_path / "a.xml").write_text(MINIMAL_XML, encoding="utf-8")
    assert load_tracks(str(tmp_path)) == parse_library(str(tmp_path))


def test_directory_returns_the_parse_library_track_shape(tmp_path):
    (tmp_path / "a.xml").write_text(MINIMAL_XML, encoding="utf-8")
    track = load_tracks(str(tmp_path))[0]
    assert track["title"] == "Song A"
    assert track["primary_artist"] == "Artist One"
    assert track["source_file"] == "a.xml"


# ── JSON ─────────────────────────────────────────────────────────────────────

def test_json_list_returns_parse_library_shape(tmp_path):
    path = _write(tmp_path, "tracks.json", json.dumps([
        {"artist": "Artist One; Artist Two", "title": "Song A", "album": "Album A",
         "year": 2001, "duration_ms": 201500},
    ]))
    tracks = load_tracks(path)
    assert tracks == [{
        "title": "Song A",
        "primary_artist": "Artist One",
        "all_artists": ["Artist One", "Artist Two"],
        "album": "Album A",
        "year": "2001",
        "duration_ms": 201500,
        "source_file": "tracks.json",
    }]


def test_json_optional_fields_default_when_missing(tmp_path):
    path = _write(tmp_path, "tracks.json", json.dumps([{"artist": "Solo", "title": "Only"}]))
    track = load_tracks(path)[0]
    assert track["album"] == ""
    assert track["year"] is None
    assert track["duration_ms"] is None
    assert track["all_artists"] == ["Solo"]


def test_json_skips_rows_missing_artist_or_title(tmp_path, capsys):
    path = _write(tmp_path, "tracks.json", json.dumps([
        {"artist": "Good", "title": "Keep"},
        {"title": "No artist"},
        {"artist": "No title"},
        {"artist": "  ", "title": "Blank artist"},
        {"artist": "Blank title", "title": ""},
        "not an object",
    ]))
    tracks = load_tracks(path)
    assert [t["title"] for t in tracks] == ["Keep"]
    assert "[WARN]" in capsys.readouterr().out


def test_json_bad_optional_duration_keeps_row(tmp_path):
    path = _write(tmp_path, "tracks.json", json.dumps([
        {"artist": "A", "title": "B", "duration_ms": "not a number"},
    ]))
    tracks = load_tracks(path)
    assert len(tracks) == 1
    assert tracks[0]["duration_ms"] is None


def test_json_invalid_file_warns_and_returns_empty(tmp_path, capsys):
    path = _write(tmp_path, "broken.json", "[{not json")
    assert load_tracks(path) == []
    assert "[WARN]" in capsys.readouterr().out


def test_json_not_a_list_warns_and_returns_empty(tmp_path, capsys):
    path = _write(tmp_path, "tracks.json", json.dumps({"artist": "A", "title": "B"}))
    assert load_tracks(path) == []
    assert "[WARN]" in capsys.readouterr().out


# ── CSV ──────────────────────────────────────────────────────────────────────

def test_csv_header_row_returns_parse_library_shape(tmp_path):
    path = _write(tmp_path, "tracks.csv",
                  "artist,title,album,year,duration_ms\n"
                  "Artist One;Artist Two,Song A,Album A,2001,201500\n")
    assert load_tracks(path) == [{
        "title": "Song A",
        "primary_artist": "Artist One",
        "all_artists": ["Artist One", "Artist Two"],
        "album": "Album A",
        "year": "2001",
        "duration_ms": 201500,
        "source_file": "tracks.csv",
    }]


def test_csv_skips_rows_missing_required_fields(tmp_path, capsys):
    path = _write(tmp_path, "tracks.csv",
                  "artist,title\n"
                  "Good,Keep\n"
                  ",No artist\n"
                  "No title,\n")
    tracks = load_tracks(path)
    assert [t["title"] for t in tracks] == ["Keep"]
    assert "[WARN]" in capsys.readouterr().out


def test_csv_blank_optional_fields_become_defaults(tmp_path):
    path = _write(tmp_path, "tracks.csv", "artist,title,album,year,duration_ms\nA,B,,,\n")
    track = load_tracks(path)[0]
    assert track["album"] == ""
    assert track["year"] is None
    assert track["duration_ms"] is None


def test_csv_ignores_extra_columns(tmp_path):
    path = _write(tmp_path, "tracks.csv", "artist,title,genre\nA,B,Rock\n")
    track = load_tracks(path)[0]
    assert track["title"] == "B"
    assert "genre" not in track


def test_csv_without_artist_or_title_column_warns_and_returns_empty(tmp_path, capsys):
    path = _write(tmp_path, "tracks.csv", "name,album\nB,C\n")
    assert load_tracks(path) == []
    assert "[WARN]" in capsys.readouterr().out


# ── unsupported input ────────────────────────────────────────────────────────

def test_unsupported_file_extension_raises(tmp_path):
    path = _write(tmp_path, "tracks.txt", "artist,title\nA,B\n")
    with pytest.raises(ValueError):
        load_tracks(path)


def test_missing_path_without_list_extension_delegates_to_parse_library(tmp_path):
    missing = str(tmp_path / "no_such_library")
    assert not os.path.exists(missing)
    assert load_tracks(missing) == parse_library(missing) == []

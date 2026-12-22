import pytest
from spotify_tools.xml_parser import parse_track, parse_library, parse_length_ms
import xml.etree.ElementTree as ET
import os

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures", "AUDIO_MIRROR")


SAMPLE_XML = """<Track>
  <Title>bbycakes</Title>
  <Artists>Mura Masa;Lil Uzi Vert;PinkPantheress;Shygirl</Artists>
  <Album>bbycakes</Album>
  <Year>2022</Year>
  <TrackNumber>1</TrackNumber>
  <Genres>Electro</Genres>
  <Length>00:02:53.5290000</Length>
  <AlbumCoverCount>1</AlbumCoverCount>
  <Compilation>True</Compilation>
</Track>"""


def test_parse_track_title():
    root = ET.fromstring(SAMPLE_XML)
    track = parse_track(root)
    assert track["title"] == "bbycakes"

def test_parse_track_primary_artist():
    root = ET.fromstring(SAMPLE_XML)
    track = parse_track(root)
    assert track["primary_artist"] == "Mura Masa"

def test_parse_track_all_artists():
    root = ET.fromstring(SAMPLE_XML)
    track = parse_track(root)
    assert track["all_artists"] == ["Mura Masa", "Lil Uzi Vert", "PinkPantheress", "Shygirl"]

def test_parse_track_album():
    root = ET.fromstring(SAMPLE_XML)
    track = parse_track(root)
    assert track["album"] == "bbycakes"

def test_parse_track_year():
    root = ET.fromstring(SAMPLE_XML)
    track = parse_track(root)
    assert track["year"] == "2022"

def test_parse_track_single_artist():
    xml = "<Track><Title>Lose Yourself</Title><Artists>Eminem</Artists><Album>8 Mile</Album><Year>2002</Year></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["primary_artist"] == "Eminem"
    assert track["all_artists"] == ["Eminem"]

def test_parse_track_missing_year():
    xml = "<Track><Title>Test</Title><Artists>Artist</Artists><Album>Album</Album></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["year"] is None

def test_parse_track_missing_title_returns_empty_string():
    xml = "<Track><Artists>Artist</Artists><Album>Album</Album></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["title"] == ""

def test_parse_track_empty_artists_returns_empty():
    xml = "<Track><Title>Test</Title><Artists></Artists><Album>Album</Album></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["primary_artist"] == ""
    assert track["all_artists"] == []

def test_parse_track_missing_artists_returns_empty():
    xml = "<Track><Title>Test</Title><Album>Album</Album></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["primary_artist"] == ""
    assert track["all_artists"] == []


# ── parse_library() - tests against real fixture files on disk ────────────────

def test_parse_library_track_count():
    # 4 valid XML files + 1 broken = 4 tracks returned
    tracks = parse_library(FIXTURES_DIR)
    assert len(tracks) == 4

def test_parse_library_finds_nested_artist_track():
    tracks = parse_library(FIXTURES_DIR)
    titles = [t["title"] for t in tracks]
    assert "My Name Is" in titles

def test_parse_library_finds_compilation_track():
    tracks = parse_library(FIXTURES_DIR)
    titles = [t["title"] for t in tracks]
    assert "Some Song" in titles

def test_parse_library_finds_miscellaneous_track():
    tracks = parse_library(FIXTURES_DIR)
    titles = [t["title"] for t in tracks]
    assert "No Year Track" in titles

def test_parse_library_multi_artist_track():
    tracks = parse_library(FIXTURES_DIR)
    bbycakes = next(t for t in tracks if t["title"] == "bbycakes")
    assert bbycakes["primary_artist"] == "Mura Masa"
    assert len(bbycakes["all_artists"]) == 4

def test_parse_library_missing_year_is_none():
    tracks = parse_library(FIXTURES_DIR)
    no_year = next(t for t in tracks if t["title"] == "No Year Track")
    assert no_year["year"] is None

def test_parse_library_skips_broken_xml():
    # broken.xml must not crash the run - should just be skipped
    tracks = parse_library(FIXTURES_DIR)
    source_files = [t["source_file"] for t in tracks]
    assert "broken.xml" not in source_files

def test_parse_library_includes_source_file():
    tracks = parse_library(FIXTURES_DIR)
    assert all("source_file" in t for t in tracks)


# parse_length_ms and duration_ms

def test_parse_length_ms_whole_minutes():
    assert parse_length_ms("00:03:00.0000000") == 180000

def test_parse_length_ms_fraction_truncated_to_ms():
    assert parse_length_ms("00:03:25.4930000") == 205493

def test_parse_length_ms_no_fraction():
    assert parse_length_ms("01:00:00") == 3600000

def test_parse_length_ms_none_is_none():
    assert parse_length_ms(None) is None

def test_parse_length_ms_empty_is_none():
    assert parse_length_ms("") is None

def test_parse_length_ms_garbage_is_none():
    assert parse_length_ms("garbage") is None

def test_parse_track_reads_length_as_duration_ms():
    xml = "<Track><Title>Test</Title><Length>00:03:00.0000000</Length></Track>"
    root = ET.fromstring(xml)
    track = parse_track(root)
    assert track["duration_ms"] == 180000


# non-ASCII digits: str.isdigit() accepts them but int() may not, so they must be rejected

def test_parse_length_ms_superscript_seconds_is_none():
    assert parse_length_ms("00:00:\u00b2") is None

def test_parse_length_ms_arabic_indic_digit_is_none():
    assert parse_length_ms("00:00:\u0661") is None

def test_parse_length_ms_arabic_indic_hours_is_none():
    assert parse_length_ms("\u0661\u0662:00:00") is None

def test_parse_length_ms_superscript_fraction_is_none():
    assert parse_length_ms("00:00:01.\u00b2") is None


def test_parse_library_bad_length_keeps_other_tracks(tmp_path):
    # one track with a superscript length must not abort the whole library read
    good_a = "<Track><Title>Good A</Title><Length>00:03:00.0000000</Length></Track>"
    bad = "<Track><Title>Bad</Title><Length>00:00:\u00b2</Length></Track>"
    good_b = "<Track><Title>Good B</Title><Length>00:01:00.0000000</Length></Track>"
    (tmp_path / "a.xml").write_text(good_a, encoding="utf-8")
    (tmp_path / "bad.xml").write_text(bad, encoding="utf-8")
    (tmp_path / "b.xml").write_text(good_b, encoding="utf-8")
    tracks = parse_library(str(tmp_path))
    by_title = {t["title"]: t for t in tracks}
    assert set(by_title) == {"Good A", "Bad", "Good B"}
    assert by_title["Good A"]["duration_ms"] == 180000
    assert by_title["Good B"]["duration_ms"] == 60000
    assert by_title["Bad"]["duration_ms"] is None

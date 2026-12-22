"""Library input that is silently incomplete must report a problem, so nothing is removed."""
import os

from spotify_tools import xml_parser
from spotify_tools.track_list import load_tracks

GOOD = "<Track><Title>360</Title><Artists>Charli XCX</Artists></Track>"


def test_unreadable_subfolder_is_reported(tmp_path, monkeypatch):
    (tmp_path / "a.xml").write_text(GOOD, encoding="utf-8")
    (tmp_path / "locked").mkdir()
    real = os.scandir

    def scandir(path="."):
        if os.path.basename(str(path)) == "locked":
            raise PermissionError(13, "denied", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    problems = []
    assert len(xml_parser.parse_library(str(tmp_path), problems)) == 1
    assert problems


def test_unclosed_csv_quote_is_reported(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text('artist,title\nA,one\nA,"two\nA,three\n', encoding="utf-8")
    problems = []
    load_tracks(str(path), problems)
    assert problems


def test_xml_without_title_or_artist_is_reported_and_left_out(tmp_path):
    (tmp_path / "a.xml").write_text(GOOD, encoding="utf-8")
    (tmp_path / "b.xml").write_text("<Track/>", encoding="utf-8")
    (tmp_path / "c.xml").write_text("<Track><Artists>X</Artists></Track>", encoding="utf-8")
    problems = []
    assert [t["title"] for t in xml_parser.parse_library(str(tmp_path), problems)] == ["360"]
    assert len(problems) == 2

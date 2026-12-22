"""A track list that could only be read in part must report it, so no removals run."""
import json

import pytest

from spotify_tools.track_list import load_tracks

GOOD = {"artist": "Artist", "title": "Title"}
CSV_HEAD = "artist,title\n"


@pytest.mark.parametrize("name,content", [
    ("broken.json", "{not json"),
    ("notalist.json", '{"artist": "a"}'),
    ("badrow.json", json.dumps([GOOD, "text"])),
    ("notitle.json", json.dumps([GOOD, {"artist": "a"}])),
    ("noheader.csv", "foo,bar\n1,2\n"),
    ("notitle.csv", CSV_HEAD + "Artist,Title\nOnly,\n"),
])
def test_partial_list_reports_a_problem(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    problems = []
    load_tracks(str(path), problems)
    assert problems and name in problems[0]


@pytest.mark.parametrize("name,content", [
    ("ok.json", json.dumps([GOOD])),
    ("ok.csv", CSV_HEAD + "Artist,Title\n"),
    ("empty.json", "[]"),
])
def test_complete_list_reports_nothing(tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    problems = []
    load_tracks(str(path), problems)
    assert problems == []

"""A run that skipped removals must not claim the playlist is fully in sync; public source carries no tracker IDs."""
import os
import pathlib
import re
import tempfile

from tests.unit.test_partial_input_removals import GOOD, STALE, _RecordingClient, _fixture, _library_dir, _run

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"


def _second_run(d, capsys, extra):
    history_path = os.path.join(d, "history.json")
    _run(d, _RecordingClient(fixture_data=_fixture()), _library_dir(d), history_path)
    capsys.readouterr()
    fixture = _fixture()
    fixture["initial_playlist"] = [STALE, GOOD]
    _run(d, _RecordingClient(fixture_data=fixture), _library_dir(d, extra), history_path)
    return capsys.readouterr().out


def test_skipped_removals_are_not_reported_as_fully_in_sync(capsys):
    with tempfile.TemporaryDirectory() as d:
        out = _second_run(d, capsys, {"bad.xml": "<Track><Title>"})
    assert "Skipping playlist removals" in out
    assert "fully in sync" not in out
    assert "removals were skipped" in out


def test_clean_up_to_date_run_still_says_fully_in_sync(capsys):
    with tempfile.TemporaryDirectory() as d:
        history_path = os.path.join(d, "history.json")
        library = _library_dir(d)
        _run(d, _RecordingClient(fixture_data=_fixture()), library, history_path)
        capsys.readouterr()
        fixture = _fixture()
        fixture["initial_playlist"] = [GOOD]
        _run(d, _RecordingClient(fixture_data=fixture), library, history_path)
    assert "fully in sync" in capsys.readouterr().out


def test_source_comments_carry_no_tracker_ids():
    hits = [f"{p.name}: {m}" for p in SRC.rglob("*.py")
            for m in re.findall(r"\b(?:RATE|BL|ST|WS|SEC)-\d+", p.read_text(encoding="utf-8"))]
    assert hits == []

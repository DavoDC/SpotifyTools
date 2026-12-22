"""A damaged history file is kept for recovery, and a backup stand-in counts as partial input."""
import json

from spotify_tools.history_store import CURRENT_VERSION, HistoryStore

OLD = {"version": CURRENT_VERSION, "tracks": {}}


def _contents(folder):
    return [p.read_bytes() for p in folder.iterdir() if p.is_file()]


def test_unreadable_history_survives_the_next_save(tmp_path):
    path = tmp_path / "history.json"
    path.write_text("{damaged but precious", encoding="utf-8")
    store = HistoryStore(str(path))
    history = store.load()
    store.create_backup()
    store.save(history)
    store.create_backup()
    store.save(history)
    assert b"{damaged but precious" in _contents(tmp_path)


def test_loading_the_backup_is_reported_as_partial(tmp_path):
    path = tmp_path / "history.json"
    (tmp_path / "history.json.bak").write_text(json.dumps(OLD), encoding="utf-8")
    problems = []
    HistoryStore(str(path)).load(problems)
    assert problems


def test_healthy_and_first_run_report_nothing(tmp_path):
    path = tmp_path / "history.json"
    problems = []
    store = HistoryStore(str(path))
    store.save(store.load(problems))
    store.load(problems)
    assert problems == []
    assert len(_contents(tmp_path)) == 1

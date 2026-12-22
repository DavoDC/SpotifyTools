"""Every distinct damaged history file is kept, and the same damage is not copied twice."""
from spotify_tools.history_store import HistoryStore


def _contents(folder):
    return [p.read_bytes() for p in folder.iterdir() if p.is_file()]


def test_a_later_damaged_history_is_kept_too(tmp_path):
    path = tmp_path / "history.json"
    store = HistoryStore(str(path))
    for damaged in (b"{first damage", b"{second damage"):
        path.write_bytes(damaged)
        store.load()
    kept = _contents(tmp_path)
    assert b"{first damage" in kept
    assert b"{second damage" in [p.read_bytes() for p in tmp_path.iterdir() if p.name != "history.json"]


def test_the_same_damage_is_copied_once(tmp_path):
    path = tmp_path / "history.json"
    path.write_bytes(b"{same damage")
    store = HistoryStore(str(path))
    for _ in range(3):
        store.load()
    assert len(_contents(tmp_path)) == 2

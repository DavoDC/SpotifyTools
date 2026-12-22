"""A history file that exists but cannot be read right now must never be overwritten."""
import builtins
import json

import pytest

from spotify_tools.history_store import CURRENT_VERSION, HistoryStore

GOOD = {"version": CURRENT_VERSION, "tracks": {"a|b": {"state": "unmatched"}}}


def test_momentarily_unreadable_history_is_not_replaced(tmp_path, monkeypatch):
    path = tmp_path / "history.json"
    path.write_text(json.dumps(GOOD), encoding="utf-8")
    before = path.read_bytes()
    real = builtins.open

    def flaky(file, mode="r", *args, **kwargs):
        if str(file) == str(path) and "w" not in mode:
            raise PermissionError(13, "locked", str(file))
        return real(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", flaky)
    store = HistoryStore(str(path))
    with pytest.raises(OSError):
        store.load()
    monkeypatch.undo()
    assert path.read_bytes() == before

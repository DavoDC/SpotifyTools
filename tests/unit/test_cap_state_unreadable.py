"""A cap state file that exists but cannot be read is unknown history, not "no state"."""
import builtins
import os

import pytest

from spotify_tools import search_budget as sb

SAVED = '{"hourly": 30, "daily": 80, "changed_at": 1}'


@pytest.fixture
def unreadable(tmp_path, monkeypatch):
    path = tmp_path / "cap_state.json"
    path.write_text(SAVED, encoding="utf-8")
    real_open = builtins.open

    def fake_open(file, mode="r", *args, **kwargs):
        if os.path.abspath(str(file)) == str(path) and "r" in mode:
            raise PermissionError("denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    return path, real_open


def _budget(tmp_path):
    return sb.SearchBudget(str(tmp_path / "search_ledger.json"), now=lambda: 2.0)


def test_unreadable_cap_state_applies_the_floor_caps(tmp_path, unreadable):
    assert _budget(tmp_path).caps() == (sb.HOURLY_FLOOR, sb.DAILY_FLOOR)


def test_on_block_leaves_an_unreadable_cap_state_alone(tmp_path, unreadable):
    path, real_open = unreadable
    _budget(tmp_path).on_block()
    with real_open(path, "r", encoding="utf-8") as fh:
        assert fh.read() == SAVED


def test_missing_cap_state_still_means_the_ceilings(tmp_path):
    b = _budget(tmp_path)
    assert b.caps() == (sb.HOURLY_CAP, sb.DAILY_CAP)

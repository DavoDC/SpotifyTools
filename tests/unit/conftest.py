"""Keep every unit test off the real data/ folder.

The search budget and the block ledger default to files under REPO_ROOT/data.
Each test gets its own copies under tmp_path, so a test that reaches _retry_call
can never write the real ledgers.
"""
import pytest

from spotify_tools import spotify_client as sc
from spotify_tools.search_budget import CallBudget, SearchBudget


@pytest.fixture(autouse=True)
def _isolate_spotify_ledgers(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "_search_budget", SearchBudget(str(tmp_path / "search_ledger.json")))
    monkeypatch.setattr(sc, "_call_budget_store", CallBudget(str(tmp_path / "call_ledger.json")))
    monkeypatch.setattr(sc, "BLOCK_LEDGER_PATH", str(tmp_path / "block_ledger.jsonl"))

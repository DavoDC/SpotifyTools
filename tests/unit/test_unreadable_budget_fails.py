"""An unreadable budget ledger or a failed duplicate scan must end the run as an error, not as done."""
import os

import pytest

from spotify_tools import search_budget as sb
from spotify_tools import spotify_client as sc
from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

XML = ("<Track><Title>360</Title><Artists>Charli XCX</Artists>"
       "<Album>BRAT</Album><Year>2024</Year></Track>")


class _Api:
    def current_user(self):
        raise AssertionError("no request may be sent")


def test_unreadable_call_ledger_raises_its_own_error(tmp_path, monkeypatch):
    ledger = tmp_path / "call_ledger.json"
    ledger.mkdir()  # exists, cannot be read
    monkeypatch.setattr(sc, "_call_budget_store", sb.CallBudget(str(ledger)))
    with pytest.raises(sb.BudgetUnreadable):
        sc._retry_call(_Api(), "current_user")


def test_budget_unreadable_is_not_an_exhausted_budget():
    assert not issubclass(sb.BudgetUnreadable, sb.SearchBudgetExhausted)


def _run(tmp_path, client):
    lib = tmp_path / "lib"
    os.makedirs(lib, exist_ok=True)
    (lib / "a.xml").write_text(XML, encoding="utf-8")
    history_path = str(tmp_path / "history.json")
    config = {"spotify_client_id": "t", "spotify_client_secret": "t",
              "spotify_redirect_uri": "http://localhost:8888", "spotify_playlist_id": "pl",
              "library_path": str(lib)}
    return run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                        history_path=history_path, report_dir=str(tmp_path / "reports"),
                        search_delay=0, interactive=False)


@pytest.mark.parametrize("method,error", [
    ("get_playlist_uris", sb.BudgetUnreadable if hasattr(sb, "BudgetUnreadable") else RuntimeError),
    ("find_duplicates", RuntimeError),
])
def test_run_reports_the_error(tmp_path, method, error):
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": [], "search_responses": {}})

    def boom(*args, **kwargs):
        raise error("boom")

    setattr(client, method, boom)
    result = _run(tmp_path, client)
    assert "boom" in result["error"]

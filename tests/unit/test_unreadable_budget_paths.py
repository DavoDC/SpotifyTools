"""Each handling of BudgetUnreadable must propagate (or end the search stage), never become a soft failure.

Every test here fails if the matching except clause is deleted from src. The real client is built by
RealSpotifyClient.__init__ with the OAuth manager replaced; _retry_call is replaced so the one call
under test raises BudgetUnreadable. No network, no data/ files.
"""
import os

import pytest

from spotify_tools import search_budget as sb
from spotify_tools import spotify_client as sc
from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

XML = ("<Track><Title>{title}</Title><Artists>Charli XCX</Artists>"
       "<Album>BRAT</Album><Year>2024</Year></Track>")


class _FakeOAuth:
    def __init__(self, **kwargs):
        pass

    def get_access_token(self, *args, **kwargs):
        return "dummy-token"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(sc, "SpotifyOAuth", _FakeOAuth)
    monkeypatch.setattr(sc, "CACHE_PATH", str(tmp_path / ".cache"))
    config = {"spotify_client_id": "t", "spotify_client_secret": "t",
              "spotify_redirect_uri": "http://127.0.0.1/callback"}
    return sc.RealSpotifyClient(config)


def _only_method_raises(method_name):
    """A stand-in for _retry_call: the named call raises BudgetUnreadable, any other call is a bug."""
    def fake(sp, name, *args, **kwargs):
        if name == method_name:
            raise sb.BudgetUnreadable("ledger unreadable")
        raise AssertionError(f"unexpected call {name}")
    return fake


def test_playlist_page_walk_reraises_budget_unreadable(client, monkeypatch):
    # strict=False with a label: a generic error would be logged and the walk ended silently.
    monkeypatch.setattr(sc, "_retry_call", _only_method_raises("next"))
    page = {"items": [], "next": "https://api.example/next"}
    with pytest.raises(sb.BudgetUnreadable):
        list(client._iter_playlist_pages(page, "playlist page {page}", strict=False))


def test_add_tracks_propagates_budget_unreadable(client, monkeypatch):
    monkeypatch.setattr(sc, "_retry_call", _only_method_raises("_post"))
    with pytest.raises(sb.BudgetUnreadable):
        client.add_tracks("pl", ["spotify:track:1", "spotify:track:2"])


def test_remove_tracks_propagates_budget_unreadable(client, monkeypatch):
    monkeypatch.setattr(sc, "_retry_call", _only_method_raises("_delete"))
    with pytest.raises(sb.BudgetUnreadable):
        client.remove_tracks("pl", ["spotify:track:1", "spotify:track:2"])


def test_remove_liked_tracks_propagates_budget_unreadable(client, monkeypatch):
    monkeypatch.setattr(sc, "_retry_call", _only_method_raises("current_user_saved_tracks_delete"))
    with pytest.raises(sb.BudgetUnreadable):
        client.remove_liked_tracks(["spotify:track:1", "spotify:track:2"])


class _UnreadableSearchClient(SimulatedSpotifyClient):
    """Every search raises BudgetUnreadable. Counts the calls so a retry past the stop is visible."""

    def __init__(self):
        super().__init__(fixture_data={"initial_playlist": [], "search_responses": {}})
        self.search_calls = 0

    def search_track(self, track):
        self.search_calls += 1
        raise sb.BudgetUnreadable("ledger unreadable")


def test_search_stage_stops_on_budget_unreadable(tmp_path):
    lib = tmp_path / "lib"
    os.makedirs(lib, exist_ok=True)
    (lib / "a.xml").write_text(XML.format(title="360"), encoding="utf-8")
    (lib / "b.xml").write_text(XML.format(title="Apple"), encoding="utf-8")
    history_path = str(tmp_path / "history.json")
    config = {"spotify_client_id": "t", "spotify_client_secret": "t",
              "spotify_redirect_uri": "http://localhost:8888", "spotify_playlist_id": "pl",
              "library_path": str(lib)}
    client = _UnreadableSearchClient()
    result = run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                          history_path=history_path, report_dir=str(tmp_path / "reports"),
                          search_delay=0, interactive=False)
    assert client.search_calls == 1  # the stop, not a retry on the next track
    assert "ledger unreadable" in result["error"]

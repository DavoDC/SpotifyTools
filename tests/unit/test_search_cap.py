"""Search cap per run, and the cold-start 429 abort (no successful reply yet).

Pipeline cases run the golden library through SimulatedSpotifyClient with an
empty playlist, so every golden track needs a search. No network, no real auth.
"""
import json
import logging
import os

import pytest
import spotipy

from spotify_tools import spotify_client as sc
from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from spotify_tools.paths import REPO_ROOT
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.sync_status import read_status

FIXTURES_DIR = os.path.join(REPO_ROOT, "tests", "fixtures")
GOLDEN_LIBRARY = os.path.join(FIXTURES_DIR, "golden_library")
GOLDEN_RESPONSES = os.path.join(FIXTURES_DIR, "golden_spotify_responses.json")


class _AlwaysLimited:
    def __init__(self):
        self.calls = 0

    def search(self, *a, **k):
        self.calls += 1
        raise spotipy.exceptions.SpotifyException(
            429, -1, "limited", headers={"Retry-After": "2"})


@pytest.fixture(autouse=True)
def _fast_and_cold(monkeypatch):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    sc._consecutive_429 = 0
    sc._any_success = False  # cold run: no good reply seen yet in this process
    sc._search_success = False  # BL-36: no search has succeeded yet in this process
    monkeypatch.delenv("SPOTIFY_MAX_SEARCHES", raising=False)


def test_cold_start_aborts_after_two_429s():
    sp = _AlwaysLimited()
    with pytest.raises(sc.RateLimitAbort):
        sc._retry_call(sp, "search")
    assert sp.calls == sc.ABORT_CONSECUTIVE_429_COLD == 2


def _golden_config():
    return {
        "spotify_client_id": "test",
        "spotify_client_secret": "test",
        "spotify_redirect_uri": "http://localhost:8888",
        "spotify_playlist_id": "test_playlist",
        "audiomirror_path": GOLDEN_LIBRARY,
    }


def _empty_playlist_client():
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    fixture["initial_playlist"] = []  # every golden track needs a search
    return SimulatedSpotifyClient(fixture_data=fixture)


def test_search_cap_stops_at_three_saves_history_and_ends_done(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SPOTIFY_MAX_SEARCHES", "3")
    history_path = str(tmp_path / "history.json")
    status_path = str(tmp_path / "status.json")
    client = _empty_playlist_client()

    with caplog.at_level(logging.INFO):
        result = run_pipeline(
            client=client,
            config=_golden_config(),
            history_store=HistoryStore(history_path),
            history_path=history_path,
            report_dir=str(tmp_path / "reports"),
            search_delay=0,
            interactive=False,
            status_path=status_path,
        )

    assert result["queued"] == 10  # the plan had 10 to search; the cap cut it short
    assert result["searched"] == 3  # only the searches actually sent
    assert sum(1 for op in client.operations if op["type"] == "search") == 3
    assert "Search cap reached (3), resuming next run" in caplog.text

    with open(history_path, "r", encoding="utf-8") as fh:
        saved = json.load(fh)
    assert len(saved["tracks"]) == 3

    status = read_status(status_path)
    assert status["state"] == "done"
    assert status["error"] is None

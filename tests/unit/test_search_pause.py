"""Jitter on the pause between Spotify searches.

The pause only ever lengthens: never below the configured delay, at most
SEARCH_JITTER_MAX (about 30 percent) above it. The random source is injectable
so tests can pin it.
"""
import os
import random
import tempfile

import pytest

from spotify_tools import main
from spotify_tools.history_store import HistoryStore
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

FIXTURES_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")
GOLDEN_LIBRARY = os.path.join(FIXTURES_DIR, "golden_library")
GOLDEN_RESPONSES = os.path.join(FIXTURES_DIR, "golden_spotify_responses.json")


class _Fixed:
    """Stands in for the random source; uniform() returns a fixed fraction."""
    def __init__(self, value):
        self.value = value
        self.calls = []

    def uniform(self, a, b):
        self.calls.append((a, b))
        return self.value


def test_jitter_max_is_about_thirty_percent():
    assert 0.25 <= main.SEARCH_JITTER_MAX <= 0.30


def test_pause_never_shorter_than_configured_delay():
    rng = random.Random(1234)
    for _ in range(2000):
        assert main.search_pause(2.0, rng=rng) >= 2.0


def test_pause_at_most_thirty_percent_longer():
    rng = random.Random(99)
    for _ in range(2000):
        assert main.search_pause(2.0, rng=rng) <= 2.0 * (1 + main.SEARCH_JITTER_MAX) + 1e-9


def test_pause_uses_injected_random_source():
    rng = _Fixed(0.15)  # the draw itself: 15 percent of the 30 percent ceiling
    assert main.search_pause(2.0, rng=rng) == pytest.approx(2.0 * 1.15)
    assert rng.calls == [(0, main.SEARCH_JITTER_MAX)]


def test_pause_zero_stays_zero():
    # simulate mode and tests pass search_delay=0; jitter must not invent a pause
    assert main.search_pause(0, rng=_Fixed(1.0)) == 0


def test_pause_uses_module_random_source_when_none_given(monkeypatch):
    rng = _Fixed(0.0)
    monkeypatch.setattr(main, "_JITTER_RNG", rng)
    assert main.search_pause(2.0) == pytest.approx(2.0)
    assert rng.calls


def test_search_sleep_sites_use_the_helper(monkeypatch):
    """Every search sleep in run_pipeline goes through search_pause, so every one is lengthened."""
    import json
    with open(GOLDEN_RESPONSES, "r", encoding="utf-8") as f:
        fixture = json.load(f)
    slept = []
    monkeypatch.setattr(main.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr(main, "POST_BULK_DELAY_S", 0)
    monkeypatch.setattr(main, "_JITTER_RNG", _Fixed(main.SEARCH_JITTER_MAX))  # every pause = 2.0 * 1.3 = 2.6
    with tempfile.TemporaryDirectory() as d:
        store = HistoryStore(os.path.join(d, "history.json"))
        config = {
            "spotify_client_id": "test", "spotify_client_secret": "test",
            "spotify_redirect_uri": "http://localhost:8888",
            "spotify_playlist_id": "test_playlist", "audiomirror_path": GOLDEN_LIBRARY,
        }
        main.run_pipeline(client=SimulatedSpotifyClient(fixture_data=fixture), config=config,
                          history_store=store, history_path=os.path.join(d, "history.json"),
                          report_dir=os.path.join(d, "reports"), search_delay=2.0,
                          interactive=False)
    assert slept, "expected search pauses"
    assert all(s == pytest.approx(2.0 * (1 + main.SEARCH_JITTER_MAX)) for s in slept)

"""Golden Path Test (BL-54): a remix and its original, matched to one Spotify track by an older run, get their own tracks."""

import json
import os
import tempfile

from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

REMIX_KEY = "Charli XCX|360|Charli XCX; Robyn; Yung Lean"


def _xml(artists, album):
    return f"<Track><Title>360</Title><Artists>{artists}</Artists><Album>{album}</Album><Year>2024</Year></Track>"


def _hit(uri):
    return [{"spotify_id": uri.rsplit(":", 1)[-1], "name": "360", "artist": "Charli XCX", "album": "x",
             "confidence": "exact", "uri": uri}]


def _run(d, client):
    library = os.path.join(d, "lib")
    os.makedirs(library, exist_ok=True)
    for name, artists, album in (("o.xml", "Charli XCX", "BRAT"), ("r.xml", "Charli XCX; Robyn; Yung Lean", "Remix")):
        with open(os.path.join(library, name), "w", encoding="utf-8") as f:
            f.write(_xml(artists, album))
    history_path = os.path.join(d, "history.json")
    config = {"spotify_client_id": "t", "spotify_client_secret": "t", "spotify_redirect_uri": "http://localhost:8888",
              "spotify_playlist_id": "pl", "audiomirror_path": library}
    return run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                        history_path=history_path, report_dir=os.path.join(d, "reports"),
                        search_delay=0, interactive=False)


def _seed_shared(d):
    entry = {"state": "added", "display": "Charli XCX - 360", "spotify_uri": "spotify:track:one",
             "spotify_id": "one", "match_confidence": "high", "search_attempts": 1,
             "first_seen": "2026-01-01T00:00:00", "last_updated": "2026-01-01T00:00:00", "source_file": "o.xml"}
    with open(os.path.join(d, "history.json"), "w", encoding="utf-8") as f:
        json.dump({"version": 2, "tracks": {"Charli XCX|360": dict(entry), REMIX_KEY: dict(entry)}}, f)


def test_versions_that_shared_a_track_each_get_their_own():
    fixture = {"initial_playlist": ["spotify:track:one"],
               "search_responses": {"Charli XCX|360": _hit("spotify:track:orig"), REMIX_KEY: _hit("spotify:track:remix")}}
    with tempfile.TemporaryDirectory() as d:
        _seed_shared(d)
        client = SimulatedSpotifyClient(fixture_data=fixture)
        _run(d, client)
        assert set(client.playlist_contents) == {"spotify:track:orig", "spotify:track:remix"}
        tracks = json.load(open(os.path.join(d, "history.json"), encoding="utf-8"))["tracks"]
        assert tracks["Charli XCX|360"]["spotify_uri"] == "spotify:track:orig"
        assert tracks[REMIX_KEY]["spotify_uri"] == "spotify:track:remix"


def test_when_spotify_has_one_track_the_search_is_not_repeated_every_run():
    only = _hit("spotify:track:one")
    fixture = {"initial_playlist": ["spotify:track:one"],
               "search_responses": {"Charli XCX|360": only, REMIX_KEY: only}}
    with tempfile.TemporaryDirectory() as d:
        _seed_shared(d)
        client = SimulatedSpotifyClient(fixture_data=fixture)
        _run(d, client)  # both search again, share the one track as the fallback
        assert client.playlist_contents.count("spotify:track:one") == 1  # shared, never added twice
        client.operations.clear()
        _run(d, client)
        assert [op for op in client.operations if op["type"] == "search"] == []

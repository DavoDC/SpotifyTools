"""Removing duplicates must keep one copy; an empty history object is damage; a dry run clears nothing."""
import json

from spotify_tools.history_store import HistoryStore
from spotify_tools.main import assign_keys, run_pipeline, track_key
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.track_list import load_tracks

XML = ("<Track><Title>360</Title><Artists>Charli XCX</Artists>"
       "<Album>BRAT</Album><Year>2024</Year></Track>")
DUP = "spotify:track:AAAAAAAAAAAAAAAAAAAAAA"


def _run(tmp_path, client, **kwargs):
    history_path = str(tmp_path / "history.json")
    config = {"spotify_client_id": "t", "spotify_client_secret": "t",
              "spotify_redirect_uri": "http://localhost:8888", "spotify_playlist_id": "pl",
              "library_path": str(tmp_path / "lib")}
    return run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                        history_path=history_path, report_dir=str(tmp_path / "reports"),
                        search_delay=0, interactive=False, **kwargs)


def _library(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir(exist_ok=True)
    (lib / "a.xml").write_text(XML, encoding="utf-8")
    return lib


def test_dedupe_keeps_one_copy_when_library_is_partial(tmp_path):
    lib = _library(tmp_path)
    (lib / "broken.xml").write_text("<Track><Title>", encoding="utf-8")
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": [DUP, DUP], "search_responses": {}})
    _run(tmp_path, client)
    assert client._playlist.count(DUP) == 1


def test_empty_history_object_is_damage_not_a_fresh_history(tmp_path):
    good = {"version": 2, "tracks": {"a|b": {"state": "unmatched"}}}
    for empty in ({}, {"version": 2}):
        path = tmp_path / "history.json"
        path.write_text(json.dumps(empty), encoding="utf-8")
        (tmp_path / "history.json.bak").write_text(json.dumps(good), encoding="utf-8")
        problems = []
        store = HistoryStore(str(path))
        assert "a|b" in store.load(problems)["tracks"]
        assert problems
        store.create_backup()
        assert json.loads((tmp_path / "history.json.bak").read_text(encoding="utf-8")) == good


def test_dry_run_does_not_clear_the_rebuilding_hold(tmp_path):
    lib = _library(tmp_path)
    tracks = load_tracks(str(lib), [])
    assign_keys(tracks)
    history = {"version": 2, "rebuilding": True, "tracks": {
        track_key(tracks[0]): {"state": "added", "spotify_uri": DUP, "display": "x"}}}
    (tmp_path / "history.json").write_text(json.dumps(history), encoding="utf-8")
    client = SimulatedSpotifyClient(fixture_data={"initial_playlist": [DUP], "search_responses": {}})
    _run(tmp_path, client, dry_run=True)
    assert json.loads((tmp_path / "history.json").read_text(encoding="utf-8")).get("rebuilding") is True

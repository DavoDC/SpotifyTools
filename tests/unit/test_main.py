"""
Tests for src/main.py - entry point wiring and helpers.
Tests for extracted modules (config, report_generator) are in their own files.
"""
import importlib
import os
from spotify_tools.main import track_key, assign_keys, ADDED, UNMATCHED, SAVE_INTERVAL, FLUSH_INTERVAL


# ── module sanity ─────────────────────────────────────────────────────────────

def test_main_module_imports():
    importlib.import_module("spotify_tools.main")

def test_main_has_main_function():
    mod = importlib.import_module("spotify_tools.main")
    assert callable(getattr(mod, "main", None)), "main() function missing"

def test_main_has_run_pipeline():
    mod = importlib.import_module("spotify_tools.main")
    assert callable(getattr(mod, "run_pipeline", None)), "run_pipeline() function missing"

def test_main_constants_defined():
    assert ADDED == "added"
    assert UNMATCHED == "unmatched"
    assert SAVE_INTERVAL > 0
    assert FLUSH_INTERVAL > 0


# ── track_key ─────────────────────────────────────────────────────────────────

def test_track_key_format():
    track = {"primary_artist": "Eminem", "title": "Lose Yourself"}
    assert track_key(track) == "Eminem|Lose Yourself"

def _t(artists, title, album="Album", src="a.xml"):
    return {"primary_artist": artists[0], "all_artists": artists, "title": title, "album": album, "source_file": src}


def test_assign_keys_leaves_unique_tracks_alone():
    tracks = [_t(["A"], "One"), _t(["B"], "Two")]
    assign_keys(tracks)
    assert [track_key(t) for t in tracks] == ["A|One", "B|Two"]


def test_assign_keys_separates_versions_with_different_artists():
    """BL-50: 'Charli XCX - 360' and the Robyn / Yung Lean remix are two songs, so two keys; the plainer one keeps the old key."""
    remix = _t(["Charli XCX", "Robyn", "Yung Lean"], "360", "Brat remix", "remix.xml")
    original = _t(["Charli XCX"], "360", "BRAT", "orig.xml")
    assign_keys([remix, original])
    assert track_key(original) == "Charli XCX|360"
    assert track_key(remix) == "Charli XCX|360|Charli XCX; Robyn; Yung Lean"


def test_assign_keys_is_independent_of_library_order():
    a = _t(["Twista", "CeeLo"], "Hope", "Kamikaze", "a.xml")
    b = _t(["Twista", "Faith Evans"], "Hope", "OST", "b.xml")
    one, two = [dict(a), dict(b)], [dict(b), dict(a)]
    assign_keys(one)
    assign_keys(two)
    assert {t["source_file"]: track_key(t) for t in one} == {t["source_file"]: track_key(t) for t in two}
    assert len({track_key(t) for t in one}) == 2


def test_assign_keys_uses_the_album_when_the_artists_match():
    x = _t(["A"], "Song", "Album 1", "1.xml")
    y = _t(["A"], "Song", "Album 2", "2.xml")
    assign_keys([x, y])
    assert track_key(x) != track_key(y)


def test_assign_keys_keeps_true_duplicates_on_one_key():
    x, y = _t(["A"], "Song", "Same", "1.xml"), _t(["A"], "Song", "Same", "2.xml")
    assign_keys([x, y])
    assert track_key(x) == track_key(y) == "A|Song"


def test_track_key_special_chars():
    track = {"primary_artist": "Beyoncé", "title": "Love On Top"}
    assert track_key(track) == "Beyoncé|Love On Top"


# ── reset_exhausted_tracks ────────────────────────────────────────────────────

def test_reset_exhausted_resets_state_and_attempts():
    from spotify_tools.main import reset_exhausted_tracks
    history = {"version": 2, "tracks": {
        "Artist|Song": {"state": "exhausted", "search_attempts": 5, "display": "Artist - Song"},
    }}
    count = reset_exhausted_tracks(history)
    assert count == 1
    assert history["tracks"]["Artist|Song"]["state"] == "unmatched"
    assert history["tracks"]["Artist|Song"]["search_attempts"] == 0

def test_reset_exhausted_leaves_other_states_unchanged():
    from spotify_tools.main import reset_exhausted_tracks
    history = {"version": 2, "tracks": {
        "A|Song1": {"state": "added", "search_attempts": 1, "display": "..."},
        "A|Song2": {"state": "unmatched", "search_attempts": 2, "display": "..."},
        "A|Song3": {"state": "custom", "search_attempts": 0, "display": "..."},
    }}
    count = reset_exhausted_tracks(history)
    assert count == 0
    assert history["tracks"]["A|Song1"]["state"] == "added"
    assert history["tracks"]["A|Song2"]["state"] == "unmatched"
    assert history["tracks"]["A|Song3"]["state"] == "custom"

def test_reset_exhausted_returns_correct_count():
    from spotify_tools.main import reset_exhausted_tracks
    history = {"version": 2, "tracks": {
        "A|1": {"state": "exhausted", "search_attempts": 5, "display": "..."},
        "A|2": {"state": "exhausted", "search_attempts": 6, "display": "..."},
        "A|3": {"state": "added", "search_attempts": 1, "display": "..."},
    }}
    count = reset_exhausted_tracks(history)
    assert count == 2

def test_reset_exhausted_empty_history():
    from spotify_tools.main import reset_exhausted_tracks
    history = {"version": 2, "tracks": {}}
    assert reset_exhausted_tracks(history) == 0


# ── partial remove: count only what Spotify really removed ───────────────────

def test_partial_remove_counts_only_tracks_actually_removed():
    import json
    import tempfile
    from spotify_tools.spotify_interface import RemoveResult
    from spotify_tools.main import run_pipeline
    from spotify_tools.history_store import HistoryStore
    from spotify_tools.spotify_simulator import SimulatedSpotifyClient

    fixtures = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")
    with open(os.path.join(fixtures, "golden_spotify_responses.json"), encoding="utf-8") as f:
        fixture = json.load(f)
    stale = [f"spotify:track:stale{i}" for i in range(150)]
    fixture["initial_playlist"] = stale

    class PartialRemoveClient(SimulatedSpotifyClient):
        def remove_tracks(self, playlist_id, uris):
            # Spotify removed the first batch of 100, then failed on the second batch of 50.
            return RemoveResult(removed_count=100, failed=True)

    with tempfile.TemporaryDirectory() as d:
        history_path = os.path.join(d, "history.json")
        config = {
            "spotify_client_id": "test", "spotify_client_secret": "test",
            "spotify_redirect_uri": "http://localhost:8888", "spotify_playlist_id": "test_playlist",
            "audiomirror_path": os.path.join(fixtures, "golden_library"),
        }
        summary = run_pipeline(
            client=PartialRemoveClient(fixture_data=fixture), config=config,
            history_store=HistoryStore(history_path), history_path=history_path,
            report_dir=os.path.join(d, "reports"), search_delay=0, interactive=False,
        )

    assert summary["removed"] == 100
    # The 50 tracks Spotify kept stay in the playlist set; the 100 it removed are gone from it.
    assert len(set(stale) & summary["playlist_uris"]) == 50


# ── uri owner map: a URI recorded earlier in the same run counts as owned ────

def test_versions_added_earlier_in_the_run_are_seen_as_owned():
    import json
    import tempfile
    from spotify_tools.history_store import HistoryStore
    from spotify_tools.main import run_pipeline
    from spotify_tools.spotify_simulator import SimulatedSpotifyClient

    remix_key = "Charli XCX|360|Charli XCX; Robyn; Yung Lean"

    def hit(uri):
        return {"spotify_id": uri.rsplit(":", 1)[-1], "name": "360", "artist": "Charli XCX",
                "album": "x", "confidence": "exact", "uri": uri}

    # Both versions get the same two candidates; whichever is searched second must skip the first's URI.
    both = [hit("spotify:track:orig"), hit("spotify:track:other")]
    fixture = {"initial_playlist": [], "search_responses": {"Charli XCX|360": both, remix_key: both}}
    with tempfile.TemporaryDirectory() as d:
        library = os.path.join(d, "lib")
        os.makedirs(library)
        for name, artists, album in (("o.xml", "Charli XCX", "BRAT"),
                                     ("r.xml", "Charli XCX; Robyn; Yung Lean", "Remix")):
            with open(os.path.join(library, name), "w", encoding="utf-8") as f:
                f.write(f"<Track><Title>360</Title><Artists>{artists}</Artists>"
                        f"<Album>{album}</Album><Year>2024</Year></Track>")
        history_path = os.path.join(d, "history.json")
        config = {"spotify_client_id": "t", "spotify_client_secret": "t",
                  "spotify_redirect_uri": "http://localhost:8888",
                  "spotify_playlist_id": "pl", "audiomirror_path": library}
        client = SimulatedSpotifyClient(fixture_data=fixture)
        run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                     history_path=history_path, report_dir=os.path.join(d, "reports"),
                     search_delay=0, interactive=False)
        with open(history_path, encoding="utf-8") as f:
            tracks = json.load(f)["tracks"]

    uris = {tracks["Charli XCX|360"]["spotify_uri"], tracks[remix_key]["spotify_uri"]}
    assert uris == {"spotify:track:orig", "spotify:track:other"}
    assert set(client.playlist_contents) == uris


# ── library location: a config with only library_path is enough ──────────────

def test_pipeline_reads_library_from_library_path_alone():
    import json
    import tempfile
    from spotify_tools.history_store import HistoryStore
    from spotify_tools.main import run_pipeline
    from spotify_tools.spotify_simulator import SimulatedSpotifyClient

    fixtures = os.path.join(os.path.dirname(os.path.dirname(__file__)), "fixtures")
    with open(os.path.join(fixtures, "golden_spotify_responses.json"), encoding="utf-8") as f:
        fixture = json.load(f)
    with tempfile.TemporaryDirectory() as d:
        history_path = os.path.join(d, "history.json")
        config = {"spotify_client_id": "t", "spotify_client_secret": "t",
                  "spotify_redirect_uri": "http://localhost:8888",
                  "spotify_playlist_id": "pl",
                  "library_path": os.path.join(fixtures, "golden_library")}
        run_pipeline(client=SimulatedSpotifyClient(fixture_data=fixture), config=config,
                     history_store=HistoryStore(history_path), history_path=history_path,
                     report_dir=os.path.join(d, "reports"), search_delay=0, interactive=False)
        with open(history_path, encoding="utf-8") as f:
            tracks = json.load(f)["tracks"]

    assert "Led Zeppelin|Stairway to Heaven" in tracks

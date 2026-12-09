"""A track whose search query the word-boundary cleaning fix changed is searched again once.

Before that fix an in-word "ft" cut real titles ("Thrift Shop" searched as "Thri"), so those keys ran out of
attempts on a wrong query. Only exhausted or unmatched keys whose old and new cleaning differ are requeued,
once per key (history "query_checked"), never every other exhausted key.
"""
import json
import os
import tempfile

from spotify_tools import main
from spotify_tools.history_store import HistoryStore
from spotify_tools.reconciler import reconcile
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

THRIFT = "Macklemore|Thrift Shop"
LIFT = "Eric Thomas|Lift Off"
OTHER = "Nobody|Plain Song"
LEFT = "The Avalanches|Since I Left You"


def _t(artist, title):
    return {"primary_artist": artist, "all_artists": [artist], "title": title, "album": "Album", "source_file": "x.xml"}


def _entry(state, attempts, uri=None):
    return {"state": state, "display": "d", "spotify_uri": uri, "spotify_id": uri and uri.rsplit(":", 1)[-1],
            "match_confidence": None, "search_attempts": attempts, "first_seen": "2026-01-01T00:00:00",
            "last_updated": "2026-01-01T00:00:00", "source_file": "x.xml"}


def _library():
    return [_t("Macklemore", "Thrift Shop"), _t("Eric Thomas", "Lift Off"), _t("Nobody", "Plain Song"),
            _t("The Avalanches", "Since I Left You")]


def _history():
    return {"version": 2, "tracks": {THRIFT: _entry("exhausted", 5), LIFT: _entry("unmatched", 3),
                                     OTHER: _entry("exhausted", 5),
                                     LEFT: _entry("added", 1, "spotify:track:left")}}


def _requeue(tracks, history):
    fn = getattr(main, "requeue_changed_queries", None)
    assert fn is not None, "main.requeue_changed_queries is missing"
    return fn(tracks, history)


def test_requeue_changed_query_resets_exhausted_and_unmatched_keys():
    history = _history()
    assert _requeue(_library(), history) == 2
    for key in (THRIFT, LIFT):
        assert history["tracks"][key]["state"] == main.UNMATCHED
        assert history["tracks"][key]["search_attempts"] == 0


def test_requeue_changed_query_leaves_other_keys_alone():
    history = _history()
    _requeue(_library(), history)
    assert history["tracks"][OTHER]["state"] == "exhausted"  # its query never changed
    assert history["tracks"][OTHER]["search_attempts"] == 5
    assert history["tracks"][LEFT]["state"] == "added"  # matched already: nothing to redo
    assert history["tracks"][LEFT]["spotify_uri"] == "spotify:track:left"


def test_requeue_changed_query_runs_once_per_key():
    history = _history()
    _requeue(_library(), history)
    assert sorted(history["query_checked"]) == [LIFT, THRIFT]
    history["tracks"][THRIFT].update(state="exhausted", search_attempts=5)  # Spotify still had nothing
    assert _requeue(_library(), history) == 0
    assert history["tracks"][THRIFT]["state"] == "exhausted"


def test_requeue_changed_query_puts_the_key_back_in_the_search_plan():
    history = _history()
    _requeue(_library(), history)
    plan = reconcile(_library(), history, {"spotify:track:left"}, main.track_key)
    assert {main.track_key(t) for t in plan.to_search} == {THRIFT, LIFT}


def test_requeue_changed_query_sync_matches_the_exhausted_track():
    with tempfile.TemporaryDirectory() as d:
        library = os.path.join(d, "lib")
        os.makedirs(library)
        with open(os.path.join(library, "t.xml"), "w", encoding="utf-8") as f:
            f.write("<Track><Title>Thrift Shop</Title><Artists>Macklemore</Artists><Album>Album</Album>"
                    "<Year>2012</Year></Track>")
        history_path = os.path.join(d, "history.json")
        with open(history_path, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "tracks": {THRIFT: _entry("exhausted", 5)}}, f)
        hit = [{"spotify_id": "thrift", "name": "Thrift Shop", "artist": "Macklemore", "album": "Album",
                "confidence": "exact", "uri": "spotify:track:thrift"}]
        client = SimulatedSpotifyClient(fixture_data={"initial_playlist": [], "search_responses": {THRIFT: hit}})
        config = {"spotify_client_id": "t", "spotify_client_secret": "t", "spotify_redirect_uri": "http://localhost:8888",
                  "spotify_playlist_id": "pl", "audiomirror_path": library}
        main.run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                          history_path=history_path, report_dir=os.path.join(d, "reports"),
                          search_delay=0, interactive=False)
        assert client.playlist_contents == ["spotify:track:thrift"]
        tracks = json.load(open(history_path, encoding="utf-8"))["tracks"]
        assert tracks[THRIFT]["state"] == "added"

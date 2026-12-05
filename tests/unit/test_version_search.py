"""BL-54: two library versions of one song (a remix and the original) must not end up on one Spotify track."""
from spotify_tools import spotify_client as sc
from spotify_tools.main import (ADDED, UNMATCHED, assign_keys, pick_match, requeue_shared_versions,
                                shared_uri_groups, track_key)
from spotify_tools.matcher import order_candidates


def _t(artists, title="360", album="Album", src="a.xml"):
    return {"primary_artist": artists[0], "all_artists": artists, "title": title, "album": album, "source_file": src}


def _m(uri, artists, confidence="high"):
    return {"uri": uri, "artists": artists, "confidence": confidence, "name": "360", "artist": artists[0], "album": "x"}


ORIGINAL = _m("spotify:track:orig", ["Charli XCX"])
REMIX = _m("spotify:track:remix", ["Charli XCX", "Robyn", "Yung Lean"])


# ── assign_keys marks every version ──────────────────────────────────────────

def test_assign_keys_marks_every_version_of_a_colliding_song():
    remix, original = _t(["Charli XCX", "Robyn", "Yung Lean"], src="r.xml"), _t(["Charli XCX"], src="o.xml")
    assign_keys([remix, original])
    assert remix["versioned"] and original["versioned"]  # the plain-key original too: it must not take the remix


def test_assign_keys_leaves_a_unique_song_unmarked():
    solo = _t(["A"], "One")
    assign_keys([solo])
    assert not solo.get("versioned")


# ── order_candidates ─────────────────────────────────────────────────────────

def test_a_versioned_track_prefers_the_result_with_its_own_artists():
    remix = dict(_t(["Charli XCX", "Robyn", "Yung Lean"]), versioned=True)
    assert order_candidates(remix, [ORIGINAL, REMIX])[0]["uri"] == "spotify:track:remix"
    original = dict(_t(["Charli XCX"]), versioned=True)
    assert order_candidates(original, [REMIX, ORIGINAL])[0]["uri"] == "spotify:track:orig"


def test_a_plain_track_keeps_the_confidence_order():
    plain = _t(["Charli XCX", "Robyn", "Yung Lean"])
    exact = dict(ORIGINAL, confidence="exact")
    assert order_candidates(plain, [REMIX, exact])[0]["uri"] == "spotify:track:orig"


def test_an_artist_match_never_outranks_a_usable_confidence():
    remix = dict(_t(["Charli XCX", "Robyn", "Yung Lean"]), versioned=True)
    weak = dict(REMIX, confidence="low")
    assert order_candidates(remix, [weak, ORIGINAL])[0]["uri"] == "spotify:track:orig"


# ── pick_match ───────────────────────────────────────────────────────────────

def test_pick_match_skips_a_track_another_key_owns():
    assert pick_match([ORIGINAL, REMIX], {"spotify:track:orig"}, True)["uri"] == "spotify:track:remix"


def test_pick_match_shares_only_as_the_fallback():
    assert pick_match([ORIGINAL], {"spotify:track:orig"}, True)["uri"] == "spotify:track:orig"


def test_pick_match_leaves_a_plain_track_alone():
    assert pick_match([ORIGINAL, REMIX], {"spotify:track:orig"}, False)["uri"] == "spotify:track:orig"
    assert pick_match([], set(), True) is None


# ── requeue_shared_versions ──────────────────────────────────────────────────

def _history(**entries):
    return {"version": 2, "tracks": {k: {"state": ADDED, "display": k, "spotify_uri": u, "search_attempts": 1}
                                     for k, u in entries.items()}}


def _library():
    tracks = [_t(["Charli XCX", "Robyn", "Yung Lean"], src="r.xml"), _t(["Charli XCX"], src="o.xml")]
    assign_keys(tracks)
    return tracks


def test_requeue_resets_versions_that_share_one_track():
    history = _history(**{"Charli XCX|360": "spotify:track:one",
                          "Charli XCX|360|Charli XCX; Robyn; Yung Lean": "spotify:track:one"})
    assert requeue_shared_versions(_library(), history) == 2
    for entry in history["tracks"].values():
        assert entry["state"] == UNMATCHED and entry["spotify_uri"] is None


def test_requeue_runs_once_per_key():
    history = _history(**{"Charli XCX|360": "spotify:track:one",
                          "Charli XCX|360|Charli XCX; Robyn; Yung Lean": "spotify:track:one"})
    history["version_checked"] = ["Charli XCX|360", "Charli XCX|360|Charli XCX; Robyn; Yung Lean"]
    assert requeue_shared_versions(_library(), history) == 0
    assert all(e["state"] == ADDED for e in history["tracks"].values())


def test_requeue_leaves_distinct_tracks_and_title_variants_alone():
    distinct = _history(**{"Charli XCX|360": "spotify:track:a", "Charli XCX|360|Charli XCX; Robyn; Yung Lean": "spotify:track:b"})
    assert requeue_shared_versions(_library(), distinct) == 0
    variants = _history(**{"Twista|Hope": "spotify:track:h", "Twista|Hope (Album Version)": "spotify:track:h"})
    assert requeue_shared_versions([_t(["Twista"], "Hope"), _t(["Twista"], "Hope (Album Version)")], variants) == 0


# ── shared_uri_groups ────────────────────────────────────────────────────────

def test_shared_uri_groups_lists_each_group_once():
    history = _history(A="spotify:track:1", B="spotify:track:1", C="spotify:track:2")
    assert shared_uri_groups(history) == [["A", "B"]]


# ── the real client searches once more for a versioned track ─────────────────

def _item(uri, artists, name="360"):
    return {"id": uri.rsplit(":", 1)[-1], "uri": uri, "name": name, "artists": [{"name": a} for a in artists],
            "album": {"name": "Album"}}


def _client(monkeypatch, per_query):
    queries = []

    def fake_retry(sp, method, **kwargs):
        queries.append(kwargs["q"])
        return {"tracks": {"items": per_query(len(queries))}}

    monkeypatch.setattr(sc, "_retry_call", fake_retry)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = object()
    return client, queries


def test_a_versioned_track_also_searches_with_all_its_artists(monkeypatch):
    orig = _item("spotify:track:orig", ["Charli XCX"])
    remix = _item("spotify:track:remix", ["Charli XCX", "Robyn", "Yung Lean"])
    client, queries = _client(monkeypatch, lambda n: [orig] if n == 1 else [remix, orig])
    track = dict(_t(["Charli XCX", "Robyn", "Yung Lean"]), versioned=True)
    results = client.search_track(track)
    assert len(queries) == 2 and "Robyn" in queries[1] and "Yung Lean" in queries[1]
    assert results[0]["uri"] == "spotify:track:remix"
    assert len({r["uri"] for r in results}) == len(results)  # merged without repeats


def test_a_plain_track_still_makes_one_query(monkeypatch):
    client, queries = _client(monkeypatch, lambda n: [_item("spotify:track:orig", ["Charli XCX"])])
    client.search_track(_t(["Charli XCX"]))
    assert len(queries) == 1

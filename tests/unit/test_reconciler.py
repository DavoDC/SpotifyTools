"""Tests for src/reconciler.py - deterministic playlist reconciliation."""

from datetime import datetime, timedelta

from spotify_tools.reconciler import reconcile, ReconciliationPlan, MAX_SEARCH_ATTEMPTS


def _key(track):
    """Simple track_key function for tests."""
    return f"{track['primary_artist']}|{track['title']}"


def _track(artist="Artist", title="Song", album="Album"):
    return {"primary_artist": artist, "title": title, "album": album}


def _history_entry(state="added", uri="spotify:track:abc", attempts=1, confidence="exact",
                   last_updated="2026-01-01T00:00:00"):
    return {
        "state": state,
        "display": "Artist - Song",
        "spotify_uri": uri,
        "spotify_id": uri.split(":")[-1] if uri else None,
        "match_confidence": confidence,
        "search_attempts": attempts,
        "first_seen": "2026-01-01T00:00:00",
        "last_updated": last_updated,
        "source_file": None,
    }


def _history(entries: dict):
    return {"version": 2, "tracks": entries}


# ── Basic scenarios ──────────────────────────────────────────────────────────

def test_two_library_files_sharing_a_key_recover_the_uri_once():
    """Two library versions with one key (a remix with the same primary artist and title) must not queue
    the same URI twice: adding it twice made a playlist duplicate that the next run's dedup deleted, forever."""
    tracks = [_track("Charli XCX", "360"), _track("Charli XCX", "360")]
    hist = _history({"Charli XCX|360": _history_entry(uri="spotify:track:four")})
    plan = reconcile(tracks, hist, set(), _key)
    assert [r["uri"] for r in plan.to_recover] == ["spotify:track:four"]


def test_two_library_files_sharing_a_key_both_count_as_synced():
    tracks = [_track("Charli XCX", "360"), _track("Charli XCX", "360")]
    hist = _history({"Charli XCX|360": _history_entry(uri="spotify:track:four")})
    plan = reconcile(tracks, hist, {"spotify:track:four"}, _key)
    assert plan.skipped_synced == 2 and not plan.to_recover

def test_empty_library_empty_playlist():
    plan = reconcile([], _history({}), set(), _key)
    assert not plan.has_work


def test_new_track_needs_search():
    tracks = [_track("Eminem", "Lose Yourself")]
    plan = reconcile(tracks, _history({}), set(), _key)

    assert len(plan.to_search) == 1
    assert plan.to_search[0]["title"] == "Lose Yourself"


def test_already_synced_track_is_skipped():
    tracks = [_track("Eminem", "Lose Yourself")]
    history = _history({
        "Eminem|Lose Yourself": _history_entry(state="added", uri="spotify:track:abc")
    })
    playlist = {"spotify:track:abc"}

    plan = reconcile(tracks, history, playlist, _key)

    assert plan.skipped_synced == 1
    assert not plan.has_work


def test_custom_track_is_skipped():
    tracks = [_track("Rare", "NotOnSpotify")]
    history = _history({
        "Rare|NotOnSpotify": _history_entry(state="custom", uri=None)
    })

    plan = reconcile(tracks, history, set(), _key)

    assert plan.skipped_custom == 1
    assert not plan.has_work


# ── Recovery ─────────────────────────────────────────────────────────────────

def test_history_added_but_missing_from_playlist_triggers_recovery():
    tracks = [_track("Eminem", "Lose Yourself")]
    history = _history({
        "Eminem|Lose Yourself": _history_entry(state="added", uri="spotify:track:abc")
    })
    playlist = set()  # empty - track missing

    plan = reconcile(tracks, history, playlist, _key)

    assert len(plan.to_recover) == 1
    assert plan.to_recover[0]["uri"] == "spotify:track:abc"


# ── Unmatched retry ──────────────────────────────────────────────────────────

def test_unmatched_track_retried():
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=2)
    })

    plan = reconcile(tracks, history, set(), _key)

    assert len(plan.to_search) == 1


def test_unmatched_track_exhausted_after_max_attempts():
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=MAX_SEARCH_ATTEMPTS)
    })

    plan = reconcile(tracks, history, set(), _key)

    assert plan.skipped_exhausted == 1
    assert len(plan.to_search) == 0


def _ago(days: float) -> str:
    """Naive local ISO timestamp, the format history_store writes."""
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def test_unmatched_retry_backs_off_until_attempts_days_have_passed():
    """attempts=2 means wait 2 days: a miss updated 1 day ago is not searched again yet."""
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=2, last_updated=_ago(1))
    })

    plan = reconcile(tracks, history, set(), _key)

    assert len(plan.to_search) == 0
    assert plan.skipped_backoff == 1
    assert plan.skipped_exhausted == 0


def test_unmatched_retry_searched_once_backoff_has_elapsed():
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=2, last_updated=_ago(3))
    })

    plan = reconcile(tracks, history, set(), _key)

    assert len(plan.to_search) == 1
    assert plan.skipped_backoff == 0


def test_unmatched_zero_attempts_retried_now_even_if_just_updated():
    """attempts=0 is the history reset path: retry immediately, no backoff."""
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=0, last_updated=_ago(0))
    })

    plan = reconcile(tracks, history, set(), _key)

    assert len(plan.to_search) == 1
    assert plan.skipped_backoff == 0


def test_unmatched_garbage_timestamp_retried_now():
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="unmatched", uri=None, attempts=3, last_updated="not-a-date")
    })

    plan = reconcile(tracks, history, set(), _key)

    assert len(plan.to_search) == 1
    assert plan.skipped_backoff == 0


def test_unmatched_missing_timestamp_retried_now():
    tracks = [_track("Unknown", "Ghost")]
    entry = _history_entry(state="unmatched", uri=None, attempts=3)
    del entry["last_updated"]
    plan = reconcile(tracks, _history({"Unknown|Ghost": entry}), set(), _key)

    assert len(plan.to_search) == 1
    assert plan.skipped_backoff == 0


def test_exhausted_state_is_skipped():
    tracks = [_track("Unknown", "Ghost")]
    history = _history({
        "Unknown|Ghost": _history_entry(state="exhausted", uri=None, attempts=5)
    })

    plan = reconcile(tracks, history, set(), _key)

    assert plan.skipped_exhausted == 1
    assert len(plan.to_search) == 0


# ── Removal ──────────────────────────────────────────────────────────────────

def test_playlist_track_not_in_library_marked_for_removal():
    """Track in playlist but not in XML library → should be removed."""
    tracks = []  # empty library
    history = _history({})
    playlist = {"spotify:track:orphan"}

    plan = reconcile(tracks, history, playlist, _key)

    assert "spotify:track:orphan" in plan.to_remove


def test_track_in_library_and_playlist_not_removed():
    tracks = [_track("Eminem", "Lose Yourself")]
    history = _history({
        "Eminem|Lose Yourself": _history_entry(state="added", uri="spotify:track:abc")
    })
    playlist = {"spotify:track:abc"}

    plan = reconcile(tracks, history, playlist, _key)

    assert len(plan.to_remove) == 0


def test_track_removed_from_xml_gets_removed_from_playlist():
    """If a track was in library+playlist but user deletes XML, it should be removed."""
    # Library no longer has the track
    tracks = [_track("Other", "Song")]
    history = _history({
        "Other|Song": _history_entry(state="added", uri="spotify:track:keep"),
        "Deleted|Track": _history_entry(state="added", uri="spotify:track:remove_me"),
    })
    playlist = {"spotify:track:keep", "spotify:track:remove_me"}

    plan = reconcile(tracks, history, playlist, _key)

    assert "spotify:track:remove_me" in plan.to_remove
    assert "spotify:track:keep" not in plan.to_remove


# ── Mixed scenarios ──────────────────────────────────────────────────────────

def test_mixed_scenario():
    """Multiple tracks in different states."""
    tracks = [
        _track("Synced", "Already"),
        _track("New", "Track"),
        _track("Retry", "Unmatched"),
        _track("Custom", "Skipped"),
    ]
    history = _history({
        "Synced|Already": _history_entry(state="added", uri="spotify:track:synced"),
        "Retry|Unmatched": _history_entry(state="unmatched", uri=None, attempts=2),
        "Custom|Skipped": _history_entry(state="custom", uri=None),
    })
    playlist = {"spotify:track:synced", "spotify:track:orphan"}

    plan = reconcile(tracks, history, playlist, _key)

    assert plan.skipped_synced == 1
    assert plan.skipped_custom == 1
    assert len(plan.to_search) == 2  # New + Retry
    assert "spotify:track:orphan" in plan.to_remove


def test_has_work_true_when_searches_needed():
    plan = ReconciliationPlan()
    plan.to_search = [_track()]
    assert plan.has_work


def test_has_work_true_when_removals_needed():
    plan = ReconciliationPlan()
    plan.to_remove = ["spotify:track:x"]
    assert plan.has_work


def test_has_work_false_when_only_skips():
    plan = ReconciliationPlan()
    plan.skipped_synced = 100
    assert not plan.has_work


# ── Idempotency ──────────────────────────────────────────────────────────────

def test_reconcile_is_deterministic():
    """Running reconcile twice with same inputs produces same plan."""
    tracks = [_track("A", "B"), _track("C", "D")]
    history = _history({
        "A|B": _history_entry(state="added", uri="spotify:track:ab"),
    })
    playlist = {"spotify:track:ab"}

    plan1 = reconcile(tracks, history, playlist, _key)
    plan2 = reconcile(tracks, history, playlist, _key)

    assert len(plan1.to_search) == len(plan2.to_search)
    assert len(plan1.to_remove) == len(plan2.to_remove)
    assert plan1.skipped_synced == plan2.skipped_synced


def test_synced_playlist_produces_no_work():
    """Perfectly synced state → zero operations."""
    tracks = [_track("A", "B"), _track("C", "D")]
    history = _history({
        "A|B": _history_entry(state="added", uri="spotify:track:ab"),
        "C|D": _history_entry(state="added", uri="spotify:track:cd"),
    })
    playlist = {"spotify:track:ab", "spotify:track:cd"}

    plan = reconcile(tracks, history, playlist, _key)

    assert not plan.has_work
    assert plan.skipped_synced == 2


def test_never_searched_tracks_come_before_retries():
    """A capped run must spend its searches on new tracks first; retries of known misses go last (2026-11-29: 306 retries, 3 hits, 2,077 new tracks starved)."""
    retry = _track("A", "Retry")
    new1, new2 = _track("B", "New1"), _track("C", "New2")
    history = _history({_key(retry): _history_entry(state="unmatched", uri=None, attempts=2)})
    plan = reconcile([retry, new1, new2], history, set(), _key)
    assert [t["title"] for t in plan.to_search] == ["New1", "New2", "Retry"]


# ── Duplicate files sharing a key: search once ───────────────────────────────

def test_duplicate_key_searched_once_when_never_seen():
    """Two library files with one key and no history entry must queue one search, not two."""
    tracks = [_track("Charli XCX", "360"), _track("Charli XCX", "360")]
    plan = reconcile(tracks, _history({}), set(), _key)
    assert len(plan.to_search) == 1


def test_duplicate_key_searched_once_when_unmatched():
    """Two library files with one unmatched key must queue one retry per run, not two."""
    tracks = [_track("Charli XCX", "360"), _track("Charli XCX", "360")]
    hist = _history({"Charli XCX|360": _history_entry(state="unmatched", uri=None, attempts=1)})
    plan = reconcile(tracks, hist, set(), _key)
    assert len(plan.to_search) == 1


def test_duplicate_key_searched_once_when_unknown_state():
    """Two library files with one key in an unknown state must queue one search, not two."""
    tracks = [_track("Charli XCX", "360"), _track("Charli XCX", "360")]
    hist = _history({"Charli XCX|360": _history_entry(state="weird", uri=None, attempts=1)})
    plan = reconcile(tracks, hist, set(), _key)
    assert len(plan.to_search) == 1

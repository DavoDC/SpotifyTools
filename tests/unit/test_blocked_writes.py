"""A rate-limit block on a playlist add or removal fails the run and stops all further API calls.

Offline: a fake spotipy client for the client tests, the simulator for the pipeline tests.
"""
import importlib
import json
import os

import spotipy

from spotify_tools import spotify_client as sc
from spotify_tools.history_store import HistoryStore
from spotify_tools.spotify_simulator import SimulatedSpotifyClient
from spotify_tools.sync_status import read_status

main_mod = importlib.import_module("spotify_tools.main")

REASON = "Spotify rate limit: test block"


class _BlockedSp:
    """Every playlist write is rate limited with a long Retry-After."""

    def _get_id(self, kind, value):
        return value

    def _post(self, *a, **k):
        raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "68167"})

    _delete = _post


def _real_client():
    client = sc.RealSpotifyClient.__new__(sc.RealSpotifyClient)
    client._sp = _BlockedSp()
    return client


def test_blocked_add_tells_the_caller():
    result = _real_client().add_tracks("pl", ["spotify:track:a"])
    assert "Retry-After=68167" in result.abort


def test_blocked_remove_tells_the_caller():
    result = _real_client().remove_tracks("pl", ["spotify:track:a"])
    assert "Retry-After=68167" in result.abort
    assert result.failed and result.removed_count == 0


class _Client(SimulatedSpotifyClient):
    """Simulator that logs every call; the write named by `block` is cut short by a block."""

    def __init__(self, fixture, block=None, written=0, dupes=None):
        super().__init__(fixture_data=fixture)
        self.block, self.written, self.dupes = block, written, dupes or {}
        self.calls = []

    def search_track(self, track):
        self.calls.append("search")
        if self.block == "search" and self.calls.count("search") > self.written:
            raise sc.RateLimitAbort(REASON)
        return super().search_track(track)

    def get_playlist_uris(self, playlist_id):
        self.calls.append("read")
        return super().get_playlist_uris(playlist_id)

    def find_duplicates(self, playlist_id):
        self.calls.append("dupes")
        return dict(self.dupes)

    def add_tracks(self, playlist_id, uris):
        self.calls.append("add")
        if self.block != "add":
            return super().add_tracks(playlist_id, uris)
        super().add_tracks(playlist_id, uris[:self.written])
        return sc.BlockedAddResult(succeeded=uris[:self.written], failed=uris[self.written:], abort=REASON)

    def remove_tracks(self, playlist_id, uris):
        self.calls.append("remove")
        if self.block != "remove":
            return super().remove_tracks(playlist_id, uris)
        return sc.BlockedRemoveResult(removed_count=0, failed=True, abort=REASON)


def _library(tmp_path, titles):
    library = tmp_path / "lib"
    library.mkdir()
    for n, title in enumerate(titles):
        (library / f"{n}.xml").write_text(
            f"<Track><Title>{title}</Title><Artists>Band</Artists><Album>A</Album><Year>2024</Year></Track>",
            encoding="utf-8")
    return str(library)


def _hit(name):
    return {"spotify_id": name, "name": name, "artist": "Band", "album": "A",
            "confidence": "exact", "uri": f"spotify:track:{name}"}


def _run(tmp_path, client, titles, history=None):
    history_path = str(tmp_path / "history.json")
    if history is not None:
        with open(history_path, "w", encoding="utf-8") as fh:
            json.dump({"version": 2, "tracks": history}, fh)
    status_path = str(tmp_path / "status.json")
    config = {"spotify_client_id": "t", "spotify_client_secret": "t",
              "spotify_redirect_uri": "http://localhost:8888",
              "spotify_playlist_id": "pl", "audiomirror_path": _library(tmp_path, titles)}
    result = main_mod.run_pipeline(client=client, config=config, history_store=HistoryStore(history_path),
                                   history_path=history_path, report_dir=str(tmp_path / "reports"),
                                   search_delay=0, interactive=False, status_path=status_path)
    tracks = {}
    if os.path.exists(history_path):
        with open(history_path, encoding="utf-8") as fh:
            tracks = json.load(fh).get("tracks", {})
    return result, read_status(status_path), tracks


def _fixture(titles, playlist=()):
    return {"initial_playlist": list(playlist),
            "search_responses": {f"Band|{t}": [_hit(t)] for t in titles}}


def _added(title):
    return {"state": "added", "display": f"Band - {title}", "spotify_uri": f"spotify:track:{title}",
            "spotify_id": title, "search_attempts": 1}


def _assert_failed(result, status):
    assert result["error"] == REASON
    assert main_mod._exit_code(result) == 1
    assert status["state"] == "error" and status["error"] == REASON


def test_blocked_recovery_fails_the_run_counts_written_only_and_stops_calling(tmp_path):
    client = _Client(_fixture(["One", "Two", "New"], playlist=["spotify:track:stale"]), block="add", written=1)
    result, status, _ = _run(tmp_path, client, ["One", "Two", "New"],
                             history={"Band|One": _added("One"), "Band|Two": _added("Two")})
    _assert_failed(result, status)
    assert result["recovered"] == 1 and result["removed"] == 0
    assert client.calls == ["read", "dupes", "add"]


def test_blocked_dedupe_removal_fails_the_run_and_stops_calling(tmp_path):
    client = _Client(_fixture(["One"]), block="remove", dupes={"spotify:track:x": 1})
    result, status, _ = _run(tmp_path, client, ["One"])
    _assert_failed(result, status)
    assert client.calls == ["read", "dupes", "remove"]


def test_blocked_removal_fails_the_run_and_stops_calling(tmp_path):
    client = _Client(_fixture(["One"], playlist=["spotify:track:stale"]), block="remove")
    result, status, _ = _run(tmp_path, client, ["One"])
    _assert_failed(result, status)
    assert result["removed"] == 0 and result["searched"] == 0
    assert client.calls == ["read", "dupes", "remove"]


def test_blocked_flush_stops_searching_and_keeps_history_to_what_was_written(tmp_path, monkeypatch):
    monkeypatch.setattr(main_mod, "FLUSH_INTERVAL", 2)
    titles = ["One", "Two", "Three"]
    client = _Client(_fixture(titles), block="add", written=1)
    result, status, tracks = _run(tmp_path, client, titles)
    _assert_failed(result, status)
    assert client.calls == ["read", "dupes", "search", "search", "add"]
    assert result["added"] == 1
    assert sorted(e["state"] for e in tracks.values()) == ["added", "unmatched"]


def test_blocked_final_upload_fails_the_run_and_counts_written_only(tmp_path):
    titles = ["One", "Two"]
    client = _Client(_fixture(titles), block="add", written=1)
    result, status, tracks = _run(tmp_path, client, titles)
    _assert_failed(result, status)
    assert result["added"] == 1
    assert sorted(e["state"] for e in tracks.values()) == ["added", "unmatched"]


def test_blocked_upload_also_unmarks_a_key_sharing_the_queued_track(tmp_path):
    titles = ["One", "Uno"]
    fixture = {"initial_playlist": [], "search_responses": {f"Band|{t}": [_hit("One")] for t in titles}}
    client = _Client(fixture, block="add", written=0)
    result, status, tracks = _run(tmp_path, client, titles)
    _assert_failed(result, status)
    assert result["added"] == 0
    assert [e["state"] for e in tracks.values()] == ["unmatched", "unmatched"]


def test_blocked_search_does_not_upload_the_queued_tracks(tmp_path):
    titles = ["One", "Two"]
    client = _Client(_fixture(titles), block="search", written=1)
    result, status, tracks = _run(tmp_path, client, titles)
    _assert_failed(result, status)
    assert "add" not in client.calls
    assert result["added"] == 0
    assert [e["state"] for e in tracks.values()] == ["unmatched"]


class _OnceLimitedSp:
    """The first playlist read is rate limited with Retry-After 90; the second succeeds."""

    def __init__(self):
        self.calls = 0

    def playlist(self, *a, **k):
        self.calls += 1
        if self.calls == 1:
            raise spotipy.exceptions.SpotifyException(429, -1, "limited", headers={"Retry-After": "90"})
        return {"ok": True}


def test_429_retry_waits_retry_after_plus_one_second(monkeypatch):
    sleeps = []
    monkeypatch.setattr(sc.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(sc, "_consecutive_429", 0)
    sp = _OnceLimitedSp()
    assert sc._retry_call(sp, "playlist", "pl") == {"ok": True}
    assert sp.calls == 2
    assert sleeps == [91]

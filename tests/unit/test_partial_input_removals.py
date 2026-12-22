"""Sync-level guards: partial input or a failed dedupe must never queue playlist removals.

Search and add still run in every case. A genuine first run (no history file) still removes as before.
"""

import os
import tempfile

from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from spotify_tools.spotify_interface import RemoveResult
from spotify_tools.spotify_simulator import SimulatedSpotifyClient

STALE = "spotify:track:stale"
GOOD = "spotify:track:good"
GOOD_XML = ("<Track><Title>360</Title><Artists>Charli XCX</Artists>"
            "<Album>BRAT</Album><Year>2024</Year></Track>")


def _hit(uri):
    return {"spotify_id": uri.rsplit(":", 1)[-1], "name": "360", "artist": "Charli XCX",
            "album": "BRAT", "confidence": "exact", "uri": uri}


def _fixture():
    return {"initial_playlist": [STALE], "search_responses": {"Charli XCX|360": [_hit(GOOD)]}}


class _RecordingClient(SimulatedSpotifyClient):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.remove_calls = []

    def remove_tracks(self, playlist_id, uris):
        self.remove_calls.append(list(uris))
        return super().remove_tracks(playlist_id, uris)


def _config(library):
    return {"spotify_client_id": "t", "spotify_client_secret": "t",
            "spotify_redirect_uri": "http://localhost:8888", "spotify_playlist_id": "pl",
            "library_path": library}


def _run(d, client, library, history_path):
    run_pipeline(client=client, config=_config(library), history_store=HistoryStore(history_path),
                 history_path=history_path, report_dir=os.path.join(d, "reports"),
                 search_delay=0, interactive=False)


def _library_dir(d, extra=None):
    lib = os.path.join(d, "lib")
    os.makedirs(lib, exist_ok=True)
    with open(os.path.join(lib, "good.xml"), "w", encoding="utf-8") as f:
        f.write(GOOD_XML)
    for name, text in (extra or {}).items():
        with open(os.path.join(lib, name), "w", encoding="utf-8") as f:
            f.write(text)
    return lib


def _assert_no_removal_but_search_and_add(client):
    assert not any(STALE in call for call in client.remove_calls)
    assert STALE in client.playlist_contents
    assert GOOD in client.playlist_contents


def test_unparsable_xml_file_queues_no_removals(capsys):
    with tempfile.TemporaryDirectory() as d:
        library = _library_dir(d, {"bad.xml": "<Track><Title>"})
        client = _RecordingClient(fixture_data=_fixture())
        _run(d, client, library, os.path.join(d, "history.json"))
    _assert_no_removal_but_search_and_add(client)
    assert "Skipping playlist removals" in capsys.readouterr().out


def test_csv_error_after_good_rows_queues_no_removals(capsys):
    # The bad bytes sit past the first read chunk, so the good rows are read before the error.
    header = "artist,title,album,year\n"
    row = "Charli XCX,360,BRAT,2024\n"
    body = header + row * 700 + "\n"
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "list.csv")
        with open(path, "wb") as f:
            f.write(body.encode("utf-8") + b"\xff\xfe\xff\n")
        client = _RecordingClient(fixture_data=_fixture())
        _run(d, client, path, os.path.join(d, "history.json"))
    _assert_no_removal_but_search_and_add(client)
    assert "Skipping playlist removals" in capsys.readouterr().out


def test_corrupt_history_and_backup_queues_no_removals(capsys):
    with tempfile.TemporaryDirectory() as d:
        library = _library_dir(d)
        history_path = os.path.join(d, "history.json")
        with open(history_path, "w", encoding="utf-8") as f:
            f.write("{not json")
        with open(history_path + ".bak", "w", encoding="utf-8") as f:
            f.write("{also not json")
        client = _RecordingClient(fixture_data=_fixture())
        _run(d, client, library, history_path)
    _assert_no_removal_but_search_and_add(client)
    assert "Skipping playlist removals" in capsys.readouterr().out


def test_first_run_without_history_still_removes_stale_tracks():
    with tempfile.TemporaryDirectory() as d:
        library = _library_dir(d)
        client = _RecordingClient(fixture_data=_fixture())
        _run(d, client, library, os.path.join(d, "history.json"))
    assert [STALE] in client.remove_calls
    assert STALE not in client.playlist_contents
    assert GOOD in client.playlist_contents


def test_failed_dedupe_queues_no_removals(capsys):
    class FailedDedupeClient(_RecordingClient):
        def find_duplicates(self, playlist_id):
            return {"spotify:track:dup": 1}

        def remove_tracks(self, playlist_id, uris):
            self.remove_calls.append(list(uris))
            return RemoveResult(removed_count=0, failed=True)

    with tempfile.TemporaryDirectory() as d:
        library = _library_dir(d)
        client = FailedDedupeClient(fixture_data=_fixture())
        _run(d, client, library, os.path.join(d, "history.json"))
    # Only the dedupe call ran: the failed dedupe queued no removal of the stale track.
    assert client.remove_calls == [["spotify:track:dup"]]
    assert GOOD in client.playlist_contents
    out = capsys.readouterr().out
    assert "not confirmed removed" in out
    assert "Skipping playlist removals" in out

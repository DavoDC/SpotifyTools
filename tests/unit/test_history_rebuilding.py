"""After damaged history, removals stay off until a run has searched the whole library again."""
import os

from spotify_tools.history_store import HistoryStore
from spotify_tools.main import run_pipeline
from tests.unit.test_partial_input_removals import STALE, _RecordingClient, _config, _hit

TITLES = ["one", "two", "three"]
URIS = [f"spotify:track:{t}" for t in TITLES]


def _setup(d):
    lib = os.path.join(d, "lib")
    os.makedirs(lib)
    for title in TITLES:
        with open(os.path.join(lib, f"{title}.xml"), "w", encoding="utf-8") as f:
            f.write(f"<Track><Title>{title}</Title><Artists>Band</Artists></Track>")
    path = os.path.join(d, "history.json")
    for name in (path, path + ".bak"):
        with open(name, "w", encoding="utf-8") as f:
            f.write("{damaged")
    return lib, path


def _run(d, lib, path):
    responses = {f"Band|{t}": [dict(_hit(u), name=t, artist="Band")] for t, u in zip(TITLES, URIS)}
    client = _RecordingClient(fixture_data={"initial_playlist": URIS + [STALE], "search_responses": responses})
    run_pipeline(client=client, config=_config(lib), history_store=HistoryStore(path), history_path=path,
                 report_dir=os.path.join(d, "reports"), search_delay=0, interactive=False)
    return client


def test_removals_stay_off_until_the_history_is_rebuilt(tmp_path, monkeypatch):
    d = str(tmp_path)
    lib, path = _setup(d)
    monkeypatch.setenv("SPOTIFY_MAX_SEARCHES", "1")
    for _ in range(3):
        assert _run(d, lib, path).remove_calls == []
    monkeypatch.setenv("SPOTIFY_MAX_SEARCHES", "0")
    _run(d, lib, path)
    assert _run(d, lib, path).remove_calls == [[STALE]]


def test_a_save_between_runs_keeps_the_marker(tmp_path):
    _, path = _setup(str(tmp_path))
    store = HistoryStore(path)
    store.save(store.load())
    problems = []
    store.load(problems)
    assert problems

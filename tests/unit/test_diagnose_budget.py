"""diagnose.py must make every Spotify call through _retry_call (the call budget and 429 handling).

Fakes only: a fake client, a recorder in place of _retry_call, tmp_path config and log. No network.
"""
import ast
import json
import os

from spotify_tools import diagnose

DIAGNOSE_PATH = diagnose.__file__


def test_diagnose_makes_no_direct_spotipy_calls():
    with open(DIAGNOSE_PATH, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=DIAGNOSE_PATH)
    hits = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "sp":
                hits.append(f"line {node.lineno}: sp.{node.func.attr}(...)")
    assert not hits, "direct spotipy calls bypass _retry_call: " + "; ".join(hits)


def test_diagnose_routes_every_call_through_retry_call(monkeypatch, tmp_path):
    canned = {
        "current_user": {"id": "u1", "display_name": "U"},
        "current_user_playlists": {"items": [{"id": "p1", "name": "P"}]},
        "playlist": {"name": "P", "public": False, "owner": {"id": "u1"},
                     "items": {"total": 0, "items": []}},
    }
    seen = []
    fake_sp = object()

    class FakeClient:
        def __init__(self, config):
            self._sp = fake_sp

    def recorder(sp, method, *args, **kwargs):
        seen.append((sp, method))
        return canned[method]

    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps({"spotify_playlist_id": "p1"}), encoding="utf-8")
    log_path = tmp_path / "diagnose.log"

    monkeypatch.setattr(diagnose, "RealSpotifyClient", FakeClient)
    monkeypatch.setattr(diagnose, "_retry_call", recorder)
    monkeypatch.setattr(diagnose, "CONFIG_PATH", str(config_path))
    monkeypatch.setattr(diagnose, "LOG_FILE", str(log_path))
    monkeypatch.setattr(diagnose, "SILENT", True)

    diagnose._run_diagnostics()

    assert seen, "_run_diagnostics made no calls through _retry_call"
    assert all(sp is fake_sp for sp, _ in seen), "a call reached a client other than _sp"
    assert {m for _, m in seen} == {"current_user", "current_user_playlists", "playlist"}
    assert os.path.exists(log_path)
    with open(log_path, encoding="utf-8") as f:
        log = f.read()
    assert "FAIL" not in log, log

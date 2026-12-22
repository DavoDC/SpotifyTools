"""The real client's HTTP path: spotipy must not retry on its own, so Retry-After reaches _retry_call.

A stub HTTP server on 127.0.0.1 stands in for the Spotify API. The client is built by the real
RealSpotifyClient.__init__; only the OAuth manager, the cache path, the call budget and the
block ledger are replaced. No network beyond loopback, no real auth, no data/ files, sleeps patched.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from spotify_tools import spotify_client as sc


class _Budget:
    def reserve(self):
        return True

    def on_block(self):
        pass


class _FakeOAuth:
    def __init__(self, **kwargs):
        pass

    def get_access_token(self, *args, **kwargs):
        return "dummy-token"


class _Stub:
    """Answers from script in order (one entry per request), then from default."""

    def __init__(self):
        self.script = []
        self.default = (200, {}, {"snapshot_id": "x"})
        self.seen = []  # (method, path) of every request received
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                stub.seen.append((self.command, self.path))
                status, headers, body = stub.script.pop(0) if stub.script else stub.default
                payload = json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _answer
            do_POST = _answer

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self):
        return [s for s in self.seen if s[0] == "POST"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub(monkeypatch, tmp_path):
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    monkeypatch.setattr(sc, "_call_budget", lambda: _Budget())
    monkeypatch.setattr(sc, "_budget", lambda: _Budget())
    monkeypatch.setattr(sc, "BLOCK_LEDGER_PATH", str(tmp_path / "block_ledger.jsonl"))
    monkeypatch.setattr(sc, "CACHE_PATH", str(tmp_path / ".cache"))
    monkeypatch.setattr(sc, "SpotifyOAuth", _FakeOAuth)
    sc._consecutive_429 = 0
    sc._any_success = True
    sc._search_success = False
    sc._unblock_streak = 0
    server = _Stub()
    yield server
    server.close()


def _client(stub):
    config = {
        "spotify_client_id": "test-id",
        "spotify_client_secret": "test-secret",
        "spotify_redirect_uri": "http://127.0.0.1/callback",
    }
    client = sc.RealSpotifyClient(config)
    client._sp.prefix = stub.url
    return client


def test_429_with_retry_after_is_sent_once_and_the_abort_carries_the_wait(stub):
    stub.default = (429, {"Retry-After": "68167"}, {"error": {"status": 429, "message": "slow down"}})
    client = _client(stub)
    with pytest.raises(sc.RateLimitAbort) as info:
        sc._retry_call(client._sp, "current_user")
    assert len(stub.seen) == 1
    assert "68167" in str(info.value)


def test_playlist_add_502_is_sent_exactly_once(stub):
    stub.script = [(502, {}, {"error": {"status": 502, "message": "bad gateway"}})]
    uris = [f"spotify:track:{n}" for n in range(3)]
    result = _client(stub).add_tracks("pl", uris)
    assert len(stub.posts()) == 1
    assert result.failed == uris and result.succeeded == []


def test_playlist_add_400_fails_the_batch_after_one_post(stub):
    stub.script = [(400, {}, {"error": {"status": 400, "message": "bad request"}})]
    uris = [f"spotify:track:{n}" for n in range(3)]
    result = _client(stub).add_tracks("pl", uris)
    assert len(stub.posts()) == 1
    assert result.failed == uris and result.succeeded == []

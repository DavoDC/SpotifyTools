"""Run-log volume and stage timing.

Third-party DEBUG lines (spotipy request dumps, urllib3 request lines) are quiet at INFO,
each API call logs one DEBUG success line instead of three, and every stage logs start and done lines.

Fakes only: a fake spotipy-shaped object, tmp_path ledgers from conftest. No network, no real data/ folder.
"""
import logging
from datetime import datetime

from spotify_tools import main
from spotify_tools import spotify_client as sc
from spotify_tools.main import _StatusReporter


class _FakeSp:
    def search(self, **kw):
        return {"ok": 1}


def test_setup_logging_quiets_spotipy_and_urllib3(tmp_path):
    root = logging.getLogger()
    before = list(root.handlers)
    saved = {name: logging.getLogger(name).level for name in ("spotipy", "urllib3")}
    try:
        main.setup_logging(str(tmp_path))
        # Explicit level, not effective: the effective level inherits root and passes without the change.
        assert logging.getLogger("spotipy").level >= logging.INFO
        assert logging.getLogger("urllib3").level >= logging.INFO
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        for name, level in saved.items():
            logging.getLogger(name).setLevel(level)


def test_retry_call_success_logs_exactly_one_api_line(caplog):
    caplog.set_level(logging.DEBUG)
    result = sc._retry_call(_FakeSp(), "search", q="x")
    assert result == {"ok": 1}
    api_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[API]")]
    assert len(api_lines) == 1
    assert api_lines[0].startswith("[API] search ok (attempt 1)")
    assert "kwargs_keys=['q']" in api_lines[0]


def test_stage_start_and_done_lines_in_order(caplog):
    caplog.set_level(logging.INFO)
    reporter = _StatusReporter(None, datetime.now())
    reporter.stage_start("a", total=3)
    reporter.stage_start("b")
    reporter.finish({})
    stage_lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[STAGE]")]
    assert len(stage_lines) == 4
    assert stage_lines[0] == "[STAGE] a start (3 items)"
    assert stage_lines[1].startswith("[STAGE] a done in ")
    assert stage_lines[2] == "[STAGE] b start"
    assert stage_lines[3].startswith("[STAGE] b done in ")

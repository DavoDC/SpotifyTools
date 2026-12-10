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


def test_setup_logging_writes_file_even_when_root_has_a_handler(tmp_path):
    root = logging.getLogger()
    before = list(root.handlers)
    before_level = root.level
    root.addHandler(logging.NullHandler())
    try:
        log_file = main.setup_logging(str(tmp_path))
        logging.info("[STAGE] probe start")
    finally:
        for handler in list(root.handlers):
            if handler not in before:
                root.removeHandler(handler)
                handler.close()
        root.setLevel(before_level)
    with open(log_file, encoding="utf-8") as fh:
        assert "[STAGE] probe start" in fh.read()


def _run_logged_sample(tmp_path, **setup_kwargs):
    # basicConfig is a no-op when root already has handlers (pytest adds its own), so the
    # root handlers and level are cleared for the call and restored in finally.
    root = logging.getLogger()
    before = list(root.handlers)
    before_level = root.level
    root.handlers = []
    try:
        log_file = main.setup_logging(str(tmp_path), **setup_kwargs)
        logging.debug("[SEARCH] query=x")
        logging.debug("[API] search ok (attempt 1) kwargs_keys=['q']")
        logging.debug("[DECISION] a -> HIGH queued for upload (1 pending)")
        logging.debug("[MATCH]  HIGH | a - b (c) | uri=u")
        logging.info("[STAGE] s start")
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            handler.close()
        root.handlers = before
        root.setLevel(before_level)
    with open(log_file, encoding="utf-8") as fh:
        return fh.read()


def test_file_log_keeps_decisions_drops_search_detail(tmp_path):
    text = _run_logged_sample(tmp_path)
    assert "[DECISION]" in text
    assert "[MATCH]" in text
    assert "[STAGE]" in text
    assert "[SEARCH]" not in text
    assert "[API]" not in text


def test_file_log_debug_flag_keeps_everything(tmp_path):
    text = _run_logged_sample(tmp_path, debug=True)
    assert "[SEARCH]" in text
    assert "[API]" in text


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

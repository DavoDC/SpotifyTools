"""Log safety: bearer tokens never reach a log file, and huge API dumps are cut to one short line."""
import logging

from spotify_tools.log_filter import MAX_LINE, SafeLogFilter, scrub


def test_scrub_hides_bearer_token_in_headers_dict():
    line = "Headers: {'Authorization': 'Bearer BQDk0Eaa-_xyz123', 'Content-Type': 'application/json'}"
    out = scrub(line)
    assert "BQDk0Eaa" not in out
    assert "Bearer [redacted]" in out
    assert "Content-Type" in out


def test_scrub_hides_access_and_refresh_token_values():
    out = scrub('{"access_token": "abc123", "refresh_token": "def456", "x": 1}')
    assert "abc123" not in out and "def456" not in out
    assert '"x": 1' in out


def test_scrub_cuts_long_lines_and_says_how_much():
    out = scrub("RESULTS: " + "x" * 5000)
    assert len(out) < MAX_LINE + 60
    assert "chars cut" in out


def test_short_plain_lines_are_untouched():
    assert scrub("[MATCH] EXACT | A - B") == "[MATCH] EXACT | A - B"


def test_filter_rewrites_record_message_and_keeps_it():
    rec = logging.LogRecord("x", logging.DEBUG, __file__, 1, "Bearer %s", ("SECRETTOKEN",), None)
    assert SafeLogFilter().filter(rec) is True
    assert "SECRETTOKEN" not in rec.getMessage()
    assert rec.args == ()

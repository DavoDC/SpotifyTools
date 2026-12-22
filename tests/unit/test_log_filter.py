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


def test_scrub_hides_bearer_token_in_any_case():
    out = scrub("authorization: bearer LOWERTOKEN123")
    assert "LOWERTOKEN123" not in out
    assert "[redacted]" in out


def test_scrub_hides_upper_case_token_field():
    out = scrub("ACCESS_TOKEN=UPPERTOKEN456 status=ok")
    assert "UPPERTOKEN456" not in out
    assert "status=ok" in out


def test_scrub_hides_basic_authorization_value():
    out = scrub("Authorization: Basic dXNlcjpwYXNzd29yZA==")
    assert "dXNlcjpwYXNzd29yZA" not in out
    assert "[redacted]" in out


def test_scrub_leaves_plain_word_basic_alone():
    assert scrub("basic plan, Basic setup") == "basic plan, Basic setup"


def test_filter_scrubs_token_inside_exception_traceback():
    try:
        raise RuntimeError("refresh failed: access_token=TRACEBACKTOKEN789 denied")
    except RuntimeError:
        import sys
        exc_info = sys.exc_info()
    rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "sync failed", (), exc_info)
    assert SafeLogFilter().filter(rec) is True
    rendered = logging.Formatter().format(rec)
    assert "TRACEBACKTOKEN789" not in rendered
    assert "Traceback" in rendered
    assert "RuntimeError" in rendered


def test_filter_scrubs_exc_text_already_formatted_by_another_handler():
    rec = logging.LogRecord("x", logging.ERROR, __file__, 1, "sync failed", (), None)
    rec.exc_text = "Traceback (most recent call last):\nValueError: Bearer EXCTEXTTOKEN000"
    assert SafeLogFilter().filter(rec) is True
    assert "EXCTEXTTOKEN000" not in rec.exc_text

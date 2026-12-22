"""diagnose.out() must scrub every message (file and print) through log_filter.scrub.

Fake token only, tmp_path log file, no network, no real data folder.
"""
from spotify_tools import diagnose

FAKE_TOKEN = "BQDk0Eaa-_xyz123"


def test_out_scrubs_bearer_token_from_log_file(monkeypatch, tmp_path, capsys):
    log_path = tmp_path / "diagnose.log"
    monkeypatch.setattr(diagnose, "LOG_FILE", str(log_path))
    monkeypatch.setattr(diagnose, "SILENT", False)

    diagnose.out(f"     FAIL: 401 Unauthorized Bearer {FAKE_TOKEN}")

    log = log_path.read_text(encoding="utf-8")
    assert FAKE_TOKEN not in log, log
    assert "Bearer [redacted]" in log, log
    printed = capsys.readouterr().out
    assert FAKE_TOKEN not in printed, printed


def test_check_scrubs_token_carried_by_exception(monkeypatch, tmp_path):
    log_path = tmp_path / "diagnose.log"
    monkeypatch.setattr(diagnose, "LOG_FILE", str(log_path))
    monkeypatch.setattr(diagnose, "SILENT", True)

    def boom():
        raise RuntimeError(f"request failed, header was Bearer {FAKE_TOKEN}")

    assert diagnose.check("auth", boom) is None

    log = log_path.read_text(encoding="utf-8")
    assert FAKE_TOKEN not in log, log
    assert "FAIL" in log, log

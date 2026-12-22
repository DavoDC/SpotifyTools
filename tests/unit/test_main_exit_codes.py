"""Config failures in main() must exit non-zero with a readable message."""
import importlib
import sys

import pytest

main_mod = importlib.import_module("spotify_tools.main")


def _argv(monkeypatch):
    monkeypatch.setattr(main_mod, "setup_logging", lambda *a, **k: "run.log")
    monkeypatch.setattr(sys, "argv", ["main", "--no-prompt"])


def test_main_missing_config_exits_nonzero(monkeypatch, capsys):
    _argv(monkeypatch)
    monkeypatch.setattr(main_mod, "load_config", lambda path: {})
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    assert "Config not found" in capsys.readouterr().out


def test_main_missing_keys_exits_nonzero(monkeypatch, capsys):
    _argv(monkeypatch)
    monkeypatch.setattr(main_mod, "load_config", lambda path: {"spotify_client_id": ""})
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    assert "Config missing keys" in capsys.readouterr().out


def test_main_malformed_config_json_exits_nonzero_with_readable_message(monkeypatch, capsys, tmp_path):
    _argv(monkeypatch)
    bad = tmp_path / "config.json"
    bad.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(main_mod, "CONFIG_PATH", str(bad))
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code not in (0, None)
    out = capsys.readouterr().out
    assert "not valid JSON" in out
    assert str(bad) in out
    assert "JSONDecodeError" not in out

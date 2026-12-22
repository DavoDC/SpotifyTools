"""Launch scripts must not discard a failure: checked cd, python's exit code kept, no 'done' after failure."""
import os
import re

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "scripts")


def _read(name):
    with open(os.path.join(SCRIPTS, name), "rb") as f:
        return f.read()


def _lines(name):
    return _read(name).decode("ascii").split("\r\n") if b"\r\n" in _read(name) else _read(name).decode("ascii").split("\n")


def test_bat_files_are_ascii_and_crlf():
    for name in ("run.bat", "open_playlist.bat"):
        data = _read(name)
        assert all(b < 128 for b in data), f"{name} has non-ASCII bytes"
        assert b"\r\n" in data, f"{name} lacks CRLF"
        assert not re.search(rb"(?<!\r)\n", data), f"{name} has bare LF"


def test_run_sh_checks_cd_and_keeps_python_exit_code():
    text = _read("run.sh").decode("ascii")
    cd_line = next(l for l in text.splitlines() if l.startswith("cd "))
    assert "|| " in cd_line, "cd failure is not checked"
    assert "rc=$?" in text, "python exit code is discarded"
    assert 'fail "spotify_tools.main exited with code $rc" "$rc"' in text, "script does not exit with python's code"


def test_run_sh_runs_diagnose_in_foreground_before_main():
    lines = _read("run.sh").decode("ascii").splitlines()
    diag = [i for i, l in enumerate(lines) if "spotify_tools.diagnose" in l]
    main = [i for i, l in enumerate(lines) if "spotify_tools.main" in l]
    assert diag, "run.sh does not run diagnose"
    assert main, "run.sh does not run main"
    assert not any(lines[i].rstrip().endswith("&") for i in diag), "diagnose is backgrounded, racing the sync"
    assert diag[0] < main[0], "diagnose runs after main"


def test_run_sh_announces_launch_check_around_diagnose():
    lines = _read("run.sh").decode("ascii").splitlines()
    diag = next(i for i, l in enumerate(lines) if "spotify_tools.diagnose" in l)
    assert any(l.startswith("echo ") and "Checking Spotify sign-in" in l for l in lines[:diag]), \
        "no echo announces the launch check before diagnose"
    assert any(l.startswith("echo ") and "Check finished, starting sync." in l for l in lines[diag + 1:]), \
        "no echo says the check finished after diagnose"
    assert b"\r" not in _read("run.sh"), "run.sh has CR characters, expected LF"


def test_run_sh_stops_sync_only_on_rate_limit_exit():
    lines = _read("run.sh").decode("ascii").splitlines()
    diag = next(i for i, l in enumerate(lines) if "spotify_tools.diagnose" in l)
    main = next(i for i, l in enumerate(lines) if "spotify_tools.main" in l)
    block = lines[diag + 1:main]
    assert any(l.strip().startswith('if [ "$diag_rc" -eq 3 ]; then') for l in block), \
        "run.sh does not test diagnose exit code 3"
    assert any(l.strip().startswith("fail ") and l.rstrip().endswith(" 3") for l in block), \
        "rate-limit exit does not call fail with code 3 before the sync"


def test_run_sh_prints_no_done_message():
    assert "done" not in _read("run.sh").decode("ascii").lower()


def test_run_bat_checks_terminal_launch():
    lines = _lines("run.bat")
    launch = next(i for i, l in enumerate(lines) if l.startswith("wt.exe"))
    assert any(l.strip().startswith("if errorlevel 1") for l in lines[launch + 1:launch + 3]), \
        "wt.exe failure is not checked"


def test_open_playlist_checks_cd_and_python_exit_code():
    lines = _lines("open_playlist.bat")
    cd = next(i for i, l in enumerate(lines) if l.startswith("cd /d"))
    assert lines[cd + 1].strip().startswith("if errorlevel 1"), "cd failure is not checked"
    py = next(i for i, l in enumerate(lines) if "-m spotify_tools.open_playlist" in l)
    tail = "\n".join(lines[py + 1:py + 4])
    assert "%ERRORLEVEL%" in tail or "%RC%" in tail, "python exit code is discarded"


def test_open_playlist_done_only_on_success():
    lines = _lines("open_playlist.bat")
    done = next(i for i, l in enumerate(lines) if "open_playlist done" in l)
    failure_exit = [i for i, l in enumerate(lines) if l.strip() == "exit /b %RC%"]
    assert failure_exit and failure_exit[0] < done, "done is printed without a failure exit first"

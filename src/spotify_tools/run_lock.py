"""Single-run lock for a real sync (data/run.lock).

The lock file holds {"pid": <our pid>, "epoch": <seconds when taken>}. acquire()
creates it with O_CREAT|O_EXCL, so two runs cannot both create it. When the file
already exists, the lock is taken over when its holder is dead, the file is
unreadable, or it is older than STALE_AFTER_S, even if that holder is still alive.
A lock younger than STALE_AFTER_S whose holder is alive is never taken over.

Liveness: on Windows, os.kill(pid, 0) TERMINATES the process, so this module asks
the kernel instead (OpenProcess + GetExitCodeProcess). On other systems
os.kill(pid, 0) only probes. When liveness cannot be decided, the holder is
treated as alive, so the lock is kept rather than stolen.
"""
import json
import logging
import os
import sys
import time
import uuid

STALE_AFTER_S = 6 * 3600
_STILL_ACTIVE = 259                      # GetExitCodeProcess value for a running process
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5


def _windows_pid_alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # No such process, or it exists but we may not query it.
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)  # safe on POSIX: signal 0 only checks
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return False
    return True


def _holder(path: str) -> dict | None:
    """The lock's {"pid", "epoch"}, or None when the file is missing, unreadable or malformed."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    pid, epoch = data.get("pid"), data.get("epoch")
    if not isinstance(pid, int) or isinstance(pid, bool):
        return None
    if not isinstance(epoch, (int, float)) or isinstance(epoch, bool):
        return None
    return {"pid": pid, "epoch": float(epoch)}


def _may_take_over(path: str) -> bool:
    """True when the existing lock is dead, unreadable or older than STALE_AFTER_S."""
    holder = _holder(path)
    if holder is None:
        return True
    if time.time() - holder["epoch"] > STALE_AFTER_S:
        return True
    return not _pid_alive(holder["pid"])


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _claim_stale(path: str) -> str:
    """Move the stale lock aside under a unique name, so only one run can own it.

    Returns "taken" (the stale file is ours to delete, so create the lock next), "retry"
    (another run moved or removed it first) or "busy" (it went live, so it was put back).
    The lock is never deleted unless it is still stale after the rename.
    """
    claimed = f"{path}.takeover-{os.getpid()}-{uuid.uuid4().hex}"
    try:
        os.rename(path, claimed)
    except OSError:
        return "retry"
    if _may_take_over(claimed):
        _remove_quietly(claimed)
        return "taken"
    # A live run's lock landed between our read and our rename: put it back, never delete it.
    try:
        os.link(claimed, path)  # fails if another run has created the lock since
    except OSError:
        try:
            os.rename(claimed, path)
        except OSError as e:
            logging.warning(f"Could not restore live run lock {path} ({e}); kept as {claimed}")
            return "busy"
    _remove_quietly(claimed)
    return "busy"


def acquire(path: str) -> bool:
    """Take the run lock. True when we hold it, False when a live run does (or the lock cannot be written)."""
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        for _ in range(3):  # one stale takeover, plus a retry if another run created the lock first
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if not _may_take_over(path):
                    logging.warning(f"Run lock {path} is held by a live run")
                    return False
                outcome = _claim_stale(path)
                if outcome == "busy":
                    logging.warning(f"Run lock {path} went live during takeover; held by a live run")
                    return False
                if outcome == "taken":
                    logging.info(f"Taking over stale run lock {path}")
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"pid": os.getpid(), "epoch": time.time()}, fh)
            return True
        return False
    except OSError as e:
        logging.warning(f"Could not take the run lock {path}: {e}")
        return False


def release(path: str) -> None:
    """Remove the lock only when it holds our pid. Never raises."""
    holder = _holder(path)
    if holder is not None and holder["pid"] == os.getpid():
        _remove_quietly(path)

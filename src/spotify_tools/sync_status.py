"""Sync status file: a JSON snapshot of a sync run that another program can poll.

The sync pipeline writes this file at stage starts, every 10 searches and at
the end. Writes are atomic (temp file in the same directory, then os.replace),
so a reader sees either the previous snapshot or the new one, never a partial.

Fields (all present in every written file):
  state       "running" | "done" | "error"
  stage       short stage name, "" when not set
  done        int, items finished in the current stage
  total       int, items planned in the current stage
  started_at  ISO timestamp of the run start
  updated_at  ISO timestamp of this write (set by write_status)
  summary     dict of counts when done, else None
  error       message when error, else None
  log_file    path of the run log, or None

read_status returns {"state": "never"} when the file is missing and
{"state": "unreadable"} when it is not a valid JSON object.
"""

import json
import os
import tempfile
from datetime import datetime

from spotify_tools.paths import REPO_ROOT

DEFAULT_STATUS_PATH = os.path.join(REPO_ROOT, "data", "sync_status.json")

STATES = ("running", "done", "error")
STATUS_FIELDS = ("state", "stage", "done", "total", "started_at", "updated_at",
                 "summary", "error", "log_file")

_DEFAULTS = {
    "state": "running",
    "stage": "",
    "done": 0,
    "total": 0,
    "summary": None,
    "error": None,
    "log_file": None,
}


def write_status(path: str, **fields) -> dict:
    """Atomically write a status snapshot to path and return what was written.

    Unset fields take the defaults above; started_at defaults to now and
    updated_at is always now. Unknown field names raise TypeError and unknown
    states raise ValueError, so a typo never reaches the file.
    """
    unknown = set(fields) - set(STATUS_FIELDS)
    if unknown:
        raise TypeError(f"unknown status field(s): {sorted(unknown)}")
    data = dict(_DEFAULTS)
    data.update(fields)
    if data["state"] not in STATES:
        raise ValueError(f"unknown status state: {data['state']!r}")
    now = datetime.now().isoformat(timespec="seconds")
    data["started_at"] = fields.get("started_at") or now
    data["updated_at"] = now
    _atomic_write_json(path, data)
    return data


def read_status(path: str) -> dict:
    """Return the status dict at path, or a sentinel state if absent or corrupt."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {"state": "never"}
    except (OSError, ValueError):
        return {"state": "unreadable"}
    if not isinstance(data, dict):
        return {"state": "unreadable"}
    return data


def _atomic_write_json(path: str, data: dict) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".sync_status.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise

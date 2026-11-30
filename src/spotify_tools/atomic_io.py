"""Atomic JSON writes: a reader sees the old file or the new one, never a partial.

The payload goes to a temp file in the same directory, which is then moved over
the target with os.replace. The temp file is removed if anything fails.
"""

import json
import os
import tempfile


def atomic_write_json(path: str, data, indent: int | None = None) -> None:
    """Write data as UTF-8 JSON to path atomically, creating the directory if needed."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=directory, prefix=".atomic_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=indent)
        os.replace(temp_path, path)
    except BaseException:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise

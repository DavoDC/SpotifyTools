"""atomic_write_json writes whole files and leaves no temp file behind, even on failure."""
import json
import os

import pytest

from spotify_tools.atomic_io import atomic_write_json


def test_writes_json_and_creates_the_directory(tmp_path):
    target = tmp_path / "sub" / "a.json"
    atomic_write_json(str(target), {"k": "é"}, indent=2)
    assert json.loads(target.read_text(encoding="utf-8")) == {"k": "é"}
    assert os.listdir(target.parent) == ["a.json"]


def test_failed_write_keeps_the_old_file_and_removes_the_temp(tmp_path):
    target = tmp_path / "a.json"
    atomic_write_json(str(target), {"ok": 1})
    with pytest.raises(TypeError):
        atomic_write_json(str(target), {"bad": object()})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": 1}
    assert os.listdir(tmp_path) == ["a.json"]

"""README.md and CLAUDE.md must match the code's public surface and OAuth scopes."""

import os

import pytest

import spotify_tools
from spotify_tools import spotify_client
from spotify_tools.paths import REPO_ROOT


def _read(doc):
    with open(os.path.join(REPO_ROOT, doc), encoding="utf-8") as fh:
        return fh.read()


@pytest.mark.parametrize("doc", ["README.md", "CLAUDE.md"])
def test_every_public_api_name_documented(doc):
    text = _read(doc)
    for name in spotify_tools.PUBLIC_API:
        assert name in text, f"{name} missing from {doc}"


def test_readme_names_public_api():
    assert "PUBLIC_API" in _read("README.md")


def test_readme_lists_oauth_scopes():
    text = _read("README.md")
    for scope in spotify_client.SCOPES.split():
        assert scope in text, f"OAuth scope {scope} missing from README.md"

"""Configuration loading and validation."""

import json
import os
import logging

from spotify_tools.paths import REPO_ROOT

CONFIG_PATH = os.path.join(REPO_ROOT, "config", "config.json")

REQUIRED_KEYS = [
    "spotify_client_id",
    "spotify_client_secret",
    "spotify_redirect_uri",
    "spotify_playlist_id",
    "library_path",
]

# Legacy key name, still read when library_path is absent or empty.
LEGACY_LIBRARY_KEY = "audiomirror_path"


def load_config(path: str = CONFIG_PATH) -> dict:
    """Load config from JSON file. Returns empty dict if missing."""
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_library_path(config: dict) -> str:
    """library_path wins; audiomirror_path is the legacy alias. Empty string when neither is set."""
    return config.get("library_path") or config.get(LEGACY_LIBRARY_KEY) or ""


def validate_config(config: dict) -> list[str]:
    """Return list of missing/empty required config keys.

    The library location is satisfied by either library_path or the legacy audiomirror_path.
    """
    missing = [k for k in REQUIRED_KEYS if k != "library_path" and not config.get(k)]
    if not resolve_library_path(config):
        missing.append("library_path")
    return missing

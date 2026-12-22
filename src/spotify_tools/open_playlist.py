#!/usr/bin/env python3
"""Spotify playlist helpers: ID parsing, search links, and track listing.

Accepts a playlist ID or a full Spotify URL:
  https://open.spotify.com/playlist/EXAMPLEPLAYLISTID0000?si=...
"""

import json
import logging
import os
import re
import sys

# This file lives at <repo>/src/spotify_tools/open_playlist.py, so one
# dirname() from here always lands at <repo>/src - needed on sys.path so
# `spotify_tools` is importable even when this script isn't launched from
# inside src/.
SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC_DIR)

from spotify_tools.config import load_config, CONFIG_PATH
from spotify_tools.spotify_client import RealSpotifyClient
from spotify_tools.paths import REPO_ROOT
from spotify_tools.atomic_io import atomic_write_json
from spotify_tools.spotify_interface import track_url  # re-exported: public name

CACHE_DIR = os.path.join(REPO_ROOT, "data", "playlist_cache")
LOG_FILE = os.path.join(REPO_ROOT, "data", "logs", "open_playlist.log")

logger = logging.getLogger(__name__)


def _setup_logging():
    """Configure the root logger for the CLI run. Called from main() only, never at import."""
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    logger = logging.getLogger()
    logger.setLevel(logging.DEBUG)

    fh = logging.FileHandler(LOG_FILE, mode="w")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter("%(message)s"))

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter("%(message)s"))

    from spotify_tools.log_filter import SafeLogFilter
    for handler in (fh, ch):
        handler.addFilter(SafeLogFilter())  # same rule as the sync log: no tokens, no huge dumps
    logger.addHandler(fh)
    logger.addHandler(ch)
    return logging.getLogger(__name__)


_PLAYLIST_ID_RE = re.compile(r"[A-Za-z0-9]+")


def extract_playlist_id(value: str) -> str:
    """Reduce a URL, spotify:playlist: URI or bare ID to the ID. Raises ValueError if it is not plain alphanumeric."""
    value = value.strip()
    match = re.search(r'playlist[/:]([A-Za-z0-9]+)', value)
    candidate = match.group(1) if match else value
    if not _PLAYLIST_ID_RE.fullmatch(candidate):
        raise ValueError("not a Spotify playlist URL, URI or ID")
    return candidate


def _cache_path(playlist_id: str) -> str:
    os.makedirs(CACHE_DIR, exist_ok=True)
    return os.path.join(CACHE_DIR, f"{playlist_id}.json")


def _load_cache(playlist_id: str) -> list | None:
    """Return the cached track list, or None (refetch) if the file is missing, corrupt or not a list."""
    path = _cache_path(playlist_id)
    if not os.path.exists(path):
        return None
    logger.info(f"Loading from cache: {path}")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        logger.warning(f"Cache unreadable, refetching: {path}")
        return None
    if not isinstance(data, list):
        logger.warning(f"Cache is not a list, refetching: {path}")
        return None
    return data


def _save_cache(playlist_id: str, tracks: list):
    path = _cache_path(playlist_id)
    atomic_write_json(path, tracks, indent=2)
    logger.info(f"Cached {len(tracks)} tracks to {path}")


def build_search_url(artist: str, title: str) -> str:
    """Spotify search link for "artist title". safe="" escapes a slash or ampersand."""
    from urllib.parse import quote
    return "https://open.spotify.com/search/" + quote(f"{artist} {title}", safe="")


def format_track_lines(tracks: list[tuple[str, str]]) -> list[str]:
    """Return "artist - title" lines sorted by primary artist, then title."""
    ordered = sorted(tracks, key=lambda t: (t[0].split(' & ')[0].strip().lower(), t[1].lower()))
    return [f"{artist} - {title}" for artist, title in ordered]


def main():
    _setup_logging()
    raw = input("\nEnter Spotify playlist URL: ").strip()
    if not raw:
        print("No input provided.")
        sys.exit(1)

    try:
        playlist_id = extract_playlist_id(raw)
    except ValueError:
        print("Not a Spotify playlist URL, spotify:playlist: URI or ID (letters and digits only).")
        sys.exit(1)
    logger.info(f"Playlist ID: {playlist_id}")
    logger.info(f"Log: {LOG_FILE}")

    tracks = _load_cache(playlist_id)
    if tracks:
        logger.info(f"Using cached {len(tracks)} tracks")
    else:
        config = load_config(CONFIG_PATH)
        if not config:
            logger.error(f"Config not found at {CONFIG_PATH}")
            sys.exit(1)

        client = RealSpotifyClient(config)
        # strict: a partial read raises here, so the partial list is never cached and served later.
        tracks = client.get_playlist_tracks(playlist_id, strict=True)
        if not tracks:
            logger.error("No tracks found")
            sys.exit(1)
        _save_cache(playlist_id, tracks)

    for line in format_track_lines(tracks):
        print(line)
    logger.info(f"Printed {len(tracks)} tracks.")


if __name__ == "__main__":
    main()

"""Cached exact-track lookup: one artist+title in, a Spotify track link out (or None).

Only the top candidate counts, and only when the client rates it exact or high. That is the
rule the sync uses (main.py takes matches[0] and adds it only for exact/high). A hit and a miss
are both cached in a JSON file, so a repeated pair makes no client call. Cached misses expire
after MISS_TTL_DAYS. A client error (rate limit, search budget, network) propagates and caches nothing.
"""
import json
import os
from datetime import datetime, timedelta, timezone

from spotify_tools.atomic_io import atomic_write_json
from spotify_tools.paths import REPO_ROOT
from spotify_tools.spotify_interface import track_url

DEFAULT_CACHE_PATH = os.path.join(REPO_ROOT, "data", "track_lookup_cache.json")
MISS_TTL_DAYS = 30
ACCEPTED_CONFIDENCE = ("exact", "high")
_CACHE_VERSION = 1


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _key(artist: str, title: str) -> str:
    """Case and spacing insensitive: "  The  BAND " and "the band" share one entry."""
    def fold(s: str) -> str:
        return " ".join(s.split()).casefold()
    return f"{fold(artist)}|{fold(title)}"


def _read_entries(cache_path: str) -> dict:
    """The cache's entries dict. A missing, unreadable or corrupt file counts as empty."""
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    entries = data.get("entries") if isinstance(data, dict) else None
    return entries if isinstance(entries, dict) else {}


def _fresh(entry, now: datetime) -> bool:
    """A hit never expires. A miss is fresh for MISS_TTL_DAYS. A malformed entry is treated as absent."""
    if not isinstance(entry, dict):
        return False
    try:
        checked = datetime.fromisoformat(entry["checked"])
    except (KeyError, TypeError, ValueError):
        return False
    if entry.get("id"):
        return True
    return now - checked < timedelta(days=MISS_TTL_DAYS)


def lookup_track(client, artist: str, title: str, cache_path: str = DEFAULT_CACHE_PATH):
    """Return {"id": ..., "url": ...} for an exact/high match, or None. Hits and misses are cached in cache_path."""
    now = _utc_now()
    entries = _read_entries(cache_path)
    key = _key(artist, title)
    entry = entries.get(key)
    if _fresh(entry, now):
        spotify_id = entry.get("id")
        return {"id": spotify_id, "url": track_url(spotify_id)} if spotify_id else None

    track = {
        "primary_artist": artist,
        "all_artists": [artist],
        "title": title,
        "album": "",
        "duration_ms": 0,
    }
    matches = client.search_track(track)  # errors propagate before anything is written
    best = matches[0] if matches else None
    spotify_id = best["spotify_id"] if best and best.get("confidence") in ACCEPTED_CONFIDENCE else None

    entries[key] = {"id": spotify_id, "checked": now.isoformat()}
    atomic_write_json(cache_path, {"version": _CACHE_VERSION, "entries": entries}, indent=2)
    return {"id": spotify_id, "url": track_url(spotify_id)} if spotify_id else None

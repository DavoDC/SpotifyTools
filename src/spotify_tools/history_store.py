"""Safe persistent history system with atomic writes and corruption recovery.

History format (v2):
{
    "version": 2,
    "tracks": {
        "Artist|Title": {
            "state": "added" | "unmatched" | "custom" | "exhausted",
            "display": "Artist - Title",
            "spotify_uri": "spotify:track:xxx" | null,
            "spotify_id": "xxx" | null,
            "match_confidence": "exact" | "high" | null,
            "search_attempts": 1,
            "first_seen": "ISO timestamp",
            "last_updated": "ISO timestamp",
            "source_file": "filename.xml" | null
        }
    }
}
"""

import json
import logging
import os
import shutil
from datetime import datetime

from spotify_tools import matcher
from spotify_tools.spotify_interface import track_id_from_uri

CURRENT_VERSION = 2
CORRUPT_COPY_CAP = 10
REBUILD_PROBLEM = "the history was rebuilt after damage and has not covered the whole library yet"


def _is_versionless_v2(data: dict) -> bool:
    """True when a file without "version" is v2 missing its key.

    v2 "tracks" is a dict holding at least one entry dict (or nothing at all). A v1 entry is a flat dict
    of string fields, so a v1 track literally keyed "tracks" (its value holds no dicts) still reads as v1.
    Known gap: an empty "tracks": {} counts as v2, so a v1 file with one track keyed "tracks" set to {}
    is not migrated.
    """
    tracks = data.get("tracks")
    if not isinstance(tracks, dict):
        return False
    return not tracks or any(isinstance(v, dict) for v in tracks.values())


def _drop_non_dict_entries(tracks: dict) -> dict:
    """Keep only dict entries. Readers call .get() on each track, so a null or stray scalar would crash them."""
    kept = {k: v for k, v in tracks.items() if isinstance(v, dict)}
    dropped = len(tracks) - len(kept)
    if dropped:
        logging.warning(f"History: dropped {dropped} non-dict track entries")
    return kept


class HistoryStore:
    """Thread-safe history manager with atomic writes and backup recovery."""

    def __init__(self, path: str):
        self.path = path
        self._backup_path = path + ".bak"
        self._temp_path = path + ".tmp"

    def load(self, problems: list[str] | None = None) -> dict:
        """Load history with fallback to backup on corruption.

        Pass a list as problems to learn when the result is empty only because history files exist but
        cannot be read (partial input). A true first run (no history or backup file) reports nothing.
        An unreadable primary file raises OSError instead of being treated as damaged, so save() never overwrites it.
        """
        data = self._try_load(self.path, strict=True)
        damaged = False
        if data is None:
            if os.path.exists(self.path):
                self._keep_damaged_copy()
            data = self._try_load(self._backup_path)
            if data is not None:
                logging.warning("Primary history corrupt/missing, loaded backup")
                damaged = True
                if problems is not None:
                    problems.append("history.json was missing or damaged, so the history was loaded from its backup")
            else:
                if os.path.exists(self.path) or os.path.exists(self._backup_path):
                    if problems is not None:
                        problems.append("history.json and its backup could not be read, so the history is empty")
                    return self._flag_rebuilding({"version": CURRENT_VERSION, "tracks": {}}, problems)
                logging.info("No history found, starting fresh")
                return {"version": CURRENT_VERSION, "tracks": {}}

        # Versionless: either v2 missing its key (keep every top-level key) or v1 (migrate).
        if "version" not in data:
            if _is_versionless_v2(data):
                data = {"version": CURRENT_VERSION, **data, "tracks": _drop_non_dict_entries(data["tracks"])}
            else:
                data = self._migrate_v1(data)
        elif isinstance(data.get("tracks"), dict):
            data = {**data, "tracks": _drop_non_dict_entries(data["tracks"])}

        if damaged:
            data = self._flag_rebuilding(data, None)
        return self._flag_rebuilding(data, problems) if data.get("rebuilding") else data

    @staticmethod
    def _flag_rebuilding(data: dict, problems: list[str] | None) -> dict:
        """Mark data as rebuilt after damage (removals stay off until a run covers the library). Adds one problem sentence."""
        data = {**data, "rebuilding": True}
        if problems is not None:
            problems.append(REBUILD_PROBLEM)
        return data

    def save(self, history: dict):
        """Atomic save: write to temp, validate, rename."""
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)

        # Write to temp file
        raw = json.dumps(history, indent=2, ensure_ascii=False)

        # Validate JSON is well-formed before writing
        json.loads(raw)

        with open(self._temp_path, "w", encoding="utf-8") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())

        # Atomic rename
        os.replace(self._temp_path, self.path)

    def create_backup(self):
        """Copy current history to .bak before a run. Call once at start."""
        if os.path.exists(self.path) and self._try_load(self.path) is not None:
            shutil.copy2(self.path, self._backup_path)
            logging.info(f"History backup created: {self._backup_path}")

    def get(self, key: str) -> dict | None:
        """Get a single track entry. Convenience for reconciler."""
        # Note: caller should load() once and work with the dict directly.
        # This is for one-off lookups only.
        raise NotImplementedError("Use load() and access tracks dict directly")

    def set_track(self, history: dict, key: str, *,
                  state: str,
                  display: str,
                  spotify_uri: str | None = None,
                  match_confidence: str | None = None,
                  source_file: str | None = None):
        """Update or create a track entry with proper field management."""
        tracks = history.setdefault("tracks", {})
        now = datetime.now().isoformat()

        existing = tracks.get(key, {})
        prev_attempts = existing.get("search_attempts", 0)

        spotify_id = None
        if spotify_uri:
            spotify_id = track_id_from_uri(spotify_uri)

        tracks[key] = {
            "state": state,
            "display": display,
            "spotify_uri": spotify_uri,
            "spotify_id": spotify_id,
            "match_confidence": match_confidence,
            "search_attempts": prev_attempts + (1 if state in ("unmatched", "added", "exhausted") else 0),
            "first_seen": existing.get("first_seen", now),
            "last_updated": now,
            "source_file": source_file or existing.get("source_file"),
        }

    def _try_load(self, path: str, strict: bool = False) -> dict | None:
        """Try to load and parse JSON from path. Returns None on failure.

        With strict=True an OSError from open or read is re-raised instead of returning None.
        """
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                logging.warning(f"History file is not a dict: {path}")
                return None
            if not data:
                logging.warning(f"History file is an empty object: {path}")
                return None
            if "version" in data and not isinstance(data.get("tracks"), dict):
                logging.warning(f"History file has no tracks object: {path}")
                return None
            return data
        except OSError as e:
            if strict:
                raise
            logging.warning(f"Failed to load {path}: {e}")
            return None
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            logging.warning(f"Failed to load {path}: {e}")
            return None

    def _keep_damaged_copy(self):
        """Keep each distinct unreadable history.json as .corrupt, .corrupt.1, ... (capped at 10 copies).

        Identical damage that is already kept is skipped. Existing copies are never overwritten.
        """
        try:
            with open(self.path, "rb") as f:
                damaged = f.read()
            names = [self.path + ".corrupt"] + [f"{self.path}.corrupt.{n}" for n in range(1, CORRUPT_COPY_CAP)]
            for name in names:
                if not os.path.exists(name):
                    shutil.copy2(self.path, name)
                    logging.warning(f"Damaged history kept at {name}")
                    return
                with open(name, "rb") as f:
                    if f.read() == damaged:
                        return
            logging.warning(f"Damaged history not kept: {CORRUPT_COPY_CAP} copies already exist")
        except OSError as e:
            logging.warning(f"Could not keep a copy of damaged history: {e}")

    def _migrate_v1(self, old_data: dict) -> dict:
        """Migrate v1 flat format to v2 nested format.

        v1: {"Artist|Title": {"state": ..., "track": ..., "spotify_uri": ..., "decided_at": ...}}
        v2: {"version": 2, "tracks": {"Artist|Title": {full schema}}}
        """
        logging.info(f"Migrating history from v1 to v2 ({len(old_data)} entries)")
        tracks = {}

        for key, entry in old_data.items():
            if not isinstance(entry, dict):
                continue

            decided_at = entry.get("decided_at", datetime.now().isoformat())
            spotify_uri = entry.get("spotify_uri")
            spotify_id = track_id_from_uri(spotify_uri)
            state = entry.get("state", "unmatched")

            tracks[key] = {
                "state": state,
                "display": entry.get("track", key.replace("|", " - ")),
                "spotify_uri": spotify_uri,
                "spotify_id": spotify_id,
                "match_confidence": None,  # unknown for migrated entries
                "search_attempts": 1,
                "first_seen": decided_at,
                "last_updated": decided_at,
                "source_file": None,
            }

        migrated = {"version": CURRENT_VERSION, "tracks": tracks}
        logging.info(f"Migration complete: {len(tracks)} tracks migrated")
        return migrated


# Lazily built content_key index for lookup(). One slot: the tracks dict it was built from (held by
# reference, so identity can be trusted) and its length. Keys only change by insertion or deletion,
# so a length change triggers a rebuild; entry fields (spotify_id) are read live from the dict.
_index_slot = {"tracks": None, "size": -1, "index": {}}


def _tracks_of(history) -> dict:
    """Accept the full v2 dict or its "tracks" dict."""
    if not isinstance(history, dict):
        return {}
    inner = history.get("tracks")
    return inner if isinstance(inner, dict) else history


def _content_index(tracks: dict) -> dict:
    """content_key -> list of history keys sharing it. Rebuilt only when the dict object or its size changes."""
    slot = _index_slot
    if slot["tracks"] is not tracks or slot["size"] != len(tracks):
        index: dict = {}
        for key in tracks:
            artist, sep, title = key.partition("|")
            if sep:
                index.setdefault(matcher.content_key(artist, title), []).append(key)
        slot.update(tracks=tracks, size=len(tracks), index=index)
    return slot["index"]


def lookup(history, artist: str, title: str) -> dict:
    """Find a track's history state and Spotify ids.

    Tries "primary_artist|title", then "artist|title", then a content_key match on the stored keys.
    Among content_key matches, an entry with a spotify_id wins. A miss returns all None.
    Returns {"state", "spotify_id", "spotify_uri"}.
    """
    tracks = _tracks_of(history)
    entry = None
    for key in (f"{artist}|{title}", f"{matcher.primary_artist(artist)}|{title}"):
        if isinstance(tracks.get(key), dict):
            entry = tracks[key]
            break
    if entry is None:
        candidates = [k for k in _content_index(tracks).get(matcher.content_key(artist, title), [])
                      if isinstance(tracks.get(k), dict)]
        matched = [k for k in candidates if tracks[k].get("spotify_id")]
        pick = (matched or candidates)[:1]
        if pick:
            entry = tracks[pick[0]]
    if entry is None:
        return {"state": None, "spotify_id": None, "spotify_uri": None}
    return {
        "state": entry.get("state"),
        "spotify_id": entry.get("spotify_id"),
        "spotify_uri": entry.get("spotify_uri"),
    }

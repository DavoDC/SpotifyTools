"""Real Spotify API client - all network access isolated here.

Implements SpotifyInterface using spotipy. No other module may call spotipy directly.
Handles retries, rate limits, pagination, response format variations, batch splitting.
"""

import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import date, datetime

import requests
import spotipy
from spotipy.oauth2 import SpotifyOAuth

from spotify_tools.spotify_interface import SpotifyInterface, AddResult, RemoveResult, track_url
from spotify_tools.matcher import clean_title, clean_artist, score_match, order_candidates, search_query
from spotify_tools.paths import REPO_ROOT
from spotify_tools.search_budget import (
    BudgetUnreadable, CallBudget, CALL_LEDGER_PATH, SearchBudget, SearchBudgetExhausted, SEARCH_LEDGER_PATH,
    CAP_STATE_PATH,
)

SCOPES = (
    "playlist-modify-public playlist-modify-private playlist-read-private "
    "playlist-read-collaborative user-library-read user-library-modify"
)

CACHE_PATH = os.path.join(REPO_ROOT, "data", ".cache")

MAX_RETRY = 5
BATCH_SIZE = 100
LIKED_BATCH_SIZE = 50  # Spotify's /me/tracks endpoints cap at 50 per call
QUERY_PAUSE_S = 0.5       # extra pause after each query inside the client; the per-track pace is main.SEARCH_DELAY_S
SKIP_KNOWN_NONE_BROAD_ENV = "SPOTIFY_SKIP_KNOWN_NONE_BROAD"  # opt-in, default OFF
BROAD_NONE_EXPIRY_DAYS = 30  # a recorded broad miss is retried once it is this old


def _skip_known_none_broad() -> bool:
    return os.environ.get(SKIP_KNOWN_NONE_BROAD_ENV) == "1"


def _broad_none_fresh(track: dict, today: date | None = None) -> bool:
    """True only when the recorded broad miss has a parsable date under BROAD_NONE_EXPIRY_DAYS old."""
    recorded = track.get("broad_none_date")
    if not isinstance(recorded, str):
        return False
    try:
        when = date.fromisoformat(recorded)
    except ValueError:
        return False
    return ((today or date.today()) - when).days < BROAD_NONE_EXPIRY_DAYS


def _search_items(results: dict) -> list[dict]:
    """Search hits with null entries dropped: Spotify can return a null in place of a track."""
    return [i for i in (results.get("tracks") or {}).get("items") or [] if i]


def _with_artist_names(item: dict) -> dict:
    """Copy of a search hit whose artists are all dicts with a name (default "") and no null entries."""
    artists = [{**a, "name": a.get("name") or ""} for a in item.get("artists") or [] if a]
    return {**item, "artists": artists}


def _get_track_obj(item: dict) -> dict | None:
    """Extract track object from playlist item, handling both API formats.

    Current (2026): item["item"] = track object
    Old format: item["track"] = track object
    """
    return item.get("item") or item.get("track")


def _detail_row(track: dict) -> dict:
    """Build the row for one track.

    Keys: artist, title, album, year, duration_ms, then id, uri, url, isrc,
    popularity, explicit, album_id, artist_ids, preview_url. The extra keys
    arrive on the same playlist/liked page, so keeping them costs no API call;
    url falls back to the built open.spotify.com link when external_urls is absent.

    Shared by get_playlist_tracks_detailed and get_liked_tracks_detailed so the
    two sources stay byte-identical in shape - a consumer feeds
    either into the same table, so a drift between them would be a silent bug.
    Every field is defaulted: Spotify omits fields on partial responses.
    """
    artists = track.get("artists", [])
    album = track.get("album") or {}
    release_date = album.get("release_date", "")
    track_id = track.get("id") or ""
    url = ((track.get("external_urls") or {}).get("spotify")) or track_url(track_id)
    return {
        "artist": " & ".join(a["name"] for a in artists) if artists else "Unknown",
        "title": track.get("name", "Unknown"),
        "album": album.get("name", ""),
        "year": release_date[:4] if release_date else "",
        "duration_ms": track.get("duration_ms", 0),
        "id": track_id,
        "uri": track.get("uri") or "",
        "url": url,
        "isrc": (track.get("external_ids") or {}).get("isrc", ""),
        "popularity": track.get("popularity", 0),
        "explicit": bool(track.get("explicit", False)),
        "album_id": album.get("id") or "",
        "artist_ids": [a.get("id") for a in artists if a and a.get("id")],
        "preview_url": track.get("preview_url") or "",
    }


ABORT_RETRY_AFTER_S = 120   # a Retry-After this long is a block, not a burst: stop the run
ABORT_CONSECUTIVE_429 = 5   # this many 429s in a row with no success in between: stop the run
ABORT_CONSECUTIVE_429_COLD = 2  # same, but only until one call of this kind has succeeded in this process (cold start)
BLOCK_LEDGER_PATH = os.path.join(REPO_ROOT, "data", "block_ledger.jsonl")
_consecutive_429 = 0
_any_success = False        # True once any _retry_call succeeded in this process
_search_success = False     # True once a search call succeeded; searches use the warm limit only after this
_unblock_streak = 0         # RATE-7: consecutive search successes since the last 429; two in a row write unblock after a block
_search_budget: SearchBudget | None = None  # lazy default; tests replace it
_call_budget_store: CallBudget | None = None  # RATE-6: every non-search attempt; lazy default, tests replace it


class RateLimitAbort(RuntimeError):
    """Spotify is throttling hard enough that continuing only extends the block. The caller must stop calling the API."""


@dataclass
class BlockedAddResult(AddResult):
    """An add cut short by a rate-limit block. abort is the reason; the caller must make no further API calls."""
    abort: str = ""


@dataclass
class BlockedRemoveResult(RemoveResult):
    """A removal cut short by a rate-limit block. abort is the reason; the caller must make no further API calls."""
    abort: str = ""


def _budget() -> SearchBudget:
    global _search_budget
    if _search_budget is None:
        _search_budget = SearchBudget(SEARCH_LEDGER_PATH, cap_state_path=CAP_STATE_PATH)
    return _search_budget


def _call_budget() -> CallBudget:
    global _call_budget_store
    if _call_budget_store is None:
        _call_budget_store = CallBudget(CALL_LEDGER_PATH)
    return _call_budget_store


def _ledger_append(event: str, reason: str | None = None, path: str | None = None) -> None:
    """Append one event line to the block ledger. Never raises."""
    target = path or BLOCK_LEDGER_PATH
    row = {"event": event, "at": datetime.now().isoformat(timespec="seconds")}
    if reason is not None:
        row["reason"] = reason
    try:
        os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except (OSError, TypeError, ValueError) as e:
        logging.warning(f"Could not write block ledger {target}: {e}")


def _last_block_event(path: str | None = None) -> str | None:
    """The event of the last ledger line, or None when the ledger is missing, empty or unreadable."""
    target = path or BLOCK_LEDGER_PATH
    try:
        with open(target, "r", encoding="utf-8") as fh:
            lines = [line for line in fh if line.strip()]
        if not lines:
            return None
        return json.loads(lines[-1]).get("event")
    except (OSError, ValueError, AttributeError):
        return None


def _retry_call(sp, method_name: str, *args, retry_transient: bool = True, **kwargs):
    """Generic retry wrapper for any Spotify API call. Raises RateLimitAbort on a long Retry-After or repeated 429s.

    Every attempt reserves a budget slot first: searches in the rolling search budget (hourly and daily),
    other calls in the call budget (RATE-6, hourly). An attempt over budget raises SearchBudgetExhausted
    with no API call. A reserved slot stays counted whether the request succeeds or fails.

    retry_transient=False re-raises a 500/502/503/504 or a timeout at once. Use it for a write whose
    request may already have been applied, so a re-send cannot apply it twice. A 429 is still retried.
    """
    global _consecutive_429, _any_success, _search_success, _unblock_streak
    import requests.exceptions as req_exc
    func = getattr(sp, method_name)
    is_search = method_name == "search"
    budget = _budget() if is_search else _call_budget()
    for attempt in range(MAX_RETRY):
        if not budget.reserve():
            if budget.unreadable_reason is not None:
                raise BudgetUnreadable(budget.unreadable_reason)  # an unreadable ledger is an error, not a used-up budget
            if is_search:
                raise SearchBudgetExhausted("Search budget used up (hourly or daily cap); no search was sent.")
            raise SearchBudgetExhausted("Call budget used up (hourly cap); no request was sent.")
        try:
            result = func(*args, **kwargs)
            logging.debug(f"[API] {method_name} ok (attempt {attempt + 1}) kwargs_keys={list(kwargs.keys())}")
            _consecutive_429 = 0
            _any_success = True
            if is_search:
                _search_success = True
                _unblock_streak += 1
                if _last_block_event() == "block" and _unblock_streak >= 2:
                    _ledger_append("unblock")
            return result
        except spotipy.exceptions.SpotifyException as e:
            if e.http_status == 429:
                _consecutive_429 += 1
                _unblock_streak = 0
                header = e.headers.get("Retry-After") if hasattr(e, "headers") and e.headers else None
                try:
                    retry_after = int(header) if header is not None else 10
                except (TypeError, ValueError):
                    retry_after = 10
                warm = _search_success if is_search else _any_success
                limit = ABORT_CONSECUTIVE_429 if warm else ABORT_CONSECUTIVE_429_COLD
                if retry_after > ABORT_RETRY_AFTER_S or _consecutive_429 >= limit:
                    logging.error(f"Rate limit abort on {method_name}: Retry-After={header!r}, {_consecutive_429} 429s in a row")
                    reason = (f"Spotify rate limit: Retry-After={header if header is not None else 'not sent'}, "
                              f"{_consecutive_429} 429s in a row. Stopped to avoid extending the block.")
                    if _last_block_event() != "block":  # a probe abort during an ongoing block does not halve again
                        _budget().on_block()
                    _ledger_append("block", reason=reason)
                    raise RateLimitAbort(reason) from e
                # Every 429 waits, the final attempt too, for the whole Retry-After window plus one second: the
                # caller must not send its next call inside the window. A Retry-After over ABORT_RETRY_AFTER_S aborts above.
                wait = retry_after + 1
                logging.warning(f"Rate limited on {method_name} (429), sleeping {wait}s (Retry-After={header if header is not None else 'not sent, assumed 10'}s)")
                time.sleep(wait)
            elif e.http_status in (500, 502, 503, 504):
                if not retry_transient:
                    raise
                wait = 2 ** attempt
                if attempt + 1 == MAX_RETRY:
                    logging.warning(f"Server error {e.http_status} on {method_name} on the final attempt {MAX_RETRY}/{MAX_RETRY}, giving up")
                else:
                    logging.warning(f"Server error {e.http_status} on {method_name}, retry {attempt + 1}/{MAX_RETRY} in {wait}s")
                    time.sleep(wait)
            else:
                raise
        except req_exc.Timeout:
            if not retry_transient:
                raise
            wait = 5 * (attempt + 1)
            if attempt + 1 == MAX_RETRY:
                logging.warning(f"Timeout on {method_name} on the final attempt {MAX_RETRY}/{MAX_RETRY}, giving up")
            else:
                logging.warning(f"Timeout on {method_name}, retry {attempt + 1}/{MAX_RETRY} in {wait}s")
                time.sleep(wait)
    raise RuntimeError(f"{method_name} failed after {MAX_RETRY} attempts")


class RealSpotifyClient(SpotifyInterface):
    """Production Spotify client wrapping spotipy."""

    def __init__(self, config: dict):
        os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
        auth = SpotifyOAuth(
            client_id=config["spotify_client_id"],
            client_secret=config["spotify_client_secret"],
            redirect_uri=config["spotify_redirect_uri"],
            scope=SCOPES,
            cache_path=CACHE_PATH,
            open_browser=True,
        )
        # Pass our own requests.Session: spotipy mounts its urllib3 Retry adapter only on the
        # session it builds itself, so a supplied session gets no hidden retries. Without this,
        # urllib3 re-sent 429/5xx and surfaced RetryError as SpotifyException(429) with no headers,
        # so Retry-After was lost and writes were re-sent.
        # _retry_call handles all retries (429, 5xx, timeout) with a 30s cap.
        self._sp = spotipy.Spotify(
            auth_manager=auth,
            requests_timeout=15,
            requests_session=requests.Session(),
        )

    def current_user(self) -> dict:
        return _retry_call(self._sp, "current_user")

    def search_track(self, track: dict) -> list[dict]:
        raw_artist = track["primary_artist"]
        raw_title = track["title"]
        artist = clean_artist(raw_artist)
        title = clean_title(raw_title)

        label = f"{raw_artist} - {raw_title}"
        if artist != raw_artist or title != raw_title:
            logging.debug(f"[SEARCH] {label} -> cleaned to: {artist} - {title}")

        # Strict search first
        query = search_query(raw_artist, raw_title)
        logging.debug(f"[SEARCH] query={query}")
        results = _retry_call(self._sp, "search", q=query, type="track", limit=5)
        items = _search_items(results)
        logging.debug(f"[SEARCH] strict: {len(items)} results")

        time.sleep(QUERY_PAUSE_S)
        used_fallback = False
        if not items:
            # Broad fallback
            query = search_query(raw_artist, raw_title, strict=False)
            if _skip_known_none_broad() and track.get("broad_none_query") == query and _broad_none_fresh(track):
                logging.debug("[SEARCH] fallback skipped, same broad query found nothing before")
            else:
                logging.debug(f"[SEARCH] fallback query={query}")
                results = _retry_call(self._sp, "search", q=query, type="track", limit=5)
                items = _search_items(results)
                used_fallback = True
                logging.debug(f"[SEARCH] fallback: {len(items)} results")
                time.sleep(QUERY_PAUSE_S)
                if not items:
                    track["broad_none_query"] = query
                    track["broad_none_date"] = date.today().isoformat()
                else:
                    track.pop("broad_none_query", None)
                    track.pop("broad_none_date", None)

        if not items:
            logging.debug(f"[SEARCH] ZERO results for {label} (tried strict + fallback)")

        if track.get("versioned"):
            # The query above names only the primary artist, so every version of the song looks alike.
            # One more query with all the artists lets the remix (or the original) show up in the candidates.
            names = track.get("all_artists") or [raw_artist]
            query = f'{title} {" ".join(names)}'
            logging.debug(f"[SEARCH] version query={query}")
            results = _retry_call(self._sp, "search", q=query, type="track", limit=10)
            seen = {item["uri"] for item in items}
            items = items + [i for i in _search_items(results) if i["uri"] not in seen]
            time.sleep(QUERY_PAUSE_S)

        scored = []
        for item in map(_with_artist_names, items):
            confidence = score_match(track, item)
            r_artist = item["artists"][0]["name"] if item.get("artists") else ""
            r_title = item.get("name", "")
            r_album = (item.get("album") or {}).get("name", "")
            scored.append({
                "spotify_id": item["id"],
                "name": r_title,
                "artist": r_artist,
                "album": r_album,
                "confidence": confidence,
                "uri": item["uri"],
                "artists": [a["name"] for a in item.get("artists") or []],
            })
            logging.debug(f"[MATCH] {confidence.upper():>5} | {r_artist} - {r_title} ({r_album}) | uri={item['uri']}")

        scored = order_candidates(track, scored)

        best = scored[0] if scored else None
        if best:
            logging.debug(f"[RESULT] {label} -> {best['confidence'].upper()}: {best['artist']} - {best['name']} (fallback={'yes' if used_fallback else 'no'})")
        else:
            logging.debug(f"[RESULT] {label} -> NO MATCH")

        return scored

    def _iter_playlist_pages(self, page, label, strict=False):
        """Yield page, then each following page via 'next', until the walk ends.

        A RateLimitAbort or SearchBudgetExhausted propagates. Any other error ends the walk
        and logs a warning built from label ({page} is the 1-based page that failed to
        advance), or stays silent when label is None. strict=True re-raises that error instead,
        for a caller that would act on the pages it has (a partial set must not look complete).
        """
        page_num = 0
        while page:
            page_num += 1
            yield page
            if not page.get("next"):
                return
            try:
                page = _retry_call(self._sp, "next", page)
            except (RateLimitAbort, SearchBudgetExhausted, BudgetUnreadable):
                raise  # a block or a used-up budget must stop the run, not just end this page walk
            except Exception as e:
                if strict:
                    raise
                if label is not None:
                    logging.warning(f"{label.format(page=page_num)}: {e}")
                return

    def get_playlist_uris(self, playlist_id: str) -> set[str]:
        playlist = _retry_call(self._sp, "playlist", playlist_id)

        page = playlist.get("items") or playlist.get("tracks")
        if page is None:
            logging.warning(f"Playlist response has no items/tracks key. Keys: {list(playlist.keys())}")
            return set()

        api_total = page.get("total", "?")
        logging.info(f"Playlist API: total={api_total}")

        uris = set()
        unplayable = 0
        no_track = 0
        extra = 0
        # strict: get_playlist_uris feeds dedupe and the sync plan, so a partial set must raise, not return.
        for page in self._iter_playlist_pages(page, "Pagination stopped at page {page}", strict=True):
            items = page.get("items") or []
            for item in items:
                track = _get_track_obj(item) if item else None
                if track and track.get("uri"):
                    if track["uri"] in uris:
                        extra += 1
                    uris.add(track["uri"])
                    if track.get("is_playable") is False:
                        unplayable += 1
                else:
                    no_track += 1

        logging.info(f"Read {len(uris)} unique track URIs (API reported total={api_total})")
        items_seen = len(uris) + extra + no_track
        logging.info(
            f"Playlist breakdown: {items_seen} items, {len(uris)} unique tracks, {extra} extra copies, "
            f"{unplayable} unplayable, {no_track} without a track (API total={api_total})"
        )

        if len(uris) == 0 and api_total not in (0, "?", "0"):
            raise RuntimeError(
                f"Playlist API reported {api_total} tracks but 0 URIs were read. "
                "The API response structure may have changed."
            )

        return uris

    def add_tracks(self, playlist_id: str, uris: list[str]) -> AddResult:
        if not uris:
            return AddResult()

        plid = self._sp._get_id("playlist", playlist_id)
        succeeded = []
        failed = []
        abort = None

        for i in range(0, len(uris), BATCH_SIZE):
            batch = uris[i:i + BATCH_SIZE]
            try:
                # retry_transient=False: a 5xx or timeout may still have applied the add, so it is not re-sent.
                _retry_call(self._sp, "_post", f"playlists/{plid}/items", payload={"uris": batch}, retry_transient=False)
                succeeded.extend(batch)
                logging.info(f"Added batch of {len(batch)} tracks")
            except BudgetUnreadable:
                raise  # an unreadable ledger ends the run as an error; never recorded as failed batches
            except (RateLimitAbort, SearchBudgetExhausted) as e:
                # A block or used-up budget: stop sending, mark this and every later batch failed (retried next run).
                failed.extend(uris[i:])
                logging.error(f"Add stopped, {len(uris) - i} tracks left for next run: {e}")
                if isinstance(e, RateLimitAbort):
                    abort = str(e)
                break
            except Exception as e:
                failed.extend(batch)
                logging.error(f"Failed to add batch of {len(batch)} tracks: {e}")

        if abort is not None:
            return BlockedAddResult(succeeded=succeeded, failed=failed, abort=abort)
        return AddResult(succeeded=succeeded, failed=failed)

    def remove_tracks(self, playlist_id: str, uris: list[str]) -> RemoveResult:
        if not uris:
            return RemoveResult()

        plid = self._sp._get_id("playlist", playlist_id)
        removed = 0

        for i in range(0, len(uris), BATCH_SIZE):
            batch = uris[i:i + BATCH_SIZE]
            items_to_delete = [{"uri": uri} for uri in batch]
            try:
                _retry_call(self._sp, "_delete", f"playlists/{plid}/items", payload={"items": items_to_delete})
                removed += len(batch)
                logging.info(f"Removed batch of {len(batch)} tracks")
            except BudgetUnreadable:
                raise
            except Exception as e:
                logging.error(f"Failed to remove batch: {e}")
                if isinstance(e, RateLimitAbort):
                    return BlockedRemoveResult(removed_count=removed, failed=True, abort=str(e))
                return RemoveResult(removed_count=removed, failed=True)

        return RemoveResult(removed_count=removed)

    def find_duplicates(self, playlist_id: str) -> dict[str, int]:
        playlist = _retry_call(self._sp, "playlist", playlist_id)

        page = playlist.get("items") or playlist.get("tracks")
        seen: set[str] = set()
        dupes: dict[str, int] = {}

        # strict: a partial scan would miss duplicates on the unread pages, so a later-page error must raise.
        for page in self._iter_playlist_pages(page, None, strict=True):
            for item in (page.get("items") or []):
                track = _get_track_obj(item) if item else None
                if track and track.get("uri"):
                    uri = track["uri"]
                    if uri in seen:
                        dupes[uri] = dupes.get(uri, 0) + 1
                    else:
                        seen.add(uri)

        return dupes

    def get_liked_track_uris(self) -> set[str]:
        uris: set[str] = set()
        offset = 0
        while True:
            page = _retry_call(self._sp, "current_user_saved_tracks", limit=LIKED_BATCH_SIZE, offset=offset)
            items = page.get("items") or []
            if not items:
                break
            for item in items:
                track = item.get("track")
                if track and track.get("uri"):
                    uris.add(track["uri"])
            if not page.get("next"):
                break
            offset += LIKED_BATCH_SIZE
        logging.info(f"Read {len(uris)} liked track URIs")
        return uris

    def remove_liked_tracks(self, uris: list[str]) -> RemoveResult:
        if not uris:
            return RemoveResult()

        removed = 0
        for i in range(0, len(uris), LIKED_BATCH_SIZE):
            batch = uris[i:i + LIKED_BATCH_SIZE]
            try:
                _retry_call(self._sp, "current_user_saved_tracks_delete", tracks=batch)
                removed += len(batch)
                logging.info(f"Removed batch of {len(batch)} liked tracks")
            except BudgetUnreadable:
                raise
            except Exception as e:
                logging.error(f"Failed to remove liked-tracks batch: {e}")
                if isinstance(e, RateLimitAbort):
                    return BlockedRemoveResult(removed_count=removed, failed=True, abort=str(e))
                return RemoveResult(removed_count=removed, failed=True)

        return RemoveResult(removed_count=removed)

    def get_or_create_playlist(self, name: str) -> str:
        # Preference order: a same-named playlist the current user owns (collaborative or not) wins over
        # everything, across all pages. Otherwise the first collaborative one owned by someone else, or the
        # first same-named item with no owner data (accepted as before). A non-collaborative playlist owned by
        # someone else is never reused. The current user id is fetched at most once, and only once a name matches
        # an item that has owner data.
        user_id = None
        owned = None
        fallback = None
        offset = 0
        done = False
        while not done:
            page = _retry_call(self._sp, "current_user_playlists", limit=50, offset=offset)
            items = page.get("items") or []
            for pl in items:
                if not pl or pl.get("name") != name:  # Spotify can return a null in place of a playlist
                    continue
                owner_id = (pl.get("owner") or {}).get("id")
                if not owner_id:
                    if fallback is None:
                        fallback = pl["id"]
                    continue
                if user_id is None:
                    user_id = _retry_call(self._sp, "current_user")["id"]
                if owner_id == user_id:
                    owned = pl["id"]
                    done = True
                    break
                if pl.get("collaborative"):
                    if fallback is None:
                        fallback = pl["id"]
                else:
                    logging.info(f"Skipping playlist '{name}' ({pl['id']}): owned by another user")
            if done or not page.get("next"):
                break
            offset += 50

        chosen = owned or fallback
        if chosen is not None:
            logging.info(f"Reusing existing playlist '{name}' ({chosen})")
            return chosen

        if user_id is None:
            user_id = _retry_call(self._sp, "current_user")["id"]
        created = _retry_call(self._sp, "user_playlist_create", user_id, name, public=False)
        logging.info(f"Created playlist '{name}' ({created['id']})")
        return created["id"]

    def get_playlist_tracks(self, playlist_id: str, strict: bool = False) -> list[tuple[str, str]]:
        """Return (artist, title) for every track in a playlist.

        strict=True raises when a later page cannot be read, so a partial list is never
        returned as the whole playlist (the open_playlist cache relies on this).
        """
        playlist = _retry_call(self._sp, "playlist", playlist_id)
        page = playlist.get("items") or playlist.get("tracks")
        if page is None:
            logging.warning(f"Playlist {playlist_id}: no items/tracks key in response")
            return []

        tracks = []
        for page in self._iter_playlist_pages(page, "Playlist pagination stopped", strict=strict):
            for item in (page.get("items") or []):
                track = _get_track_obj(item) if item else None
                if not track or not track.get("id"):
                    continue
                artists = track.get("artists", [])
                artist = " & ".join(a["name"] for a in artists) if artists else "Unknown"
                title = track.get("name", "Unknown")
                tracks.append((artist, title))

        logging.info(f"Read {len(tracks)} tracks from playlist {playlist_id}")
        return tracks

    def get_playlist_name(self, playlist_id: str) -> str:
        """Return a playlist's display name. Single lightweight field fetch -
        no track pagination - for labelling playlist-history entries in the caller."""
        playlist = _retry_call(self._sp, "playlist", playlist_id, fields="name")
        return playlist.get("name", "") if playlist else ""

    def get_playlist_tracks_detailed(self, playlist_id: str) -> list[dict]:
        """Return {artist, title, album, year, duration_ms} for every track in a playlist.

        Separate from get_playlist_tracks (which several callers unpack as a
        plain (artist, title) 2-tuple) so this richer shape never breaks them.
        Strict: a later-page error raises, so a partial list is never returned as the whole playlist.
        """
        playlist = _retry_call(self._sp, "playlist", playlist_id)
        page = playlist.get("items") or playlist.get("tracks")
        if page is None:
            logging.warning(f"Playlist {playlist_id}: no items/tracks key in response")
            return []

        tracks = []
        for page in self._iter_playlist_pages(page, "Playlist pagination stopped", strict=True):
            for item in (page.get("items") or []):
                track = _get_track_obj(item) if item else None
                if not track or not track.get("id"):
                    continue
                tracks.append(_detail_row(track))

        logging.info(f"Read {len(tracks)} detailed tracks from playlist {playlist_id}")
        return tracks

    def get_liked_tracks_detailed(self, limit: int | None = None) -> list[dict]:
        """Return {artist, title, album, year, duration_ms} for the user's Liked Songs.

        The Liked Songs counterpart of get_playlist_tracks_detailed, returning
        the identical row shape so a caller can swap sources without changing
        anything downstream. This lets a queue be built straight from Liked
        Songs, skipping the manual "add to an inbox playlist first" hop.

        Spotify returns /me/tracks most-recently-added first; that order is
        preserved, so limit=N gives the N newest likes. limit also stops the
        pagination early rather than reading a whole large library.

        Needs the user-library-read scope, already in SCOPES.
        """
        tracks: list[dict] = []
        offset = 0
        while True:
            page_size = LIKED_BATCH_SIZE
            if limit is not None:
                remaining = limit - len(tracks)
                if remaining <= 0:
                    break
                page_size = min(LIKED_BATCH_SIZE, remaining)

            page = _retry_call(self._sp, "current_user_saved_tracks",
                               limit=page_size, offset=offset)
            items = page.get("items") or []
            if not items:
                break

            for item in items:
                track = item.get("track") if item else None
                if not track or not track.get("id"):
                    continue
                tracks.append(_detail_row(track))
                if limit is not None and len(tracks) >= limit:
                    break

            if limit is not None and len(tracks) >= limit:
                break
            if not page.get("next"):
                break
            offset += page_size

        logging.info(f"Read {len(tracks)} detailed liked tracks")
        return tracks

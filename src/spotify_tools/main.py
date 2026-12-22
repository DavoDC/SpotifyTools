"""SpotifyTools - CLI entrypoint.

Orchestrates the 4-stage playlist sync pipeline:
  Stage 1: Parse XML library
  Stage 2: Connect + reconcile (compute diff)
  Stage 3: Search Spotify for unmatched tracks
  Stage 4: Apply changes (add/remove/report)
"""

import json
import logging
import os
import random
import sys
import time
from datetime import datetime

from spotify_tools.config import load_config, validate_config, resolve_library_path, CONFIG_PATH
from spotify_tools.track_list import load_tracks
from spotify_tools.history_store import HistoryStore
from spotify_tools import matcher
from spotify_tools import run_lock
from spotify_tools.log_filter import SafeLogFilter
from spotify_tools.reconciler import reconcile, MAX_SEARCH_ATTEMPTS
from spotify_tools.report_generator import generate_report
from spotify_tools.spotify_interface import SpotifyInterface
from spotify_tools.spotify_client import RateLimitAbort
from spotify_tools.search_budget import BudgetUnreadable, SearchBudgetExhausted
from spotify_tools.sync_status import write_status, DEFAULT_STATUS_PATH
from spotify_tools.paths import REPO_ROOT

HISTORY_PATH = os.path.join(REPO_ROOT, "data", "history.json")
LOCK_PATH = os.path.join(REPO_ROOT, "data", "run.lock")
LOG_DIR = os.path.join(REPO_ROOT, "data", "logs")
REPORT_DIR = os.path.join(REPO_ROOT, "data", "reports")

ADDED = "added"
UNMATCHED = "unmatched"

SAVE_INTERVAL = 25
FLUSH_INTERVAL = 100
STATUS_PROGRESS_INTERVAL = 10

SEARCH_DELAY_S = 2.0
SEARCH_JITTER_MAX = 0.30  # a search pause runs up to 30 percent longer than SEARCH_DELAY_S, never shorter
_JITTER_RNG = random.Random()
MAX_SEARCHES_PER_RUN = 300  # env SPOTIFY_MAX_SEARCHES overrides; 0 = unlimited
POST_BULK_DELAY_S = 15
BUDGET_NOTE = "Search budget used up, resuming later"  # run summary note when the rolling search budget stops the stage


def _wait_for_exit():
    """Prompt user to press Enter. Handles piped/non-interactive gracefully."""
    try:
        input("\nPress Enter to exit...")
    except EOFError:
        pass


def _pause(prompt: bool):
    """Wait for Enter only when prompting is allowed (--no-prompt turns it off)."""
    if prompt:
        _wait_for_exit()


def _status_file_from_argv(argv: list) -> str | None:
    """Return the status path for `--status-file [PATH]`, or None when the flag is absent."""
    if "--status-file" not in argv:
        return None
    i = argv.index("--status-file")
    if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
        return argv[i + 1]
    return DEFAULT_STATUS_PATH


def _current_log_file() -> str | None:
    for handler in logging.getLogger().handlers:
        if isinstance(handler, logging.FileHandler):
            return handler.baseFilename
    return None


class _StatusReporter:
    """Writes the sync status file when a path is given; does nothing otherwise."""

    def __init__(self, path: str | None, started_at: datetime):
        self.path = path
        self.started_at = started_at.isoformat(timespec="seconds")
        self.stage = ""
        self.done = 0
        self.total = 0
        self._stage_t0 = None

    def _end_stage(self):
        if self.stage and self._stage_t0 is not None:
            logging.info(f"[STAGE] {self.stage} done in {time.monotonic() - self._stage_t0:.1f}s")

    def _write(self, **fields):
        if not self.path:
            return
        try:
            write_status(self.path, started_at=self.started_at,
                         log_file=_current_log_file(), **fields)
        except OSError as e:
            logging.warning(f"Could not write status file {self.path}: {e}")

    def stage_start(self, stage: str, total: int = 0):
        self._end_stage()
        self.stage, self.done, self.total = stage, 0, total
        self._stage_t0 = time.monotonic()
        logging.info(f"[STAGE] {stage} start" + (f" ({total} items)" if total else ""))
        self._write(state="running", stage=stage, done=0, total=total)

    def progress(self, done: int, total: int):
        self.done, self.total = done, total
        self._write(state="running", stage=self.stage, done=done, total=total)

    def finish(self, summary: dict):
        self._end_stage()
        self._write(state="done", stage=self.stage, done=self.done,
                    total=self.total, summary=summary)

    def fail(self, error: str) -> dict:
        self._end_stage()
        self._write(state="error", stage=self.stage, done=self.done,
                    total=self.total, error=error)
        return {"error": error}


def _status_summary(result: dict) -> dict:
    """The returned counts without the history dict and playlist URI set."""
    return {k: v for k, v in result.items() if k not in ("history", "playlist_uris")}


def track_key(track: dict) -> str:
    return track.get("key") or f"{track['primary_artist']}|{track['title']}"


def assign_keys(tracks: list[dict]) -> None:
    """Give library files that share an 'Artist|Title' key their own keys (a remix is not the original).

    Within a shared key the version with the fewest artists, then the lowest artists text and album, keeps the
    plain key so existing history stays valid; every other version gets `key|all artists`, plus `@ album` when
    the artists match too. Files identical in artists and album stay on one key (true duplicates). The result
    does not depend on library order.
    """
    groups: dict[str, list[dict]] = {}
    for t in tracks:
        groups.setdefault(f"{t['primary_artist']}|{t['title']}", []).append(t)
    for base, group in groups.items():
        versions: dict[tuple, list[dict]] = {}
        for t in group:
            artists = t.get("all_artists") or [t["primary_artist"]]
            versions.setdefault((tuple(artists), t.get("album") or ""), []).append(t)
        if len(versions) < 2:
            continue
        for t in group:
            t["versioned"] = True  # every version, the plain-key one too: search keeps each on its own Spotify track
        ordered = sorted(versions, key=lambda v: (len(v[0]), "; ".join(v[0]), v[1]))
        same_artists = {}
        for artists, _ in ordered:
            same_artists[artists] = same_artists.get(artists, 0) + 1
        for n, (artists, album) in enumerate(ordered):
            if n == 0:
                continue
            key = f"{base}|{'; '.join(artists)}"
            if same_artists[artists] > 1:
                key += f" @ {album}"
            for t in versions[(artists, album)]:
                t["key"] = key


def pick_match(matches: list[dict], owned: set[str], versioned: bool) -> dict | None:
    """The match to use. A version of a song with several library versions skips a Spotify track another key
    already owns; sharing one is the fallback, never the first pick. Any other track takes the best match."""
    if not matches:
        return None
    if versioned:
        for m in matches:
            if m["confidence"] in ("exact", "high") and m["uri"] not in owned:
                return m
    return matches[0]


def _uri_owners(history: dict) -> dict[str, list[str]]:
    owners: dict[str, list[str]] = {}
    for key, entry in history.get("tracks", {}).items():
        if entry.get("state") == ADDED and entry.get("spotify_uri"):
            owners.setdefault(entry["spotify_uri"], []).append(key)
    return owners


def _note_owner(owners: dict[str, list[str]], uri: str, key: str) -> None:
    """Record that key now holds uri (an ADDED entry written during the run), keeping the owner map current."""
    keys = owners.setdefault(uri, [])
    if key not in keys:
        keys.append(key)


def shared_uri_groups(history: dict) -> list[list[str]]:
    """Groups of history keys that hold one Spotify track (two versions, or two spellings of one song)."""
    return [sorted(keys) for _, keys in sorted(_uri_owners(history).items()) if len(keys) > 1]


def playlist_check(history: dict, playlist_uris: set[str]) -> dict:
    """Compare the history's ADDED tracks with the playlist URIs already read this run (no API calls).

    Keys sharing one URI count as one distinct track. missing_keys are history keys whose URI is not in the
    playlist; unowned_uris are playlist URIs no ADDED key holds. Both lists are sorted."""
    owners = _uri_owners(history)
    missing_keys = sorted(k for uri, keys in owners.items() if uri not in playlist_uris for k in keys)
    unowned_uris = sorted(u for u in playlist_uris if u not in owners)
    return {
        "history_tracks": len(owners),
        "playlist_tracks": len(playlist_uris),
        "missing_keys": missing_keys,
        "unowned_uris": unowned_uris,
    }


def requeue_shared_versions(tracks: list[dict], history: dict) -> int:
    """Reset to unmatched the versions of one song that were matched to the same Spotify track before
    version-aware search existed, so the next search can give each its own. Once per key (history
    "version_checked"), so a song Spotify really has one track for is not searched on every run. Returns the count."""
    checked = set(history.get("version_checked", []))
    versioned_keys = {track_key(t) for t in tracks if t.get("versioned")}
    reset = 0
    for keys in _uri_owners(history).values():
        group = [k for k in keys if k in versioned_keys and k not in checked]
        if len(keys) < 2 or len(group) < 2:
            continue
        for key in group:
            entry = history["tracks"][key]
            entry.update(state=UNMATCHED, spotify_uri=None, spotify_id=None, match_confidence=None)
            reset += 1
            logging.info(f"[VERSIONS] {key} shared a Spotify track with another version, searching again")
    return reset


def requeue_changed_queries(tracks: list[dict], history: dict) -> int:
    """Reset to unmatched, with fresh attempts, the exhausted or unmatched keys whose search query the
    word-boundary cleaning fix changed (an in-word "ft" used to cut "Thrift Shop" to "Thri"), so they are
    searched again with the right query. Once per key (history "query_checked"). Returns the count."""
    checked = history.setdefault("query_checked", [])
    done = set(checked)
    entries = history.get("tracks", {})
    reset = 0
    for t in tracks:
        key = track_key(t)
        entry = entries.get(key)
        if entry is None or key in done or entry.get("state") not in ("exhausted", UNMATCHED):
            continue
        artist, title = t["primary_artist"], t["title"]
        if (matcher.clean_artist(artist) == matcher._legacy_clean_artist(artist)
                and matcher.clean_title(title) == matcher._legacy_clean_title(title)):
            continue
        entry.update(state=UNMATCHED, search_attempts=0, last_updated=datetime.now().isoformat())
        checked.append(key)
        done.add(key)
        reset += 1
        logging.info(f"[QUERY] {key} was searched with a cut query, searching again")
    return reset


class _FileDetailFilter(logging.Filter):
    """Keeps INFO and above plus every [DECISION] and [MATCH] line; drops other DEBUG detail."""
    KEEP = ("[DECISION]", "[MATCH]")

    def filter(self, record):
        return record.levelno >= logging.INFO or record.getMessage().startswith(self.KEEP)


def setup_logging(log_dir: str = LOG_DIR, debug: bool = False):
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log")

    # File handler: DEBUG level. Keeps decisions and matches; everything with --debug.
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    if not debug:
        file_handler.addFilter(_FileDetailFilter())  # drops per-search and per-API DEBUG lines

    # Terminal handler: INFO level - cleaner output, skip per-track search detail
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(logging.INFO)
    stream_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))

    for handler in (file_handler, stream_handler):
        handler.addFilter(SafeLogFilter())  # no bearer token on disk, no multi-KB API dumps
    # Attach directly: basicConfig is a no-op once root has any handler, which left the run log empty.
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    root.addHandler(file_handler)
    root.addHandler(stream_handler)
    for noisy in ("spotipy", "urllib3"):  # their per-request DEBUG lines (request URLs, full response dumps) flooded the run log
        logging.getLogger(noisy).setLevel(logging.INFO)
    return log_file


def _eta(start_time: datetime, done: int, total: int) -> str:
    if done == 0:
        return "..."
    elapsed = (datetime.now() - start_time).total_seconds()
    rate = done / elapsed
    remaining = (total - done) / rate
    m, s = divmod(int(remaining), 60)
    return f"~{m}m {s}s" if m else f"~{s}s"


def search_pause(base: float, rng=None) -> float:
    """Seconds to sleep after one Spotify search: base plus up to SEARCH_JITTER_MAX of base.

    Only ever lengthens: never below base. A base of 0 stays 0 (simulate and tests).
    rng needs a uniform(a, b) method; None uses the module random source.
    """
    if base <= 0:
        return 0
    source = rng if rng is not None else _JITTER_RNG
    return base * (1 + source.uniform(0, SEARCH_JITTER_MAX))


def run_pipeline(client: SpotifyInterface,
                 config: dict,
                 history_store: HistoryStore,
                 history_path: str = HISTORY_PATH,
                 report_dir: str = REPORT_DIR,
                 search_delay: float = SEARCH_DELAY_S,
                 interactive: bool = True,
                 status_path: str | None = None,
                 dry_run: bool = False) -> dict:
    """Run the full sync pipeline. Returns summary dict for testing.

    Args:
        client: SpotifyInterface implementation (real or simulated)
        config: validated config dict
        history_store: HistoryStore instance
        history_path: path to history.json (for periodic saves)
        report_dir: directory for reports
        search_delay: seconds between search calls (0 for tests)
        interactive: if True, shows progress and waits for Enter at end
        status_path: if given, a sync status JSON file is written at stage
            starts, every 10 searches, and at the end (see sync_status.py)
        dry_run: a simulated run; it fails only on an abort, never because every search failed
    """
    status = _StatusReporter(status_path, datetime.now())
    try:
        return _run_pipeline(client, config, history_store, history_path,
                             report_dir, search_delay, interactive, status, dry_run)
    except SearchBudgetExhausted:
        # The call budget ran out outside the search stage (playlist reads or writes): not an error.
        # History is saved by the stages that ran; the run ends done and the next run resumes.
        logging.warning(f"{BUDGET_NOTE} (outside the search stage)")
        summary = {"note": BUDGET_NOTE}
        status.finish(summary)
        return summary
    except Exception as e:
        status.fail(str(e))
        raise


def _max_searches_per_run() -> int:
    """Search cap for one run: SPOTIFY_MAX_SEARCHES when set to a valid number, else the default. 0 = unlimited."""
    raw = os.environ.get("SPOTIFY_MAX_SEARCHES")
    if raw is None:
        return MAX_SEARCHES_PER_RUN
    try:
        value = int(raw)
    except ValueError:
        return MAX_SEARCHES_PER_RUN
    return value if value >= 0 else MAX_SEARCHES_PER_RUN


def _run_pipeline(client: SpotifyInterface,
                  config: dict,
                  history_store: HistoryStore,
                  history_path: str,
                  report_dir: str,
                  search_delay: float,
                  interactive: bool,
                  status: _StatusReporter,
                  dry_run: bool = False) -> dict:
    start = datetime.now()

    # Load history + create backup. sync_problems collects every reason this run's input is partial or
    # a removal did not finish; any entry means no playlist removals are queued this run.
    sync_problems: list[str] = []
    history = history_store.load(sync_problems)
    history_store.create_backup()

    # ── Stage 1: Parse library ───────────────────────────────────────────
    status.stage_start("parse_library")
    print(f"\n[Stage 1/4] Reading local music library...")
    logging.info("Stage 1: Parsing XML library")
    try:
        library_path = resolve_library_path(config)
        problems_before_library = len(sync_problems)
        tracks = load_tracks(library_path, sync_problems)
        library_gap = len(sync_problems) - problems_before_library  # zero only when the whole library was read
    except Exception as e:
        logging.error(f"Failed to parse library: {e}")
        print(f"  ERROR: Could not read the music library: {e}")
        return status.fail(str(e))

    if not tracks:
        print(f"  ERROR: No tracks found at {library_path}")
        return status.fail("no tracks found")

    assign_keys(tracks)
    if requeue_shared_versions(tracks, history) + requeue_changed_queries(tracks, history):
        history_store.save(history)  # the reset must survive a run that stops before it searches
    logging.info(f"  Found {len(tracks)} tracks in library")
    print(f"  Found {len(tracks)} tracks in library")

    # ── Stage 2: Connect + Reconcile ─────────────────────────────────────
    status.stage_start("reconcile")
    print(f"\n[Stage 2/4] Reading playlist & computing sync plan...")
    logging.info("Stage 2: Connecting to Spotify")

    try:
        user = client.current_user()
        logging.info(f"  Authenticated as: {user.get('display_name')}")
        print(f"  Logged in as: {user.get('display_name')} ({user.get('id')})")
    except SearchBudgetExhausted:
        raise  # run_pipeline ends the run as done with a resume note
    except Exception as e:
        logging.error(f"Auth failed: {e}")
        print(f"  ERROR: Could not authenticate: {e}")
        return status.fail(str(e))

    playlist_id = config["spotify_playlist_id"]

    try:
        playlist_uris = client.get_playlist_uris(playlist_id)
        print(f"  Playlist has {len(playlist_uris)} unique tracks")
    except SearchBudgetExhausted:
        raise  # run_pipeline ends the run as done with a resume note
    except Exception as e:
        logging.error(f"Failed to read playlist: {e}")
        print(f"  ERROR: Could not read playlist: {e}")
        return status.fail(str(e))

    # Deduplicate
    dupes = client.find_duplicates(playlist_id)
    if dupes:
        dupe_uris = []
        for uri, count in dupes.items():
            dupe_uris.extend([uri] * count)
        print(f"  Removing {len(dupe_uris)} duplicates...")
        dedupe = client.remove_tracks(playlist_id, dupe_uris)
        abort = getattr(dedupe, "abort", None)
        if abort is not None:
            print(f"  ERROR: Stopped by a rate limit: {abort}")
            return status.fail(abort)  # blocked: no further API call
        if getattr(dedupe, "failed", False):
            print("  WARNING: The duplicate removal failed, so the duplicates were not confirmed removed.")
            sync_problems.append("the duplicate removal did not finish")
        playlist_uris = client.get_playlist_uris(playlist_id)
        # remove_tracks deletes every copy of a URI, so put one copy back for each duplicated track.
        missing = [u for u in dupes if u not in playlist_uris]
        if missing:
            added = client.add_tracks(playlist_id, missing)
            playlist_uris.update(added.succeeded)
            add_abort = getattr(added, "abort", None)
            if add_abort is not None:
                print(f"  ERROR: Stopped by a rate limit: {add_abort}")
                return status.fail(add_abort)  # blocked: no further API call
            if added.failed:
                print("  WARNING: A duplicated track could not be added back to the playlist.")
                sync_problems.append("a duplicated track could not be added back")
        print(f"  Playlist now has {len(playlist_uris)} tracks")

    # Compute reconciliation plan
    plan = reconcile(tracks, history, playlist_uris, track_key)
    if sync_problems:
        print("\n  WARNING: Skipping playlist removals this run, because the input was incomplete:")
        for problem in sync_problems:
            print(f"    - {problem}")
        plan.to_remove = []  # search and add still run

    print(f"\n  Sync plan:")
    print(f"    {plan.skipped_synced:>5}  already in sync")
    print(f"    {len(plan.to_recover):>5}  matched but missing from playlist (will recover)")
    print(f"    {len(plan.to_search):>5}  need searching")
    print(f"    {len(plan.to_remove):>5}  in playlist but not in library (will remove)")
    print(f"    {plan.skipped_custom:>5}  custom/skipped")
    print(f"    {plan.skipped_exhausted:>5}  exhausted (gave up after {MAX_SEARCH_ATTEMPTS} attempts)")

    # Early exit
    if not plan.has_work:
        if history.get("rebuilding") and library_gap == 0 and not plan.to_search and not dry_run:
            history.pop("rebuilding", None)
            history_store.save(history)
        elapsed = int((datetime.now() - start).total_seconds())
        if sync_problems:
            print(f"\n  Nothing to add. Playlist removals were skipped this run, because the input was incomplete. ({elapsed}s)")
            logging.info(f"Nothing to add. Removals skipped, input incomplete. Time={elapsed}s")
        else:
            print(f"\n  Playlist is fully in sync. Nothing to do. ({elapsed}s)")
            logging.info(f"Up to date. Time={elapsed}s")
        result = {
            "library_total": len(tracks),
            "synced": plan.skipped_synced,
            "queued": 0, "searched": 0, "added": 0, "unmatched": 0,
            "recovered": 0, "removed": 0, "errors": 0,
        }
        status.finish(_status_summary(result))
        if interactive:
            _wait_for_exit()
        return result

    # ── Recovery: re-add history-matched tracks missing from playlist ────
    recovered_list = []
    run_error = None  # set (even to "") once the run must fail: a rate-limit block (no further API calls), or every search failed
    if plan.to_recover:
        recovery_uris = [r["uri"] for r in plan.to_recover]
        print(f"\n  Recovering {len(recovery_uris)} missing tracks...")
        result = client.add_tracks(playlist_id, recovery_uris)
        for uri in result.succeeded:
            playlist_uris.add(uri)
        written = set(result.succeeded)
        recovered_list = [r for r in plan.to_recover if r["uri"] in written]
        run_error = getattr(result, "abort", None)
        logging.info(f"  Recovery: {len(result.succeeded)} succeeded, {len(result.failed)} failed")

        if run_error is None and plan.to_search and search_delay > 0:
            print(f"  Waiting {POST_BULK_DELAY_S}s before searching...")
            time.sleep(POST_BULK_DELAY_S)

    # ── Remove tracks not in library ─────────────────────────────────────
    removed_uris = []
    if plan.to_remove and run_error is None:
        print(f"\n  Removing {len(plan.to_remove)} tracks not in library...")
        result = client.remove_tracks(playlist_id, plan.to_remove)
        # remove_tracks deletes in order in batches and stops at the first failed batch, so the
        # removed tracks are exactly the first removed_count of the plan.
        removed_uris = plan.to_remove[:result.removed_count]
        for uri in removed_uris:
            playlist_uris.discard(uri)
        run_error = getattr(result, "abort", None)
        logging.info(f"  Removed {result.removed_count} tracks")

    # ── Stage 3: Search & Match ──────────────────────────────────────────
    n = len(plan.to_search)
    added_count = 0
    unmatched_count = 0
    error_count = 0
    low_confidence = []
    to_add_uris = []
    pending_tracks = {}  # uri -> (key, label, confidence, source_file) - awaiting Spotify confirmation
    history_dirty = False
    followers = {}  # uri -> [(key, label, source_file)] marked added on the strength of another key's queued upload
    budget_note = ""  # set when the rolling search budget ran out; the run still ends done
    search_start = datetime.now()
    max_searches = _max_searches_per_run()
    searches_done = 0
    owners = _uri_owners(history)  # built once per run; _note_owner keeps it current as ADDED entries are written

    def drop_unwritten(uri: str):
        """The queued upload of uri did not happen: every key waiting on it is unmatched and not counted as added."""
        nonlocal added_count
        pk, pl, _, ps = pending_tracks.pop(uri)
        for k, label, source in [(pk, pl, ps)] + followers.pop(uri, []):
            history_store.set_track(history, k, state=UNMATCHED, display=label, source_file=source)
            added_count -= 1
            if k in owners.get(uri, []):
                owners[uri].remove(k)

    if n > 0 and run_error is None:
        status.stage_start("search", total=n)
        print(f"\n[Stage 3/4] Searching Spotify for {n} tracks...")
        logging.info(f"Stage 3: Searching {n} tracks")

        CONF_SYMBOL = {"exact": "+ EXACT", "high": "+ HIGH ", "low": "- LOW  ", "none": "- NOT FOUND"}

        for i, t in enumerate(plan.to_search, 1):
            if max_searches and searches_done >= max_searches:
                logging.info(f"Search cap reached ({searches_done}), resuming next run")
                break  # not an error: the run saves history and finishes as done
            key = track_key(t)
            label = f"{t['primary_artist']} - {t['title']}"

            if interactive:
                print(f"  [{i:>{len(str(n))}}/{n}] {label[:55]:<55}", end="", flush=True)

            searches_done += 1
            known_none = history.get("tracks", {}).get(key, {}).get("broad_none_query")
            if isinstance(known_none, str) and known_none:
                t["broad_none_query"] = known_none  # the client skips this broad query only when opted in
                known_date = history.get("tracks", {}).get(key, {}).get("broad_none_date")
                if isinstance(known_date, str) and known_date:
                    t["broad_none_date"] = known_date
            try:
                matches = client.search_track(t)
            except RateLimitAbort as e:
                logging.error(f"Stopping the search stage at {i}/{n}: {e}")
                run_error = str(e)
                break
            except BudgetUnreadable as e:
                logging.error(f"Stopping the search stage at {i}/{n}: {e}")
                run_error = str(e)  # an unreadable ledger is an error, never the "resume later" note
                break
            except SearchBudgetExhausted:
                logging.warning(f"{BUDGET_NOTE} (stopped at {i}/{n})")
                if interactive:
                    print(f"\n  {BUDGET_NOTE}")
                budget_note = BUDGET_NOTE
                searches_done -= 1  # refused before it was sent, so it is not a search
                break  # like the search cap: not an error, history is saved and the run finishes as done
            except Exception as e:
                logging.warning(f"Search failed for {label}: {e}")
                error_count += 1
                if i % STATUS_PROGRESS_INTERVAL == 0:
                    status.progress(i, n)
                if search_delay > 0:
                    time.sleep(search_pause(search_delay))
                continue

            versioned = bool(t.get("versioned"))
            owned = set()
            if versioned:
                owned = {u for u, keys in owners.items() if any(k != key for k in keys)}
                owned |= {u for u, (pk, *_rest) in pending_tracks.items() if pk != key}
                history.setdefault("version_checked", [])
                if key not in history["version_checked"]:
                    history["version_checked"].append(key)  # searched version-aware once: not queued again
            best = pick_match(matches, owned, versioned)
            if best and versioned and best["uri"] in owned:
                logging.warning(f"[VERSIONS] {label}: Spotify offered only a track another version already holds, sharing it")
            confidence = best["confidence"] if best else "none"
            symbol = CONF_SYMBOL.get(confidence, "?")

            if interactive:
                if confidence in ("exact", "high"):
                    print(f"  {symbol}")
                elif confidence == "low":
                    print(f"  {symbol}  (partial: {best['artist']} - {best['name']})")
                else:
                    print(f"  {symbol}")

            if confidence in ("exact", "high"):
                uri = best["uri"]
                if uri in playlist_uris or uri in pending_tracks:
                    # Already in the playlist, or queued by another key this run (one add only: a second add of
                    # one URI is a playlist duplicate) - mark added immediately
                    history_store.set_track(history, key,
                                            state=ADDED,
                                            display=label,
                                            spotify_uri=uri,
                                            match_confidence=confidence,
                                            source_file=t.get("source_file"))
                    _note_owner(owners, uri, key)
                    if uri not in playlist_uris:
                        followers.setdefault(uri, []).append((key, label, t.get("source_file")))
                    logging.debug(f"[DECISION] {label} -> {confidence.upper()} (already in playlist)")
                else:
                    # Queue for upload - mark added only after Spotify confirms
                    to_add_uris.append(uri)
                    pending_tracks[uri] = (key, label, confidence, t.get("source_file"))
                    logging.debug(f"[DECISION] {label} -> {confidence.upper()} queued for upload ({len(to_add_uris)} pending)")
                added_count += 1
            elif confidence == "low":
                # LOW = not added, saved for review. Check exhaustion.
                existing = history.get("tracks", {}).get(key, {})
                attempts = existing.get("search_attempts", 0) + 1
                state = "exhausted" if attempts >= MAX_SEARCH_ATTEMPTS else UNMATCHED
                history_store.set_track(history, key,
                                        state=state,
                                        display=label,
                                        match_confidence="low",
                                        source_file=t.get("source_file"))
                low_confidence.append({
                    "track": label,
                    "matched": f"{best['artist']} - {best['name']} ({best['album']})",
                    "confidence": "low",
                })
                logging.debug(f"[DECISION] {label} -> LOW ({state}, attempt {attempts}) best={best['artist']} - {best['name']}")
                unmatched_count += 1
            else:
                # no match found - check if should be exhausted
                existing = history.get("tracks", {}).get(key, {})
                attempts = existing.get("search_attempts", 0) + 1
                state = "exhausted" if attempts >= MAX_SEARCH_ATTEMPTS else UNMATCHED
                history_store.set_track(history, key,
                                        state=state,
                                        display=label,
                                        source_file=t.get("source_file"))
                if "broad_none_query" in t:  # set_track rebuilds the entry, so write the field after it
                    history["tracks"][key]["broad_none_query"] = t["broad_none_query"]
                    if "broad_none_date" in t:
                        history["tracks"][key]["broad_none_date"] = t["broad_none_date"]
                logging.debug(f"[DECISION] {label} -> NOT FOUND ({state}, attempt {attempts})")
                unmatched_count += 1

            history_dirty = True
            if i % STATUS_PROGRESS_INTERVAL == 0:
                status.progress(i, n)

            if search_delay > 0:
                time.sleep(search_pause(search_delay))

            # Periodic history save
            if i % SAVE_INTERVAL == 0 and history_dirty:
                history_store.save(history)
                history_dirty = False

            # Periodic playlist flush
            if len(to_add_uris) >= FLUSH_INTERVAL:
                if interactive:
                    print()
                logging.info(f"[FLUSH] Uploading batch of {len(to_add_uris)} URIs to playlist")
                result = client.add_tracks(playlist_id, to_add_uris)
                logging.info(f"[FLUSH] Batch result: {len(result.succeeded)} succeeded, {len(result.failed)} failed")
                for uri in result.succeeded:
                    playlist_uris.add(uri)
                    if uri in pending_tracks:
                        pk, pl, pc, ps = pending_tracks.pop(uri)
                        history_store.set_track(history, pk, state=ADDED,
                                                display=pl, spotify_uri=uri,
                                                match_confidence=pc, source_file=ps)
                        _note_owner(owners, uri, pk)
                for uri in result.failed:
                    if uri in pending_tracks:
                        pl = pending_tracks[uri][1]
                        drop_unwritten(uri)
                        logging.warning(f"Upload failed for {pl}, marked unmatched for retry")
                # Save history AFTER successful playlist write
                history_store.save(history)
                history_dirty = False
                to_add_uris = []

                run_error = getattr(result, "abort", None)
                if run_error is not None:
                    logging.error(f"Stopping the search stage at {i}/{n}: {run_error}")
                    break

                if interactive:
                    eta = _eta(search_start, i, n)
                    print(f"  Progress: {i}/{n} | {added_count} matched | {unmatched_count} unmatched | ETA {eta}")

        if interactive:
            print()

    # ── Stage 4: Final upload & report ───────────────────────────────────
    status.stage_start("finalize")
    print(f"\n[Stage 4/4] Finalizing...")
    logging.info(f"Stage 4: Final upload {len(to_add_uris)} tracks")

    if to_add_uris and run_error is None:
        logging.info(f"[FINAL] Uploading final batch of {len(to_add_uris)} URIs")
        result = client.add_tracks(playlist_id, to_add_uris)
        logging.info(f"[FINAL] Result: {len(result.succeeded)} succeeded, {len(result.failed)} failed")
        for uri in result.succeeded:
            playlist_uris.add(uri)
            if uri in pending_tracks:
                pk, pl, pc, ps = pending_tracks.pop(uri)
                history_store.set_track(history, pk, state=ADDED,
                                        display=pl, spotify_uri=uri,
                                        match_confidence=pc, source_file=ps)
                _note_owner(owners, uri, pk)
                history_dirty = True
        for uri in result.failed:
            if uri in pending_tracks:
                pl = pending_tracks[uri][1]
                drop_unwritten(uri)
                logging.warning(f"Upload failed for {pl}, marked unmatched for retry")
                history_dirty = True
        run_error = getattr(result, "abort", None)

    # A rebuilt history is trusted again only after a run read the whole library and has nothing left to search
    if history.get("rebuilding") and library_gap == 0 and run_error is None and not dry_run \
            and not reconcile(tracks, history, playlist_uris, track_key).to_search:
        history.pop("rebuilding", None)
        history_dirty = True

    # Final history save
    if history_dirty or pending_tracks:
        # Any remaining pending_tracks had no upload result - mark unmatched for safety
        for uri in list(pending_tracks):
            pl = pending_tracks[uri][1]
            drop_unwritten(uri)
            logging.warning(f"Pending track {pl} never confirmed, marked unmatched")
        history_store.save(history)

    shared = shared_uri_groups(history)
    logging.info(f"Keys sharing a Spotify track: {len(shared)}" + "".join(f"\n    {' = '.join(g)}" for g in shared))
    check = playlist_check(history, playlist_uris)
    logging.info(f"Playlist check: history owns {check['history_tracks']} distinct tracks, playlist has {check['playlist_tracks']}, "
                 f"{len(check['missing_keys'])} history keys not in playlist, {len(check['unowned_uris'])} playlist tracks no key owns")
    for key in check["missing_keys"][:10]:
        logging.info(f"    history key not in playlist: {key}")
    for uri in check["unowned_uris"][:10]:
        logging.info(f"    playlist track no key owns: {uri}")

    elapsed = int((datetime.now() - start).total_seconds())

    # Generate report
    report_path = generate_report(
        report_dir=report_dir,
        history=history,
        low_confidence=low_confidence,
        recovered=recovered_list,
        removed_uris=removed_uris,
        total_tracks=len(tracks),
    )

    print(f"\n{'='*60}")
    print(f"  Run complete in {elapsed}s")
    print(f"{'='*60}")
    print(f"  Library total      : {len(tracks)}")
    print(f"  Already in sync    : {plan.skipped_synced}")
    print(f"  Recovered          : {len(recovered_list)}")
    print(f"  Newly matched      : {added_count}")
    print(f"  Unmatched          : {unmatched_count}")
    print(f"  Removed            : {len(removed_uris)}")
    print(f"  Search errors      : {error_count}")
    print(f"  Custom / skipped   : {plan.skipped_custom}")
    print(f"  Exhausted          : {plan.skipped_exhausted}")
    print(f"{'='*60}")
    print(f"\n  Report: {report_path}")
    logging.info(f"Done. Synced={plan.skipped_synced} Recovered={len(recovered_list)} Added={added_count} Unmatched={unmatched_count} Removed={len(removed_uris)} Errors={error_count} Time={elapsed}s")

    result = {
        "library_total": len(tracks),
        "synced": plan.skipped_synced,
        "queued": n,  # the plan size: the denominator of the progress bar
        "searched": searches_done,  # searches actually sent this run
        "added": added_count,
        "unmatched": unmatched_count,
        "recovered": len(recovered_list),
        "removed": len(removed_uris),
        "errors": error_count,
        "report_path": report_path,
        "history": history,
        "playlist_uris": playlist_uris,
    }
    if budget_note:
        result["note"] = budget_note
    if run_error is None and not dry_run and searches_done >= 2 and error_count == searches_done:  # one bad track is not an outage
        run_error = f"every search failed ({error_count} of {searches_done})"
    if run_error is not None:
        result["error"] = run_error  # a failed run: _exit_code turns this into exit 1
        status.fail(run_error)
    else:
        status.finish(_status_summary(result))
    if interactive:
        _wait_for_exit()
    return result


def reset_exhausted_tracks(history: dict) -> int:
    """Reset all exhausted tracks to unmatched so they get retried next run.

    Returns the number of tracks reset.
    """
    now = datetime.now().isoformat()
    count = 0
    for entry in history.get("tracks", {}).values():
        if entry.get("state") == "exhausted":
            entry["state"] = "unmatched"
            entry["search_attempts"] = 0
            entry["last_updated"] = now
            count += 1
    return count


def main():
    # Force UTF-8 output on Windows (cp1252 can't handle music metadata)
    if sys.stdout.encoding != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    log_file = setup_logging(debug="--debug" in sys.argv)
    logging.info("=== SpotifyTools started ===")

    # Parse CLI flags
    simulate = "--simulate" in sys.argv
    reset_exhausted = "--reset-exhausted" in sys.argv
    prompt = "--no-prompt" not in sys.argv
    status_file = _status_file_from_argv(sys.argv)

    try:
        config = load_config(CONFIG_PATH)
    except json.JSONDecodeError as e:
        print(f"\nERROR: Config is not valid JSON at {CONFIG_PATH}: {e}")
        _pause(prompt)
        sys.exit(1)
    if not config:
        print(f"\nERROR: Config not found at {CONFIG_PATH}")
        _pause(prompt)
        sys.exit(1)
    missing = validate_config(config)
    if missing:
        print(f"\nERROR: Config missing keys: {missing}")
        _pause(prompt)
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"  SpotifyTools")
    print(f"  Log: {log_file}")
    if simulate:
        print(f"  Mode: SIMULATION")
    print(f"{'='*60}")

    # A real run takes the single-run lock before anything else: no client, no history reset,
    # and no status write while another run is live. A simulation makes no API call, so it skips the lock.
    if not simulate and not run_lock.acquire(LOCK_PATH):
        print(f"\n  A SpotifyTools run is already active (lock: {LOCK_PATH}).")
        print("  No Spotify call was made and the status file was left alone.")
        logging.error(f"Refused to start: run lock {LOCK_PATH} is held by a live run")
        _pause(prompt)
        return
    try:
        code = _sync(config, simulate, reset_exhausted, prompt, status_file)
    finally:
        if not simulate:
            run_lock.release(LOCK_PATH)
    if code:
        sys.exit(code)


def _exit_code(result) -> int:
    """1 when the run failed (its result carries "error": the status file says error too), else 0."""
    return 1 if isinstance(result, dict) and "error" in result else 0


def _sync(config: dict, simulate: bool, reset_exhausted: bool, prompt: bool, status_file: str | None) -> int:
    """The sync itself, run only once main() holds the run lock (or is simulating). Returns the exit code."""
    if simulate:
        from spotify_tools.spotify_simulator import SimulatedSpotifyClient
        fixture_path = os.path.join(REPO_ROOT, "tests", "fixtures", "golden_spotify_responses.json")
        client = SimulatedSpotifyClient(fixture_path=fixture_path)
    else:
        from spotify_tools.spotify_client import RealSpotifyClient
        try:
            client = RealSpotifyClient(config)
        except Exception as e:
            logging.error(f"Spotify auth failed: {e}")
            print(f"  ERROR: Could not connect to Spotify: {e}")
            print(f"  Tip: Run 'python -m spotify_tools.diagnose' for detailed auth diagnostics.")
            _pause(prompt)
            return 1

    history_store = HistoryStore(HISTORY_PATH)

    if reset_exhausted:
        history = history_store.load()
        n = reset_exhausted_tracks(history)
        if n > 0:
            history_store.save(history)
            print(f"\n  Reset {n} exhausted track(s) to unmatched - they will be retried this run.")
        else:
            print("\n  No exhausted tracks to reset.")

    result = run_pipeline(
        client=client,
        config=config,
        history_store=history_store,
        history_path=HISTORY_PATH,
        report_dir=REPORT_DIR,
        search_delay=SEARCH_DELAY_S if not simulate else 0,
        interactive=prompt,
        status_path=status_file,
        dry_run=simulate,
    )
    return _exit_code(result)


if __name__ == "__main__":
    main()

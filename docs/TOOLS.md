# SpotifyTools per-tool reference

This page lists every runnable entry point in the repo: the three launcher scripts under `scripts/` and the three `python -m` modules that have a `__main__` block under `src/spotify_tools/`. Every flag and environment variable below was taken from the code and is named with its source line so you can check it. Paths are relative to the repo root unless noted. The `data/` folder holds private sync state, logs and reports and is git-ignored, so nothing written there should be committed.

## Summary

| Entry point | Kind | Makes Spotify calls | Writes |
| --- | --- | --- | --- |
| `scripts/run.bat` | Windows launcher | Indirectly (starts `run.sh`) | Nothing itself |
| `scripts/run.sh` | Bash launcher | Yes (diagnose, then main) | Nothing itself |
| `scripts/open_playlist.bat` | Windows launcher | Indirectly (runs `open_playlist`) | Nothing itself |
| `python -m spotify_tools.main` | Sync pipeline | Yes, unless `--simulate` | History, run log, report, locks, ledgers |
| `python -m spotify_tools.diagnose` | Auth diagnostic | Yes (read-only checks) | Diagnose log |
| `python -m spotify_tools.open_playlist` | Playlist lister | Only when no cache exists | Run log, playlist cache |

## scripts/run.bat

Purpose: opens the sync in a new Windows Terminal tab running Git Bash, so the Bash launcher runs in the right folder.

Parameters and environment: none. It derives the repo root from its own location (`%~dp0..`) and opens `scripts/run.sh` in that root.

Input: none beyond the repo itself.

Output files: none directly. The tab's output goes wherever `run.sh` writes it.

Internals: one `wt.exe` call with the Git Bash binary, `--login -i`, and the converted `run.sh` path.

## scripts/run.sh

Purpose: the full daily launch. It runs the auth diagnostic in the background and then the sync in the foreground.

Parameters and environment: none. It changes into `../src` relative to itself before running either module.

Steps, in order:

1. `python -m spotify_tools.diagnose --silent &` runs in the background, so its output goes only to its log file.
2. `winpty python -m spotify_tools.main` runs the sync interactively. Because `--no-prompt` is not passed, the sync waits for Enter at the end.
3. `exec bash` keeps the window open after the sync ends.

Input: `config/config.json` (read by both Python modules) and the track list named by `library_path` in the config.

Output files: whatever the two modules write, listed under their sections below.

Internals: the diagnostic and the sync are independent processes. The diagnostic does not gate the sync, so a failed diagnostic does not stop a run; check its log if the sync reports an auth error.

## scripts/open_playlist.bat

Purpose: prints the tracks of one playlist with Spotify search links, for manual review.

Parameters and environment: none. It changes into `..\src` and runs the `open_playlist` module.

Steps: prints a start line with the time, runs `python -m spotify_tools.open_playlist`, prints a done line, then runs `cmd /k` so the window stays open.

Input: a playlist URL or ID typed at the prompt (see `open_playlist` below).

Output files: see `open_playlist` below.

## python -m spotify_tools.main

Purpose: the sync pipeline. It reads the track list, reconciles each track against the playlist history, searches Spotify for the unmatched ones, adds matches to the playlist, and writes a report.

Parameters (command-line flags, read from `sys.argv` in `main()`, `src/spotify_tools/main.py:766`):

- `--simulate` (`main.py:778`): runs against the recorded fixture client instead of Spotify. The fixture is `tests/fixtures/golden_spotify_responses.json` (`main.py`, `_sync`). A simulation makes no API call and does not take the run lock.
- `--reset-exhausted` (`main.py:779`): before the run, sets every track that used up its search attempts back to unmatched, so it is retried this run. The helper is `reset_exhausted_tracks` (`main.py:750`).
- `--no-prompt` (`main.py:780`): turns off the "Press Enter to exit" pause. Without it, the pause runs on exit and on the auth error path (`main.py:56`).
- `--status-file [PATH]` (`main.py:781`, parsed by `_status_file_from_argv`, `main.py:62`): writes a JSON progress snapshot while the run goes. With no path, the default is `data/sync_status.json` (`sync_status.py:29`). A following argument that starts with `--` is treated as another flag, not a path.
- `--debug` (`main.py:774`): keeps per-search and per-API DEBUG lines in the run log. Without it, `_FileDetailFilter` drops them (`main.py:254`, `main.py:271`).

Environment variables (read in `src/spotify_tools/`):

- `SPOTIFY_MAX_SEARCHES` (`main.py:339`): searches allowed in one run. A missing, non-numeric or negative value falls back to 300 (`MAX_SEARCHES_PER_RUN`, `main.py:43`). 0 means unlimited.
- `SPOTIFY_HOURLY_CAP` (`search_budget.py:200`): rolling one-hour search ceiling. Default 150, hard maximum 300 (`search_budget.py:37`, `:39`).
- `SPOTIFY_DAILY_CAP` (`search_budget.py:201`): rolling one-day search ceiling. Default 400, hard maximum 1200 (`search_budget.py:38`, `:40`).
- `SPOTIFY_CALL_HOURLY_CAP` (`search_budget.py:240`): rolling one-hour ceiling for every non-search API call. Default 400, hard maximum 800 (`search_budget.py:43`, `:44`).
- `SPOTIFY_SKIP_KNOWN_NONE_BROAD` (`spotify_client.py:35`, read at `:40`): opt-in, default off. When set to `1`, a track whose recorded broad miss is for the same query and still fresh is skipped (`spotify_client.py:277`). A recorded miss counts as fresh for 30 days (`spotify_client.py:36`).
- `SPOTIFY_TOOLS_ROOT` (`paths.py:28`): overrides the repo root for every path in the table below. Used by tests and by callers that keep data elsewhere.

Input:

- `config/config.json` (`config.py:9`). Required keys are `spotify_client_id`, `spotify_client_secret`, `spotify_redirect_uri`, `spotify_playlist_id` and `library_path` (`config.py:11`, `:16`). `audiomirror_path` is a legacy alias, read only when `library_path` is missing or empty (`config.py:20`, `resolve_library_path` at `config.py:31`). A missing file or missing key stops the run before any API call.
- The track list at the path from `resolve_library_path` (`main.py:375`), loaded by `track_list.load_tracks` (`main.py:376`). A `.json` or `.csv` file is read as a track list (`track_list.py:20`, `:22`): each row needs `artist` and `title`, and `album`, `year` and `duration_ms` are optional. Several artists go in one `artist` value separated by semicolons; the first is the primary artist. A folder is read as an XML library through `xml_parser.parse_library` (`track_list.py:17`, `:18`), one `.xml` file per track.
- `data/history.json` when it exists (`main.py:30`).

Output files:

- `data/history.json` (`main.py:30`): per-track state, saved every `SAVE_INTERVAL` (25) tracks and flushed every `FLUSH_INTERVAL` (100) (`main.py:38`, `:39`).
- `data/logs/run_<YYYYmmdd_HHMMSS>.log` (`main.py:264`): the run log. Lines are cut at 600 characters and bearer tokens are scrubbed (`log_filter.py:7`, `:9`).
- `data/reports/report_<timestamp>.md` (`report_generator.py:33`): the end-of-run markdown report.
- `data/run.lock` (`main.py:31`): the single-run lock. A lock held by a live process refuses the start. A lock older than 6 hours is treated as stale (`run_lock.py:20`).
- `data/sync_status.json` or the path given to `--status-file` (`sync_status.py:29`): progress snapshot with the fields `state`, `stage`, `done`, `total`, `started_at`, `updated_at`, `summary`, `error`, `log_file` (`sync_status.py:32`).
- `data/search_ledger.json`, `data/cap_state.json`, `data/call_ledger.json` (`search_budget.py:48` to `:50`): rolling budget state.
- `data/block_ledger.jsonl` (`spotify_client.py:103`): records of rate-limit blocks.
- `data/.cache` (`spotify_client.py:28`): the OAuth token cache.

Internals:

- The run is split into stages reported to the status file: `parse_library`, `reconcile`, `search`, `finalize` (`main.py:364`, `:385`, `:493`, `:656`).
- `reconcile` gives up on a track after `MAX_SEARCH_ATTEMPTS` (5) failed searches (`reconciler.py:13`).
- Searches are paced by `SEARCH_DELAY_S` (2.0 seconds, `main.py:42`), and each pause is lengthened by a random 0 to 30 percent (`search_pause`, `main.py:310`; `SEARCH_JITTER_MAX`, `main.py:44`). The client adds its own short pause (`spotify_client.py:33`).
- A `Retry-After` longer than 120 seconds is treated as a block and stops the run (`spotify_client.py:100`). The client caps other `Retry-After` sleeps at 30 seconds (`spotify_client.py:34`).
- `SearchBudgetExhausted` is caught at `main.py:325`, `:393` and `:405`. `BUDGET_NOTE` (`main.py:45`) is the run-summary note used when the rolling budget stops a stage.
- Stdout and stderr are forced to UTF-8 on Windows (`main.py:771`, `:772`, in `main()`).

## python -m spotify_tools.diagnose

Purpose: a read-only check of the Spotify connection. It confirms that the account can authenticate, that it owns the target playlist, and that the playlist can be read and written.

Parameters (read from `sys.argv`, `diagnose.py:21`):

- `--silent` (`diagnose.py:21`): writes only to the log file and does not print to the console (`diagnose.py:34`). It also skips the final "Press Enter to exit" prompt (`diagnose.py:134`, `:135`).

Environment variables: none read directly. It uses the same config and path resolution as the sync (`paths.py:28`).

Input: `config/config.json` (`diagnose.py:23`, `CONFIG_PATH`). The playlist is read from `spotify_playlist_id` (`diagnose.py:75`).

Output files: `data/logs/diagnose_<YYYYmmdd_HHMMSS>.log` (`diagnose.py:24`, `:26`). Each line is scrubbed before it is written or printed (`diagnose.py:31`).

Checks, in order, each printed as OK or FAIL (`diagnose.py:38`):

1. `current_user`: reads the signed-in user.
2. `ownership`: confirms the playlist is in the user's first 50 playlists.
3. `metadata`: reads the playlist object and reports its track key.
4. `read_tracks`: reads the first page of tracks and shows two samples.
5. `add_endpoint`: compares the playlist owner with the signed-in user. It does not add anything.

Internals: every Spotify call goes through `_retry_call`, so the diagnostic counts against the call budget and gets the same 429 handling as the sync. A config that fails to load, or a client that fails to build, exits with status 1.

## python -m spotify_tools.open_playlist

Purpose: prints one playlist's tracks as "artist - title" lines sorted by primary artist. The module also defines `build_search_url` (`open_playlist.py:81`), a helper that `main()` does not call.

Parameters: none. The playlist is typed at the prompt "Enter Spotify playlist URL" (`open_playlist.py:94`). A full URL or a bare ID both work. `extract_playlist_id` takes the ID from a `playlist/<id>` URL (`open_playlist.py:54`).

Environment variables: none read directly.

Input: the typed URL or ID. If no cache file exists for it, `config/config.json` is read to authenticate and fetch the tracks.

Output:

- Stdout: the sorted "artist - title" lines (`format_track_lines`, `open_playlist.py:87`).
- `data/logs/open_playlist.log` (`open_playlist.py:27`): a log that is truncated on every run (`mode="w"`).
- `data/playlist_cache/<playlist_id>.json` (`open_playlist.py:26`, `:60`): the fetched tracks. A cached playlist is read from here on later runs, so Spotify is not called again. Delete the file to refresh it.

Internals: `build_search_url` percent-encodes the "artist title" text with no safe characters, so slashes and ampersands are escaped (`open_playlist.py:81`). Sorting uses the first artist before " & " (`open_playlist.py:87`). The module exits with status 1 when the input is empty, the config is missing, or the playlist has no tracks.

## Checking this page

Each flag and environment variable above is present in `src/spotify_tools/` or `scripts/`. The two unit tests in `tests/unit/test_docs_surface.py` and `tests/unit/test_public_naming.py` check the README and CLAUDE.md surface and the public-naming rule for this file.

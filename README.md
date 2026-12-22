# SpotifyTools

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G31WKOCN)



Python gateway to Spotify, built to be reused by other projects (the same idea as [ytkit](https://github.com/DavoDC/ytkit) for YouTube and [ffkit](https://github.com/DavoDC/ffkit) for FFmpeg).

All Spotify logic lives here: authentication, a rate-limit-safe API client, track search and match scoring, playlist read and write, Liked Songs handling, and an offline simulator for tests. Your own app imports it and never talks to Spotify directly.

Spotify can block an app for many hours after a search burst, so the client protects itself: a rolling search budget (150 an hour, 400 a day, kept in `data/search_ledger.json`; each block halves both caps, never below 20 an hour and 80 a day, and they ramp back up 25 percent for each full day since the block; env `SPOTIFY_HOURLY_CAP` and `SPOTIFY_DAILY_CAP` set the ceilings, capped at 300 and 1200, and there is no unlimited mode), one run at a time (`data/run.lock`), a stop after 2 refused calls before any success or 5 once warm (or at once on a Retry-After over 120 s), a separate call budget for every non-search request (400 an hour, `data/call_ledger.json`, env `SPOTIFY_CALL_HOURLY_CAP` capped at 800), a 300 search cap per run, and a block ledger (`data/block_ledger.jsonl`) that records when a block starts and ends.

It also ships one ready-made tool: a CLI that syncs a track list from an offline music library to a Spotify playlist. The main input is a plain JSON or CSV track list; an AudioMirror-style XML library folder is one supported adapter.

## Design boundary

- **Owns:** everything that talks to or reasons about Spotify: auth, API client, search, name normalisation and match scoring, playlist and Liked Songs operations, the offline simulator, and the sync CLI.
- **Never contains:** a UI, file tagging or routing, integrations with other apps, defaults specific to one consumer, or the name of any consumer.
- **Consumers** import only the stable public surface below and never duplicate Spotify text logic (artist/title cleanup, playlist-id parsing, search queries); if a consumer needs one, it is added here.
- **Input** to the sync CLI is a track list (artist, title, album), read from the `library_path` config key. A plain JSON or CSV file is the main input; the AudioMirror XML folder reader is one adapter, not the core.
- **Versioning:** adding public names keeps `API_VERSION`; removing or changing one bumps it.

---

## Library use

```python
import spotify_tools

assert spotify_tools.API_VERSION == 1          # bumped on any breaking change
client = spotify_tools.build_client()          # authenticated client, loads config/config.json
```

Stable public surface (import only these, never underscore names). The same names are the `PUBLIC_API` tuple in `src/spotify_tools/__init__.py`, the single list consumers may import:

| Name | What it gives you |
|------|-------------------|
| `spotify_tools.API_VERSION` | Integer, bumped on a breaking change |
| `spotify_tools.build_client(config=None)` | Authenticated Spotify client |
| `spotify_tools.spotify_simulator.SimulatedSpotifyClient` | Offline stand-in for tests |
| `spotify_tools.matcher.clean_artist / clean_title / normalise` | Name cleanup used for matching |
| `spotify_tools.matcher.score_match(track, result)` | Match confidence label (EXACT/HIGH/LOW/NONE) for a library track against a Spotify result |
| `spotify_tools.matcher.primary_artist / title_key / content_key / search_query` | First artist, normalised title and the stable `artist:title` persistence key used for matching, plus the Spotify search string (strict or broad) |
| `spotify_tools.acquire.move_liked_to_playlist` | Move Liked Songs into a playlist |
| `spotify_tools.open_playlist.extract_playlist_id` | Playlist URL helper |
| `spotify_tools.open_playlist.build_search_url` | Spotify search link for "artist title" |
| `spotify_tools.open_playlist.track_url` | Spotify track link for a track ID ("" for an empty ID) |
| `spotify_tools.history_store.lookup(history, artist, title)` | Looks a track up in the history dict (full v2 dict or its "tracks" dict); returns `state`, `spotify_id`, `spotify_uri`, all None on a miss |
| `spotify_tools.config.CONFIG_PATH / load_config` | Config location and loader |
| `spotify_tools.sync_status.write_status(path, **fields)` | Atomically writes a sync progress JSON file (`state` running/done/error, `stage`, `done`, `total`, timestamps, `summary`, `error`, `log_file`) |
| `spotify_tools.sync_status.read_status(path)` | Reads that file; returns `{"state": "never"}` when missing and `{"state": "unreadable"}` when corrupt |
| `spotify_tools.sync_status.DEFAULT_STATUS_PATH` | Default status file location (`data/sync_status.json`) |

Clone it next to your project and put `src/` on `sys.path` (or set `SPOTIFY_TOOLS_ROOT`); it is not published to PyPI.

---

## Sync tool: how it works

1. Reads a track list (artist, title, album) from `library_path`: a JSON or CSV file, or an XML library folder (the AudioMirror-style export is one supported adapter)
2. Computes a sync plan: what to add, remove, recover, or search
3. Searches Spotify for unmatched tracks (artist + title + album)
4. Adds EXACT and HIGH confidence matches to your playlist automatically
5. LOW confidence matches are saved for manual review (not added)
6. Saves decision history - re-runs only process new/changed tracks
7. Removes tracks from playlist if they're deleted from your library

Before step 2 it removes duplicate entries from the playlist.

Spotify can grey out a track that is still in the playlist (region or licensing); that track is unplayable, but Spotify still counts it in the playlist total. The run log's `Playlist breakdown` line reports items, unique tracks, extra copies and unplayable tracks separately, so the playlist total and the number of tracks the kit tracks can differ by the unplayable count.

The tool is **deterministic and idempotent** - running it multiple times always converges to the same playlist state.

---

## Setup

### 1. Create a Spotify Developer app

1. Go to [Spotify Developer Dashboard](https://developer.spotify.com/dashboard)
2. Create a new app with these settings:
   - **Redirect URI:** `http://127.0.0.1:8888/callback`
   - **API/SDKs:** Web API
3. Copy your **Client ID** and **Client Secret**

### 2. Configure

```bash
cp config/config.example.json config/config.json
```

Edit `config/config.json`:

```json
{
  "spotify_client_id": "your_client_id",
  "spotify_client_secret": "your_client_secret",
  "spotify_redirect_uri": "http://127.0.0.1:8888/callback",
  "spotify_playlist_id": "your_playlist_id",
  "library_path": "C:/path/to/your/track_list.csv"
}
```

`library_path` points at one of two kinds of source:

- **A `.csv` or `.json` track list** (the main input, see below).
- **A folder** (the adapter): every `.xml` file under it is read, one track per file, as AudioMirror-style library exports (`xml_parser.parse_library`).

Older configs that use `audiomirror_path` still work: it is a legacy alias, read only when `library_path` is missing or empty. Use `library_path` in new configs.

**Track list format.** Each row needs an `artist` and a `title`. The other fields are optional.

| Field | Required | Notes |
|-------|----------|-------|
| `artist` | yes | Several artists go in one value, separated by semicolons (`Artist A; Artist B`). The first one is the primary artist. |
| `title` | yes | Must not be empty. |
| `album` | no | Empty when absent. |
| `year` | no | Kept as text. |
| `duration_ms` | no | Whole milliseconds. Anything that is not a non-negative whole number is ignored, not an error. |

- **CSV:** the first row is a header. It must include `artist` and `title` columns (names are matched ignoring case and surrounding spaces). A file without both columns loads no tracks.
- **JSON:** the file is a list of objects, one per track, using the same field names. A file that is not valid JSON, or whose top level is not a list, loads no tracks.
- A row or item without an `artist` or a `title` is skipped with a `[WARN]` line; the rest of the file still loads.

CSV example:

```csv
artist,title,album,year,duration_ms
Nora Vale; Kit Harbor,Paper Lanterns,Coastline,2019,214000
Mira Lune,Slow Tide,,2021,
```

JSON example:

```json
[
  {"artist": "Nora Vale; Kit Harbor", "title": "Paper Lanterns", "album": "Coastline", "year": "2019", "duration_ms": 214000},
  {"artist": "Mira Lune", "title": "Slow Tide"}
]
```

**OAuth scopes requested:** `playlist-modify-public playlist-modify-private playlist-read-private playlist-read-collaborative user-library-read user-library-modify`. The four playlist scopes read and write the playlists the sync touches; `user-library-read` reads your Liked Songs and `user-library-modify` moves them into a playlist (`acquire.move_liked_to_playlist`).

**To get your playlist ID:** open the playlist in Spotify → Share → Copy link → the ID is the part after `/playlist/` and before `?`

### 3. Install dependencies

```bash
pip install -r config/requirements.txt
```

### 4. Run

Double-click `scripts/run.bat` (Windows) or:

```bash
cd src
python -m spotify_tools.main
```

On first run, a browser window will open for Spotify login. After that, auth is cached.

Use `--simulate` to run against mock data without touching the real API.
Use `--debug` to keep every search and API line in the run log; by default it keeps stage, match and decision lines.

Use `--reset-exhausted` to retry tracks that gave up after 5 failed searches (e.g. after improving search logic).

---

## Project structure

```
SpotifyTools/
├── CLAUDE.md                   # Claude instructions and repo boundary
├── config/
│   ├── config.json             # Credentials (gitignored)
│   ├── config.example.json     # Template
│   └── requirements.txt
├── src/
│   └── spotify_tools/
│       ├── __init__.py
│       ├── paths.py            # Single source of truth for REPO_ROOT
│       ├── main.py             # CLI entrypoint + pipeline
│       ├── config.py           # Config loading/validation
│       ├── track_list.py       # Track list loader (JSON, CSV, XML folder)
│       ├── xml_parser.py       # AudioMirror XML reader
│       ├── matcher.py          # Match scoring
│       ├── spotify_interface.py    # ABC for API clients
│       ├── spotify_client.py   # Real Spotify client
│       ├── spotify_simulator.py    # Mock client for testing
│       ├── acquire.py          # Liked Songs -> playlist orchestration (library use)
│       ├── open_playlist.py    # Playlist helpers (ID parsing, search links, track listing)
│       ├── diagnose.py         # Auth diagnostic (python -m spotify_tools.diagnose)
│       ├── history_store.py    # Safe JSON persistence
│       ├── reconciler.py       # Deterministic sync algorithm
│       ├── report_generator.py # Markdown reports
│       ├── run_lock.py         # Single-run lock (data/run.lock)
│       ├── search_budget.py    # Rolling search and call budgets, block ledger
│       ├── sync_status.py      # Atomic sync progress file
│       └── log_filter.py       # Hides bearer tokens in run logs
├── tests/
│   ├── unit/                   # Unit tests
│   ├── golden/                 # End-to-end golden path tests
│   └── fixtures/               # Test data
├── scripts/
│   ├── run.bat / run.sh        # Launchers
│   └── open_playlist.bat       # Opens a playlist helper
├── docs/
│   ├── SpotifyAPIReference.md             # Spotify Web API notes
│   ├── SyncToolDesign.md                 # Sync tool design
│   ├── ThirdPartyToolAssessment.md      # Historical survey of import tools
│   ├── EngineeringGuidelines.md           # Engineering rules
│   └── DevContext.md                       # Implementation invariants
└── data/                       # Gitignored runtime data
    ├── history.json            # Decision history
    ├── search_ledger.json      # Rolling search budget
    ├── call_ledger.json        # Rolling call budget
    ├── cap_state.json          # Adaptive cap state
    ├── block_ledger.jsonl      # Block start and end lines
    ├── sync_status.json        # Live sync progress
    ├── run.lock                # Single-run lock
    ├── logs/                   # Run logs
    └── reports/                # Match reports
```

---

## Track states (history.json)

| State | Meaning |
|-------|---------|
| `added` | Matched and in playlist - skipped on re-run |
| `unmatched` | No match found - retried on re-run |
| `exhausted` | Failed 5+ times - no longer retried |
| `custom` | Manually marked as not on Spotify - always skipped |

Each entry is keyed `primary artist|title`. When the library holds two different versions of one song (different artist lists, or the same artists on different albums), the plainest version keeps that key and the others add their full artist list (and the album when the artists match), so each version gets its own Spotify track. For those versions the search adds a second query with all the artists, prefers the result that credits exactly the file's artists, and skips a Spotify track another key already holds (sharing one is only the fallback, logged as `[VERSIONS]`). Versions that an older run matched to one track are searched again once. Each run logs `Keys sharing a Spotify track` with the keys, which also lists two spellings of one song (for example a title with and without "(Album Version)"), where sharing is correct. Each run also logs `Playlist check` comparing the distinct tracks the history owns with the playlist's track count, then up to 10 history keys missing from the playlist and up to 10 playlist URIs no key owns.

---

## Running tests

```bash
python -m pytest tests/ -v
```

---

## Development

**Developed:** March 2026 · **Status:** Actively developed · **Tests:** comprehensive as of 2026-09-04 (`python -m pytest tests/ -v`)

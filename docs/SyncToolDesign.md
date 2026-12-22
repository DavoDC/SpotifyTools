# Sync tool design

**Status:** Stabilization pass complete (2026-03-12): four critical defects fixed. The sync CLI's current behaviour is described in README.md.
**Repo:** `<repo-root>` (https://github.com/DavoDC/SpotifyTools)
**Playlist:** the target playlist id comes from `spotify_playlist_id` in `config/config.json` (see README setup). No playlist id is hardcoded in the code or in these docs.
**Stack:** Python 3.x CLI, spotipy 2.24.0, pytest 8.3.0

## Purpose

Convert an offline music library (AudioMirror XML) into a Spotify playlist. The XML reader is one input adapter; the sync core works on a generic track list.

## Architecture (v2, refactored 2026-03-11)

### Module Structure

```
src/spotify_tools/
  __init__.py          - Public surface (API_VERSION, build_client)
  paths.py             - Single source of truth for REPO_ROOT
  main.py              - CLI entrypoint + pipeline orchestration
  config.py            - Config loading/validation
  xml_parser.py        - AudioMirror XML reader
  matcher.py           - Match scoring (EXACT/HIGH/LOW/NONE) + title cleaning
  spotify_interface.py - ABC for swappable API clients
  spotify_client.py    - RealSpotifyClient (wraps spotipy)
  spotify_simulator.py - SimulatedSpotifyClient (deterministic testing)
  history_store.py     - Atomic JSON, backup, v1->v2 migration
  reconciler.py        - Deterministic state diff algorithm
  report_generator.py  - Markdown reports
  acquire.py           - Liked Songs -> playlist orchestration (library use)
  open_playlist.py     - Playlist helpers (ID parsing, search links, track listing)
  diagnose.py          - Auth diagnostic
  run_lock.py          - Single-run lock (data/run.lock)
  search_budget.py     - Rolling search and call budgets, cap state, block ledger
  sync_status.py       - Atomic sync progress file
  log_filter.py        - Hides bearer tokens in run logs
```

### Pipeline (4 stages)

1. **Parse XML** - read AudioMirror files
2. **Reconcile** - compute diff: desired (XML+history) vs current (playlist)
3. **Search & Match** - Spotify search for unmatched tracks
4. **Apply** - add/remove/recover, save history, generate report

### Key Design Decisions (confirmed 2026-03-11)

- **Deterministic reconciliation**: desired_state vs current_state diff
- **LOW confidence -> NOT added** (saved for manual review)
- **Unmatched retry limit**: 5 attempts, then "exhausted"
- **Full bidirectional sync**: adds AND removes to match XML library
- **History v2**: atomic writes, backup recovery, search_attempts, match_confidence
- **--simulate flag**: uses SimulatedSpotifyClient for testing
- **History saved AFTER playlist writes** (fixes ordering bug)
- **"added" state deferred until Spotify confirms** (fixed 2026-03-12)

### Test Structure

```
tests/
  unit/     - matcher, reconciler, history, config, xml_parser, spotify, main
  golden/   - golden path (small library), 3-run idempotency, dedup, partial matches
  fixtures/ - golden library XML, mock Spotify responses
```

## Defects Fixed (2026-03-12 stabilization)

| # | Bug | Symptom | Root Cause | Fix |
|---|-----|---------|------------|-----|
| 1 | `_wait_for_exit()` recursion | Crashed at end of every interactive run | Called itself instead of `input()` | Fixed to call `input()` |
| 2 | NONE match crisis | Popular tracks across several artists all NONE | `score_match()` only cleaned local title, not Spotify result; `clean_title()` didn't strip metadata tags | Apply `clean_title()` to both sides; strip (Album Version Explicit), (Edit), (Remastered), (with Artist) etc. |
| 3 | Premature "added" state | Failed uploads left history saying "added" | `set_track(state=ADDED)` called before API call | Defer to after `add_tracks()` succeeds; failed URIs -> unmatched |
| 4 | LOW exhaustion gap | LOW matches retried infinitely | Only NONE path had exhaustion check | Added exhaustion check to LOW path; fixed search_attempts increment |

### Why Tests Missed These

| Bug | Reason |
|-----|--------|
| `_wait_for_exit()` recursion | All tests use `interactive=False` |
| NONE crisis | Golden tests use pre-scored simulator fixtures; `score_match` never runs in golden path |
| Premature "added" state | Simulator's `add_tracks` never fails |
| LOW exhaustion gap | Reconciler's backup `search_attempts >= MAX` check masked the state inconsistency |

## Spotify API Facts (HARD-WON)

> Full reference: `docs/SpotifyAPIReference.md`. ALWAYS read it first.

- ALL `/tracks` endpoints deprecated -> use `/items`
- GET: track under `item["item"]` (NOT `item["track"]`)
- POST /items: `{"uris": [...]}` - bare list fails silently
- DELETE /items: `{"items": [{"uri": "..."}]}` - no positions support
- First page may return `items=[]` with `total>0` - must paginate
- DO NOT retry DELETEs on 502
- `spotipy` internal methods (`sp._post()`, `sp._delete()`, `sp._get_id()`) used because built-in methods use deprecated endpoints

## Key Rules

- TDD always - tests first
- ALWAYS read `docs/SpotifyAPIReference.md` before API work
- Run with `scripts\run.bat` - never tell user to run python directly
- NEVER make API calls from Claude - let run.bat handle it

## Run Notes (2026-03-12)

- A full run stalled at a 429 rate-limit hang partway through the search stage; the fix is listed under Known Issues (now resolved).
- Several per-track log lines were moved to debug level and the terminal output now prints one line per track, so the log is readable during a long run.
- The TODO list was merged into this file.

## Known Issues

Both issues below were fixed; see the "Resolved" section of CLAUDE.md. They are kept for history.

### 429 Rate Limit Hang (resolved)

- Log ended partway through a search stage with HTTP 429 on search
- spotipy's urllib3 Retry had 429 in `status_forcelist`, so it auto-retried using the Retry-After header
- Retry-After can be huge (minutes/hours), causing the program to freeze
- The `_retry_call` wrapper ALSO handled 429, which was a double retry
- **Fix**: 429 removed from `status_forcelist`; `_retry_call` handles it with a capped sleep and logging; `SEARCH_DELAY_S` raised from 0.1 to 0.5

### Rate-limit design and the 2026-11-27 incident

**Incident.** A full run (2663 tracks) reached 701 searches in 16 minutes (about 43 a minute), then Spotify returned a steady stream of 429s (about 126 over 23 minutes, one every 11 s). The old code kept retrying with a 10 s default wait, which only prolongs a block. The run was killed by hand.

**Timeline (all history of this block).**
- 2026-11-27 21:40: full run starts. 21:57:35: first 429 after 701 searches (run log line 9178), then 126 429s until 22:21 (the old code retried). An earlier version of this doc said 22:18 and 650 searches; the log says otherwise.
- 2026-11-28 06:42:18: one search succeeded (8 h 44 m after the first 429) and the next call 429ed one second later, so the block was partial or intermittent, not cleared.
- 2026-11-28 02:26: an automatic caller starts a run after its 4 h pause. First search 429, no `Retry-After` header, abort after 5 429s (1.7 min).
- 2026-11-28 06:41: second auto-sync attempt, same result. Auto-sync backs off 4 h then 8 h.
- By 13:30 the block had lasted 14 h or more. Spotify never sends `Retry-After` for it, so the length is unknown. Open question (backlog): whether it covers all calls or search only.

**Every earlier occurrence (run logs, March to November 2026).** Five logged runs hit their first 429 after 699 to 701 searches, at paces from 43 to 115 a minute: 2026-03-12 (700, the process then slept silently for 6 h inside urllib3), 03-14, 03-22, 03-24 and 03-28 (each log stops on the 429 line), and 11-27 (701). The count stayed near 700 while the pace varied nearly threefold, so the trigger looks like a cumulative count (per session, day or rolling window; five samples cannot tell which), not a per-minute rate. No numeric `Retry-After` was ever logged: the 10 s in old lines is the client's fallback label and the 11-28 lines say "not sent". The March hangs were silent retries and the fix then was pacing (0.1 to 0.5 s), which did not stop the same 700 wall. That is why the budget now sits below it (400 a day, 300 a run).

**Other findings.** A 14:13 burst on 2026-11-28 had two overlapping processes page playlists at about 100 to 115 calls a minute and get 429s on playlist reads (recovered in 1 s), so playlist paging has no pace limit and a second process doubles the rate; the run lock closes that. A 502 on search was logged as a rate-limit sleep (one extra "429" in the counts). The 11-28 02:27, 06:42, 14:14 and 18:25 attempts each cost 108 playlist reads before the first search, which is why a probe is not free.

**What Spotify documents.** A rolling 30 second window, with `Retry-After` in seconds on a 429. No numbers are published for development-mode apps. Community reports (not confirmed by Spotify) describe dev-mode apps blocked for many hours, one with `Retry-After: 68167` (about 19 h).

**Design (the rule is: stop early, never retry into a block).**
- `_retry_call` reads the real `Retry-After` and logs it (the log used to show the 10 s fallback every time). A header over `ABORT_RETRY_AFTER_S` (120 s) means a block: raise `RateLimitAbort` at once.
- `ABORT_CONSECUTIVE_429` (5) 429s in a row with no success between them also raise `RateLimitAbort`.
- `main.py` stops the search stage on `RateLimitAbort`, still uploads what was matched and saves history, then writes status `error` with the reason. History is saved every `SAVE_INTERVAL` searches, so a later run resumes instead of restarting.
- Cold start (2026-11-28): a run with no successful call yet aborts after 2 consecutive 429s (`ABORT_CONSECUTIVE_429_COLD`), so probing a block costs 2 requests, not 5.
- Bounded runs (2026-11-28): a run searches at most `MAX_SEARCHES_PER_RUN` (300, env `SPOTIFY_MAX_SEARCHES`, 0 = no cap) tracks and ends `done`; history resumes the rest. The first block came after 650 continuous searches, so no single burst now gets near that.
- Pace (2026-11-28): `main.SEARCH_DELAY_S` is 2.0 s (was 0.5, about 1.4 s per search in practice, about 3 s now). Each pause is lengthened by a random 0 to 30 percent (`search_pause`), so a gap runs 2.0 to 2.6 s. Slower only; never faster.
- A caller should pause Run sync for 4 hours after a rate-limited run. Spotify gives no figure; 4 h is a judgement. Measured 2026-11-29: the 2026-11-27 block lasted 20.5 to 45.9 h, so the 4 h pause only throttles probing (2 requests each); it is not the block length, and the search budget is what keeps a recovered run safe.
- The pause is the later of that 4 h and auto-sync's own next retry time (`next_ok_at`), so Sync now cannot probe a block that auto-sync is deliberately waiting out.
- Recommended recovery for an automatic caller: failure waits are 4 h doubling to 12 h (a probe costs 2 requests, so a short cap finds the unblock soon); a failed run that still advanced history does not double the wait; a clean chunk is followed by another after 30 min while tracks remain unsearched, and by 6 h once caught up. So when the block lifts the catch-up finishes in a few hours of small bursts.
- If the first searches 429 again, the circuit breaker stops it within seconds instead of 23 minutes.

**How long blocks last (research 2026-11-28).** Spotify publishes no maximum and no development-mode figure; the only rule is the rolling 30 second window. Community reports show long `Retry-After` values: about 12 to 21 hours, one of 49000 s (13.6 h), one of 68167 s (19 h), some on catalog endpoints after a few clean calls. All anecdotal. Our block sends no header at all, so the length can only be measured. Planning figure until measured: assume up to 24 h, never retry early.

**Measured blocks (fill in when a block ends).**

| Block start | First success | Length | Requests in the burst before it | Header sent |
|---|---|---|---|---|
| 2026-11-27 21:57 | one search at 2026-11-28 06:42:18, then 429 again; still blocked 2026-11-28 18:25:16 (last 429); first clean success 2026-11-29 19:48:25 | between 20 h 28 m and 45 h 51 m (the app made no attempt between 11-28 18:26 and 11-29 19:47, so the true end is unknown inside that window); 8 h 44 m to the one partial success | 701 searches in 16 min | none |

Since the unblock (2026-11-29, 19:47 to 22:10): zero 429s across three runs on the 150 per hour search budget at the 2 s pace; runs 1 and 2 each stopped on "Search budget used up" after about 115 tracks (150 attempts) and the next auto-sync run resumed 30 min after. Finding 2026-11-29 22:12 (fixed in the same session, commit after bedf3f1): all 306 searches those three runs made were retries of tracks already marked unmatched (zero first-time searches, 3 matches, about 1 percent), because `reconcile` kept library order and so spent the whole budget on known misses while the 2,077 never-searched tracks waited. `reconcile` now puts every never-searched track first and retries last (`tests/unit/test_reconciler.py`, `test_never_searched_tracks_come_before_retries`). Also fixed: playlist reads, `current_user` and all playlist pagination (`next`) called Spotify directly with no call budget and no 429 abort; they now go through `_retry_call`, and a block or used-up budget during paging raises instead of silently ending the page walk (`test_rate_limit_abort.py`). The daily cap of 400 stopped the 22:07 run at 78 of 2184 ("Search budget used up"), and the next search is allowed about 19:48 on 2026-11-30 (the 19:47 entries leave the 24 h window), so expect roughly 400 searches a day, never more. Do not raise the caps to speed this up: at 400 searches a day the 2,077 unsearched tracks take about 5 to 6 days, which is the price of staying under the 700 wall.

**Prevention in place.** Stop at the first sign (2 cold or 5 warm 429s), no retry into a block, 300 searches per run, 2 s pace, 4 h pause then 4 to 12 h backoff, launch audit log. Added 2026-11-28 (commit ec0e5d4): a persisted rolling search budget (`search_budget.py`, 150 per hour, 400 per day, every real search attempt counted, a search over budget makes no call and the run ends `done`), a per-kind cold abort (only a successful search relaxes the 2-429 limit), and a block ledger (`data/block_ledger.jsonl`: a `block` line on each abort, an `unblock` line after two search successes in a row following one). Added after commit ec0e5d4: adaptive caps (each block halves the hourly and daily caps, floors 20 and 80; each full clean day after the block lifts them 25 percent, rounded up, back to the ceilings; state in `data/cap_state.json`), hard env ceilings (`SPOTIFY_HOURLY_CAP` and `SPOTIFY_DAILY_CAP` set the ceiling, clamped to 300 and 1200; 0 and invalid values are rejected with a warning, so there is no unlimited mode), and a single-run lock (`data/run.lock` holds pid and epoch; a live holder is taken over only once its lock is six hours old (`STALE_AFTER_S`, `run_lock.py`), while a dead or unreadable lock is taken over at once; a real run refuses to start with no API call while another holds it). Read a block's length from its FIRST `block` line since the last `unblock` to that `unblock`; repeated probe aborts add more `block` lines. The ledger starts empty, so the 2026-11-27 block is timed from the table above. **Remaining gap:** the 150 and 400 caps are conservative guesses, sitting under the observed wall of about 700 searches.

**Remaining risks (premortem 2026-11-28, confidence 7 of 10).** (1) The 400 a day ceiling is 43 percent under the observed 700 wall (it was 14 percent under at 600), and the ramp returns to it after clean days. (2) Fixed 2026-11-28: other calls now have their own hourly budget (400, `data/call_ledger.json`, env `SPOTIFY_CALL_HOURLY_CAP`, max 800); `main.py` does not yet catch that exhaustion outside the search stage, so such a run ends in error instead of `done`. (3) The budget is per machine but Spotify's quota is per client ID, so a second user's machine spends the same allowance unseen. (4) Fixed 2026-11-28: an `unblock` line now needs two search successes in a row, so one lucky search no longer halves the caps twice. (5) Deleting `data/` resets the ledger to empty. (6) The root assumption, that our own volume causes the blocks, is unproven; an app-level restriction on development-mode apps would not respond to any pacing. Nothing reaches 9 of 10 until a block's length and trigger are measured.

**Not built yet (backlog).** Caching NONE results (about 21% of searches are NONE and each costs a second fallback search); a single probe search before a full run.

### Unicode Artist Name Bug (resolved)

- Spotify can return an artist name with a non-ASCII letter (for example U+0178 `Ÿ`) where the library has the plain ASCII letter
- `score_match` compared the two strings and returned NONE, even when the search found the track
- `normalise()` now strips diacritics (unicodedata NFKD, then combining characters are removed)

### Other NONE Patterns Observed

- Artist names with punctuation such as `$` may cause search/match issues
- Collaboration tracks where the library's primary artist is not the Spotify primary artist will not match on the primary artist alone
- Some album tracks may genuinely not be on Spotify, and some soundtracks are not on Spotify; these stay unmatched

## Research Archive

The initial third-party tool assessment (`docs/ThirdPartyToolAssessment.md`) evaluated four existing import tools. All were rejected in favour of a custom solution. Kept for reference only; its recommendation is historical and is not the current design.

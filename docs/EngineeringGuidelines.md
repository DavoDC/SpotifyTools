# Engineering Guidelines

This document defines mandatory engineering rules for Claude when modifying this repository.

These rules exist because repeated runtime errors have occurred due to architectural mistakes and fragile fixes.

Claude must follow these rules strictly.

Correctness, determinism, and reliability are more important than speed or minimal code.

---

## Primary Goal

Build a deterministic, reliable Python sync tool that converts a local music library into a Spotify playlist. The input is a track list; the AudioMirror XML reader is one input adapter (see the Design boundary in README.md).

The program must be safe to run repeatedly and must always converge to the same playlist state.

---

## Core Engineering Principles

### 1. Determinism

Running the program multiple times must produce the same playlist state.

No operation should cause different results across runs unless the input XML changes.

### 2. Idempotency

All operations must be idempotent.

Running the program again must not:

- Add duplicate tracks
- Corrupt history
- Modify correct results
- Create inconsistent state

### 3. Defensive Programming

Assume all external systems are unreliable.

Spotify API responses may contain:

- Missing fields
- Empty arrays
- Partial data
- Unexpected schema changes

All API responses must be validated.

### 4. Clear Separation of Responsibilities

Each module must have a single clear responsibility.

Current structure:

```
src/spotify_tools/
  __init__.py            - Public surface (API_VERSION, build_client, public names)
  acquire.py             - Liked Songs -> playlist orchestration (library use)
  config.py              - Config loading and validation
  diagnose.py            - Spotify auth diagnostic
  history_store.py       - Manage history.json safely (atomic writes)
  run_lock.py            - Concurrent run protection
  main.py                - CLI entrypoint + pipeline orchestration
  matcher.py             - Normalize strings + match/score tracks
  open_playlist.py       - Playlist URL helpers and opening playlist tracks locally
  paths.py               - Single source of truth for REPO_ROOT
  reconciler.py          - Deterministic playlist state reconciliation
  report_generator.py    - Produce human-readable results
  spotify_client.py      - Real Spotify API wrapper (retries, pagination)
  spotify_interface.py   - ABC for swappable API clients
  spotify_simulator.py   - Deterministic mock for testing
  xml_parser.py          - Parse AudioMirror-style XML library exports
  search_budget.py       - Rolling search and call budgets, cap state, block ledger
  sync_status.py         - Atomic sync progress file
  log_filter.py          - Hides bearer tokens in run logs
```

No module should perform unrelated tasks.

---

## Mandatory Architecture Patterns

### 1. Deterministic Playlist Reconciliation

The playlist must be managed using a state reconciliation model.

```
desired_state = tracks_from_xml
current_state = tracks_in_playlist
operations = diff(desired_state, current_state)
```

Only perform required operations. Never add tracks blindly.

### 2. Spotify API Wrapper

All Spotify API access must go through `spotify_client.py`.

The wrapper must handle:

- Retries
- Rate limits
- Pagination
- Network errors
- Partial responses
- Logging

No other module may call Spotify directly.

### 3. Safe History System

`history.json` acts as persistent memory.

Each record must contain:

- `state`, `display`
- `spotify_uri`, `spotify_id`
- `match_confidence`
- `search_attempts`
- `first_seen`, `last_updated`, `source_file`

The history system must:

- Prevent duplicate processing
- Tolerate partial writes
- Validate schema on load

---

## Error Handling Rules

Never silently ignore errors.

Errors must be either:

- Logged clearly
- Retried safely
- Surfaced to the CLI

When retrying API requests:

- Use exponential backoff
- Limit retries
- Never retry indefinitely

---

## File Safety Rules

When writing `history.json`:

1. Write to temporary file
2. Validate JSON
3. Atomic rename to final file

Never risk corrupting history.

---

## Matching Rules

Matching must classify results into:

- `EXACT`
- `HIGH_CONFIDENCE`
- `LOW_CONFIDENCE`
- `NO_MATCH`

Only `EXACT` or `HIGH_CONFIDENCE` matches may be automatically added to playlists.

---

## Code Style Rules

The codebase must prioritize readability and reliability.

Prefer:

- Clear function names
- Small functions
- Explicit error handling
- Type hints where helpful

Avoid:

- Deep nesting
- Hidden side effects
- Global mutable state

---

## Testing Requirements

Critical logic must be testable.

Modules that must support unit tests:

- `xml_parser`
- `matcher`
- `reconciler`
- `history_store`

Spotify API calls must be mockable.

---

## Prohibited Practices

Claude must never:

- Mix API calls with business logic
- Modify multiple subsystems in a single change
- Introduce hidden state
- Bypass the `spotify_client` wrapper
- Write directly to `history.json` without safety checks
- Add tracks to playlists without reconciliation logic

---

## Change Policy

Before writing code, Claude must:

1. Explain the design change
2. Explain how it preserves determinism
3. Explain how it prevents duplicate tracks
4. Explain how it handles Spotify API instability

---

## Final Engineering Requirement

This project must implement these three reliability improvements:

1. Deterministic playlist reconciliation algorithm
2. A dedicated Spotify API wrapper isolating network behavior
3. A robust persistent history system

These three improvements together typically reduce AI-generated code error loops by approximately 90%.

The architecture must enforce these principles.

---

## Design Decisions (User-Confirmed 2026-03-11)

These decisions were are final.

### 1. LOW Confidence Matches → Skip

LOW matches are NOT added to the playlist. They are saved to a review list in a readable format so the user can inspect and manually approve later. Only EXACT and HIGH are auto-added.

### 2. Intentional Playlist Removals → Re-add + Flag

If a track is in history as "added" but missing from the playlist, re-add it. This is treated as an unexpected gap, not an intentional removal. Additionally, flag these recoveries in the report as surprising. The user does not plan to manually remove tracks.

### 3. Unmatched Retry Limit → 5 Attempts

After 5 failed search attempts across separate runs, mark the track as "exhausted" and stop retrying. User can reset manually by editing history.

### 4. Track Removal from XML → Remove from Playlist

If a track is deleted from the local XML library, the reconciler must remove it from the Spotify playlist. The tool performs full bidirectional reconciliation: adds what's missing, removes what shouldn't be there.

### 5. History Migration → Enrich Existing

Migrate the current `history.json` to the new schema by adding missing fields (`search_attempts`, `match_confidence`, `spotify_id`, `version`) with sensible defaults. Verify the migration is correct before overwriting. Do not start fresh.

### 6. Playlist State → Duplicate-Free Baseline

The playlist had 603 unique tracks as of 2026-03-11 (duplicates were already cleaned). The reconciler should keep the playlist duplicate-free as its baseline; the count is a snapshot, not a constant.

### 7. Concurrent Run Protection → Lockfile

Use a lockfile to prevent two instances from running simultaneously. Most reliable approach.

### 8. Removal Policy → Yes, Remove Tracks

The tool MUST remove tracks from the playlist when:
- Duplicates exist in the playlist
- A track was removed from the offline XML library
- A track was accidentally/incorrectly added

This makes the tool a true reconciler: the playlist always mirrors the source library (for matched tracks).

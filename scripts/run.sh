#!/bin/bash
# Failures keep the window open (interactive shell) and exit with the failing code.
fail() {
  echo "run.sh FAILED: $1" >&2
  bash -i
  exit "$2"
}
cd "$(dirname "$0")/../src" || fail "cannot cd to src" 1
# Foreground: diagnose finishes before the sync starts. Exit 3 (Spotify rate limit) stops the sync;
# any other diagnose failure is logged and the sync still runs.
echo "Checking Spotify sign-in and playlist (may wait on a browser sign-in or a rate limit)..."
python -m spotify_tools.diagnose --silent
diag_rc=$?
if [ "$diag_rc" -eq 3 ]; then
  fail "Spotify rate limit, sync not started" 3
fi
echo "Check finished, starting sync."
winpty python -m spotify_tools.main
rc=$?
if [ "$rc" -ne 0 ]; then
  fail "spotify_tools.main exited with code $rc" "$rc"
fi
exec bash

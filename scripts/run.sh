#!/bin/bash
# Failures keep the window open (interactive shell) and exit with the failing code.
fail() {
  echo "run.sh FAILED: $1" >&2
  bash -i
  exit "$2"
}
cd "$(dirname "$0")/../src" || fail "cannot cd to src" 1
# Foreground: diagnose finishes before the sync starts. Its failure does not stop the sync.
echo "Checking Spotify sign-in and playlist (may wait on a browser sign-in or a rate limit)..."
python -m spotify_tools.diagnose --silent
echo "Check finished, starting sync."
winpty python -m spotify_tools.main
rc=$?
if [ "$rc" -ne 0 ]; then
  fail "spotify_tools.main exited with code $rc" "$rc"
fi
exec bash

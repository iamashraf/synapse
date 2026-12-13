#!/bin/sh
# Clone or update the three fork checkouts the opt-in QUIC mode builds from (docs/ref-quic-mode.md; the default stack needs none), each at the commit pinned in deploy/manifest.toml
# (the [[build]] entries with a `commit`). Shallow, idempotent, no credentials: a checkout already at its pin is left alone, one that is
# elsewhere is fetched to it, and a dirty or foreign checkout is refused, never overwritten. Then builds the client SDK dist when it is missing.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
VENDOR="${VENDOR_DIR:-$ROOT/vendor}"  # the SDK dist is mounted into the console, so its checkout lives in the repo (git-ignored)
G="${G:-$VENDOR}"  # livekit-quic and moqtransport-quic; override to keep them elsewhere
PY="${PYTHON:-$ROOT/.venv/bin/python}"
command -v git >/dev/null 2>&1 || { echo "git not found; install it first" >&2; exit 1; }

# one line per pinned fork: <checkout folder> <remote> <commit>
pins="$("$PY" -I -c '
import sys, tomllib
for e in tomllib.load(open(sys.argv[1], "rb"))["build"]:
    if "commit" in e:
        print(e["context"].rsplit("/", 1)[-1], e["remote"], e["commit"])' "${MANIFEST:-$ROOT/deploy/manifest.toml}")"

while read -r name remote commit; do
  d="$G/$name"
  [ "$name" != client-sdk-js ] || d="$VENDOR/$name"
  if [ -d "$d/.git" ]; then
    [ "$(git -C "$d" remote get-url origin 2>/dev/null)" = "$remote" ] || { echo "$d is not a clone of $remote; leaving it alone" >&2; exit 1; }
  else
    [ ! -e "$d" ] || [ -z "$(ls -A "$d")" ] || { echo "$d exists and is not a git checkout; leaving it alone" >&2; exit 1; }
    mkdir -p "$d"
    git -C "$d" init -q
    git -C "$d" remote add origin "$remote"
  fi
  if [ "$(git -C "$d" rev-parse HEAD 2>/dev/null)" != "$commit" ]; then
    [ -z "$(git -C "$d" status --porcelain --untracked-files=no)" ] || { echo "$d has local changes; not moving it to $commit" >&2; exit 1; }
    git -C "$d" fetch -q --depth 1 origin "$commit"
    git -C "$d" checkout -q --detach "$commit"
  fi
  [ "$(git -C "$d" rev-parse HEAD)" = "$commit" ] || { echo "$d is not at $commit after the fetch" >&2; exit 1; }
  echo "$name at $commit"
done <<PINS
$pins
PINS

# the call page loads the forked SDK from vendor/client-sdk-js/dist (compose SDK_DIST)
sdk="$VENDOR/client-sdk-js"
# dist/.commit names the commit the dist was built from: a pin change rebuilds
if [ "$(cat "$sdk/dist/.commit" 2>/dev/null)" != "$(git -C "$sdk" rev-parse HEAD)" ]; then
  command -v pnpm >/dev/null 2>&1 || { echo "pnpm not found; it builds the client SDK dist ($sdk)" >&2; exit 1; }
  (cd "$sdk" && pnpm install --frozen-lockfile && pnpm build && git rev-parse HEAD > dist/.commit)
fi
echo "forks ok"

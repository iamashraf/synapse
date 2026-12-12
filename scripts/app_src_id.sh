#!/bin/sh
# Prints one id for everything deploy/synapse.Dockerfile copies (synapse/, prompts/, the lock files, the Dockerfile), read from the
# working tree, so an uncommitted edit changes it. build_images.sh stamps it on synapse-app as the label synapse.src; stack.sh up
# compares it with the image's label. Usage: app_src_id.sh [repo root]
set -eu
cd "${1:-$(dirname "$0")/..}"
for f in deploy/requirements.lock deploy/requirements-langgraph.lock deploy/synapse.Dockerfile deploy/providers.toml; do [ -f "$f" ] || { echo "app_src_id.sh: $f is missing, so the source id would not cover what the image copies" >&2; exit 1; }; done
list=$(mktemp); trap 'rm -f "$list"' EXIT
# to a file, not a pipe: a failed git must stop the script (sh has no pipefail), not hash an empty list into a wrong id
git ls-files -co --exclude-standard -z -- synapse prompts deploy/requirements.lock deploy/requirements-langgraph.lock deploy/synapse.Dockerfile deploy/providers.toml >"$list"
xargs -0 <"$list" sh -c 'for f; do [ -f "$f" ] && shasum -a 256 "$f"; done; exit 0' sh | shasum -a 256 | cut -d' ' -f1

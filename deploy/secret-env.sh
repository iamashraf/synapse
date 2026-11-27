#!/bin/sh
# FALLBACK for images with no NAME_FILE support (Langfuse web and worker): for each NAME_FILE=/run/secrets/<name> in the
# environment, export NAME with the file's content (trailing newlines dropped), then exec the command. Both set, or a
# missing or empty file, stops the start (names only, never a value). Run as `sh secret-env.sh CMD...` (no exec bit needed).
# Residual, accepted (docs/decisions/0110-secrets-as-files.md): the value then sits in this process's environment and its
# children's (/proc/<pid>/environ, `podman exec ... env`), never in `podman inspect`. No `set -x` here, ever.
set -eu
root="${SECRET_ENV_ROOT:-/run/secrets}"  # tests point this at a temp folder
for name in $(env | sed -n "s|^\([A-Z][A-Z0-9_]*\)_FILE=$root/[A-Za-z0-9_.-]*\$|\1|p"); do
  eval "path=\${${name}_FILE}"
  eval "plain=\${${name}:-}"
  [ -z "$plain" ] || { echo "secret-env: both $name and ${name}_FILE are set" >&2; exit 1; }
  [ -f "$path" ] && [ -s "$path" ] || { echo "secret-env: ${name}_FILE ($path) is missing or empty" >&2; exit 1; }
  value="$(cat "$path")"
  [ -n "$value" ] || { echo "secret-env: ${name}_FILE ($path) is empty" >&2; exit 1; }
  export "$name=$value"
  unset "${name}_FILE" value
done
exec "$@"

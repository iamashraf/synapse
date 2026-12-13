#!/bin/sh
# Fresh-clone command check: clone HEAD into a scratch folder, then
#  1. every scripts/ file, `python -m` module, stack.sh or seed subcommand and --flag (of seed, preflight, scratch_reset, enrol_caller, smoke_call, synapse, stack.sh) named in docs/1-start-cloud.md or docs/1-start-local.md exists there,
#  2. `scripts/seed list` and `scripts/seed <construct> --dry-run` (and `all`) with no stack end 0, 2 or 3: never 1, never a traceback,
#  3. the dry runs wrote nothing, not even into an ignored folder.
# --live also needs a running stack: every `scripts/seed <c> --check` exits 0 and a second `scripts/seed all` changes nothing.
# Usage: scripts/check_docs_commands.sh [--live]    Exit 0 all pass, 1 any failed.  CHECK_REPO=path clones that repo, CHECK_SCRATCH=dir keeps the clone.
set -eu
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
REPO="${CHECK_REPO:-$ROOT}"
LIVE=0; [ "${1:-}" != --live ] || LIVE=1
S="${CHECK_SCRATCH:-$(mktemp -d "${TMPDIR:-/tmp}/synapse-docs-check.XXXXXX")}"
[ -n "${CHECK_SCRATCH:-}" ] || trap 'rm -rf "$S"' EXIT
C="$S/clone"
git clone -q --no-hardlinks "$REPO" "$C"  # HEAD only: no .secrets, .pki, .env or results/
ln -s "$ROOT/.venv" "$C/.venv"; ln -s "$ROOT/models" "$C/models"  # the tools, not state; hidden from git below
printf '/.venv\n/models\n' >> "$C/.git/info/exclude"
export PYTHONDONTWRITEBYTECODE=1  # a bytecode folder would look like a leftover
fail=0
bad() { echo "FAIL: $*"; fail=1; }

# 1. documented commands exist
"$C/.venv/bin/python" -I -B - "$C" <<'PY' || fail=1
import importlib.util, os, re, shlex, subprocess, sys
root = sys.argv[1]
os.chdir(root); sys.path.insert(0, root)
text = "".join(open(p).read() for p in ("docs/1-start-cloud.md", "docs/1-start-local.md") if os.path.isfile(p))
spans = [l for blk in re.findall(r"```[a-z]*\n(.*?)```", text, re.S) for l in blk.splitlines()]
spans += re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
seed_names = None
stack = open("scripts/stack.sh").read()
missing = set()
HELP = {"scripts/seed", "scripts/scratch_reset", "scripts/preflight", "scripts/synapse"}  # their --help is safe to run; the rest are read as source
flags_ok = {}
def flag_known(script, sub, flag):
    key = (script, tuple(sub))
    if key not in flags_ok:
        text = open(script).read()
        if script in HELP:
            text += subprocess.run([script, *sub, "--help"], capture_output=True, text=True, timeout=60).stdout
        flags_ok[key] = text
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", flags_ok[key]) is not None
for s in spans:
    try:
        words = shlex.split(s.strip().removeprefix("$ ").split(" #")[0])
    except ValueError:
        continue
    while words and re.fullmatch(r"[A-Z_][A-Z0-9_]*=\S*", words[0]):
        words = words[1:]
    if not words:
        continue
    if words[0].startswith("scripts/") and os.path.isfile(words[0]):
        sub = []
        for w in words[1:]:
            if not re.fullmatch(r"[a-z][a-z-]*", w):
                break
            sub.append(w)
        for f in [w.split("=")[0] for w in words[1:] if re.fullmatch(r"--[a-z][a-z-]*(=.*)?", w)]:
            if not flag_known(words[0], sub, f):
                missing.add(f"{words[0]} {' '.join(sub)} has no flag {f}")
    if words[0].startswith("scripts/") and not words[0].endswith("/"):
        if not os.path.isfile(words[0]):
            missing.add(f"{words[0]} does not exist")
        elif words[0] == "scripts/stack.sh" and len(words) > 1 and re.fullmatch(r"[a-z][a-z-]*", words[1]) and not re.search(rf"^  {words[1]}\)", stack, re.M):
            missing.add(f"scripts/stack.sh has no command {words[1]}")
        elif words[0] == "scripts/seed" and len(words) > 1 and re.fullmatch(r"[a-z][a-z-]*", words[1]):
            if seed_names is None:
                from synapse.seeding.registry import ORDER
                seed_names = {*ORDER, "list", "all"}
            if words[1] not in seed_names:
                missing.add(f"scripts/seed has no construct {words[1]}")
    elif "-m" in words[:3] and words[0].endswith("python"):
        mod = words[words.index("-m") + 1]
        if mod.startswith("synapse") and importlib.util.find_spec(mod) is None:
            missing.add(f"module {mod} does not exist")
for m in sorted(missing):
    print("FAIL:", m)
sys.exit(1 if missing else 0)
PY

# 2. the seed commands with no stack: the console address is a closed port, so nothing can be reached
export SEED_CONSOLE_URL=http://127.0.0.1:9 SEED_WAIT_SECS=0
for c in $(cd "$C" && scripts/seed list | awk '{print $1}') all; do
  rc=0; out="$(cd "$C" && scripts/seed "$c" --dry-run 2>&1)" || rc=$?
  case "$rc" in 0 | 2 | 3) ;; *) bad "scripts/seed $c --dry-run exited $rc" ;; esac
  case "$out" in *Traceback*) bad "scripts/seed $c --dry-run printed a traceback" ;; esac
done
(cd "$C" && scripts/seed list >/dev/null) || bad "scripts/seed list failed"

# 3. nothing written, nothing ignored written either
left="$(cd "$C" && git status --porcelain --ignored | grep -v '^!! \(\.venv\|models\)$' || true)"
[ -z "$left" ] || bad "the dry runs left files behind: $left"

if [ "$LIVE" = 1 ]; then
  for c in $(cd "$ROOT" && scripts/seed list | awk '{print $1}'); do
    (cd "$ROOT" && scripts/seed "$c" --check >/dev/null 2>&1) || bad "scripts/seed $c --check does not exit 0"
  done
  again="$(cd "$ROOT" && scripts/seed all 2>&1)" || bad "scripts/seed all failed on the second run"
  printf '%s\n' "$again" | grep -E ': (created|updated|removed|failed)' >/dev/null && bad "a second scripts/seed all changed something" || true
fi
[ "$fail" = 0 ] && echo "docs commands ok" || exit 1

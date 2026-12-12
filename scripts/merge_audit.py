"""After a merge, list the lines a branch added that are absent from the same file in the result.

A merge can drop an edit without a conflict (the file was moved or became a shim on our side). Run it right after
merging: `python scripts/merge_audit.py <branch> [--ours HEAD^1] [--head HEAD]`. Exit 1 when any line is absent; the
list goes in the merge report. Renamed or reworded lines show up too: read each one, it is a check, not a verdict."""
import argparse
import subprocess
import sys

MIN_LEN = 13  # shorter lines (braces, "else:") match anywhere and say nothing


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")  # .wav diffs are not utf-8


def absent(branch: str, ours: str = "HEAD^1", head: str = "HEAD") -> dict[str, list[str]]:
    mb = git("merge-base", ours, branch)
    if mb.returncode:
        raise SystemExit(f"merge_audit: git merge-base {ours} {branch} failed: {mb.stderr.strip()}")  # never a clean pass
    base = mb.stdout.strip()
    names = git("diff", "--name-only", base, branch)
    if names.returncode:
        raise SystemExit(f"merge_audit: git diff failed: {names.stderr.strip()}")
    out: dict[str, list[str]] = {}
    for path in names.stdout.splitlines():
        added = [ln[1:].strip() for ln in git("diff", "-U0", base, branch, "--", path).stdout.splitlines()
                 if ln.startswith("+") and not ln.startswith("+++")]
        shown = git("show", f"{head}:{path}")
        body = shown.stdout if shown.returncode == 0 else None
        miss = [ln for ln in added if len(ln) >= MIN_LEN and (body is None or ln not in body)]
        if body is None:
            out[path] = ["<file is gone from the result>"]
        elif miss:
            out[path] = miss
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("branch")
    ap.add_argument("--ours", default="HEAD^1")
    ap.add_argument("--head", default="HEAD")
    a = ap.parse_args()
    found = absent(a.branch, a.ours, a.head)
    for path, lines in found.items():
        print(f"{path}: {len(lines)} absent")
        for ln in lines:
            print(f"    {ln[:110]}")
    print(f"{len(found)} file(s) with absent lines")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

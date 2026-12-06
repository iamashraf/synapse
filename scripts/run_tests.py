#!/usr/bin/env python3
"""Run the Python test suite in parallel shards. Usage (docs/testing.md):

    scripts/run_tests.py fast            # everything but @slow, in parallel: the everyday run
    scripts/run_tests.py changed         # only the tests that import what this branch changed
    scripts/run_tests.py full            # every default test incl. @slow: the one pre-merge run
    scripts/run_tests.py full --save-durations   # and rewrite tests/durations.json from this run
    scripts/run_tests.py fast -- -x -k voice   # extra pytest arguments after --

Files are packed into one shard per CPU, longest first, by tests/durations.json (only `full --save-durations`
rewrites it), so the split is the same every run. A shard past --timeout is stopped. Every failed test is then run again on its own, one
after another: passing alone marks it a load flake, failing again marks it real. Real failures listed in
tests/known_failures.txt are reported apart. The summary is printed and kept in results/test-runs/<tier>-<time>/."""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
DURATIONS = TESTS / "durations.json"
KNOWN = TESTS / "known_failures.txt"
DEFAULT_WEIGHT = 3.0  # seconds assumed for a file with no recorded time
# whole-suite inputs: a change here runs the fast tier instead of a mapped subset
EVERYTHING = {"tests/conftest.py", "pytest.ini", "pyproject.toml", "uv.lock", "scripts/run_tests.py"}
IGNORED = re.compile(r"^(docs/|demos/|results/|[^/]+\.md$)")  # prose; a .md under prompts/ or flows/ is data


def default_marks() -> str:
    """The -m expression in pytest.ini's addopts. A second -m replaces it, so every tier extends this one."""
    return re.search(r'-m\s+"([^"]+)"', (ROOT / "pytest.ini").read_text()).group(1)


def python() -> str:
    venv = ROOT / ".venv/bin/python"
    return str(venv) if venv.exists() else sys.executable


# ---------- sharding ----------

def shards(files: list[str], jobs: int) -> list[list[str]]:
    """Longest first, each file to the least loaded shard; ties broken by name, so the split is deterministic."""
    known = json.loads(DURATIONS.read_text()) if DURATIONS.exists() else {}
    weight = {f: known.get(f, DEFAULT_WEIGHT) for f in files}
    bins: list[tuple[float, int, list[str]]] = [(0.0, i, []) for i in range(min(jobs, len(files)))]
    for f in sorted(files, key=lambda f: (-weight[f], f)):
        load, i, b = min(bins)
        b.append(f)
        bins[i] = (load + weight[f], i, b)
    return [b for _, _, b in sorted(bins, key=lambda x: x[1]) if b]


def run_shards(groups: list[list[str]], marks: str, extra: list[str], out: Path, timeout: float) -> dict:
    procs = []
    for i, files in enumerate(groups):
        log = out / f"shard{i}.jsonl"
        env = os.environ | {"SYNAPSE_TEST_LOG": str(log), "PYTHONDONTWRITEBYTECODE": "1"}
        cmd = [python(), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", marks, *extra, *files]
        with open(out / f"shard{i}.out", "w") as fh:
            p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
        procs.append((i, p, time.monotonic()))
    info = {}
    try:
        while procs:
            for item in list(procs):
                i, p, began = item
                took = time.monotonic() - began
                if p.poll() is not None or took > timeout:
                    if p.returncode is None:
                        os.killpg(p.pid, signal.SIGKILL)
                        p.wait()
                        info[i] = {"rc": "timeout", "s": round(took)}
                    else:
                        info[i] = {"rc": p.returncode, "s": round(took)}
                    procs.remove(item)
            time.sleep(0.5)
    finally:  # Ctrl-C or a crash here: each shard has its own session, so stop them explicitly
        for _, p, _ in procs:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
    return info


# ---------- results ----------

def read_results(logs: list[Path]) -> tuple[dict[str, str], dict[str, float]]:
    """outcome per test id (passed, failed, skipped, killed) and seconds per test file (setup + call + teardown)."""
    outcome: dict[str, str] = {}
    secs: dict[str, float] = defaultdict(float)
    for log in logs:
        if not log.exists():
            continue
        for line in log.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:  # a line cut short by a killed shard
                continue
            tid = r["id"]
            if r["when"] == "start":
                outcome.setdefault(tid, "killed")  # replaced once its phases report
                continue
            secs[tid.split("::")[0]] += r["s"]
            if r["outcome"] == "failed":
                outcome[tid] = "failed"
            elif outcome.get(tid) != "failed" and (r["when"] == "call" or r["outcome"] == "skipped"):
                outcome[tid] = r["outcome"]
    return outcome, dict(secs)


def known_failures() -> dict[str, str]:
    """tests/known_failures.txt: `<test id or prefix>  # why`, one per line."""
    if not KNOWN.exists():
        return {}
    rows = (line.split("#", 1) for line in KNOWN.read_text().splitlines() if line.strip() and not line.startswith("#"))
    return {r[0].strip(): (r[1].strip() if len(r) > 1 else "") for r in rows}


def is_known(tid: str, known: dict[str, str]) -> bool:
    return any(tid == k or tid.startswith(k + "[") or tid.startswith(k + "::") for k in known)


def rerun_alone(ids: list[str], marks: str, out: Path, timeout: float) -> dict[str, str]:
    """Each failed test in its own pytest process, one at a time, on a machine this run no longer loads."""
    result = {}
    for n, tid in enumerate(ids):
        log = out / f"rerun{n}.jsonl"
        env = os.environ | {"SYNAPSE_TEST_LOG": str(log), "PYTHONDONTWRITEBYTECODE": "1"}
        with open(out / f"rerun{n}.out", "w") as fh:
            p = subprocess.Popen([python(), "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", marks, tid],
                                 cwd=ROOT, env=env, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                p.wait(timeout=timeout)
            except subprocess.TimeoutExpired:  # the test runs in its own session: its whole group goes
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
            except BaseException:  # Ctrl-C: the same clean-up, then stop
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
                raise
        result[tid] = read_results([log])[0].get(tid, "killed")
    return result


# ---------- changed files ----------

def module_of(path: Path) -> str | None:
    rel = path.relative_to(ROOT)
    if rel.parts[0] == "synapse":
        parts = list(rel.with_suffix("").parts)
        return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
    if rel.parts[0] == "tests" and len(rel.parts) == 2:
        return rel.stem  # test helpers are imported by bare name
    if rel.parts[0] == "scripts" and len(rel.parts) == 2:
        return f"scripts.{rel.stem}"
    return None


def imports(path: Path, mod: str) -> set[str]:
    try:
        tree = ast.parse(path.read_text())
    except (SyntaxError, UnicodeDecodeError):
        return set()
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # relative: resolve against this module's package
                pkg = mod.split(".")[: len(mod.split(".")) - node.level + (path.name == "__init__.py")]
                base = ".".join(pkg + ([base] if base else []))
            names.add(base)
            names.update(f"{base}.{a.name}" for a in node.names)
    with_parents = set()
    for n in names:  # importing a.b.c runs a/__init__ and a/b/__init__ too
        parts = n.split(".")
        with_parents.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))
    return with_parents


def changed_paths(base: str) -> list[str]:
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    since = git("merge-base", base, "HEAD")[0]
    return sorted(set(git("diff", "--name-only", since)) | set(git("ls-files", "--others", "--exclude-standard")))


def tests_for(paths: list[str]) -> list[str] | None:
    """Test files that import a changed module, directly or through other modules. None: run the fast tier."""
    sources = [p for d in ("synapse", "tests", "scripts") for p in (ROOT / d).rglob("*.py") if "node_modules" not in p.parts]
    mods = {p: m for p in sources if (m := module_of(p))}
    importers: dict[str, set[Path]] = defaultdict(set)
    for p, m in mods.items():
        for name in imports(p, m):
            importers[name].add(p)
    texts = {p: p.read_text(errors="ignore") for p in sources}
    seeds: set[Path] = set()
    for rel in paths:
        path = ROOT / rel
        if rel in EVERYTHING:
            print(f"{rel} changed: running the fast tier")
            return None
        if IGNORED.match(rel) or not path.exists():
            continue  # docs, or a deleted file: whatever imported it fails to import and is listed by its own change
        # a module: itself and its importers; data (flows/, prompts/, a fixture) or a script run as a command: the
        # modules and tests that name the file
        named = {p for p, t in texts.items() if rel in t or (path not in mods and path.name in t)}
        if path in mods:
            named.add(path)
        for parent in Path(rel).parents:  # else whatever names its folder (a loader of prompts/<role>/ names "prompts")
            if named or str(parent) == ".":
                break
            named = {p for p, t in texts.items() if re.search(rf"""["'/]{re.escape(str(parent))}["'/]""", t)}
        if not named:
            print(f"{rel} is not imported or named by any test or module: running the fast tier")
            return None
        seeds |= named
    hit, todo = set(seeds), list(seeds)
    while todo:
        for p in importers.get(mods.get(todo.pop(), ""), ()):
            if p not in hit:
                hit.add(p)
                todo.append(p)
    return sorted(str(p.relative_to(ROOT)) for p in hit if p.parent == TESTS and p.name.startswith("test_"))


# ---------- main ----------

def summary(tier, wall, groups, info, outcome, secs, rerun, known, out) -> tuple[str, bool]:
    counts = defaultdict(int)
    for o in outcome.values():
        counts[o] += 1
    bad = sorted(t for t, o in outcome.items() if o in ("failed", "killed"))
    flaky = [t for t in bad if rerun.get(t) == "passed"]
    still = [t for t in bad if rerun.get(t) != "passed"]
    real = [t for t in still if not is_known(t, known)]
    expected = [t for t in still if is_known(t, known)]
    shard_s = [v["s"] for v in info.values()]
    timeouts = [i for i, v in info.items() if v["rc"] == "timeout"]
    crashed = [i for i, v in info.items() if v["rc"] not in (0, 1, 5, "timeout")]
    ok = not real and not crashed and not timeouts  # a stopped shard never ran the files after its stuck test
    lines = [f"# {tier} tier: {'PASS' if ok else 'FAIL'} in {wall:.0f} s wall",
             f"shards {len(groups)}, each {min(shard_s, default=0)}-{max(shard_s, default=0)} s; "
             f"test time {sum(secs.values()):.0f} s",
             "tests: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
             f"failed {len(real)}, known failures {len(expected)}, load flakes {len(flaky)}"]
    for title, ids in (("Failed (failed again alone)", real), ("Known failures", expected),
                       ("Load flakes (failed in the run, passed alone)", flaky)):
        if ids:
            lines += ["", f"## {title}"] + [f"- {t}" for t in ids]
    if timeouts:
        lines += ["", "## Shards stopped at the timeout (their running test is listed as failed; later files never ran)"]
        lines += [f"- shard {i}: {len(groups[i])} files, see shard{i}.out" for i in timeouts]
    if crashed:
        lines += ["", "## Shards that ended with an error (see shardN.out)"] + [f"- shard {i}: rc {info[i]['rc']}"
                                                                              for i in crashed]
    lines += ["", "## Slowest files (s)"] + [f"- {s:7.1f}  {f}" for f, s in sorted(secs.items(), key=lambda x: -x[1])[:10]]
    lines += ["", f"Logs: {out}"]
    text = "\n".join(lines) + "\n"
    (out / "summary.md").write_text(text)
    return text, ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tier", choices=["fast", "changed", "full"])
    ap.add_argument("--jobs", type=int, default=os.cpu_count(), help="parallel shards (default: CPU count)")
    ap.add_argument("--timeout", type=float, default=900, help="seconds before a shard is stopped (default 900)")
    ap.add_argument("--base", default="main", help="changed tier: compare with the merge base of this ref")
    ap.add_argument("--no-rerun", action="store_true", help="do not run failures again alone")
    ap.add_argument("--save-durations", action="store_true",
                    help="full tier: write this run's per-file times to tests/durations.json (commit it to change the split)")
    ap.add_argument("pytest_args", nargs="*", help="after --: passed to every pytest shard")
    a = ap.parse_args()

    marks = default_marks() + ("" if a.tier == "full" else " and not slow")
    files = sorted(str(p.relative_to(ROOT)) for p in TESTS.glob("test_*.py"))
    if a.tier == "changed":
        picked = tests_for(changed_paths(a.base))
        if picked is not None:
            files = picked
            print(f"{len(files)} test files for the changed paths")
        if not files:
            print("nothing to run")
            return 0
    out = ROOT / "results/test-runs" / f"{a.tier}-{time.strftime('%Y%m%d-%H%M%S')}"
    out.mkdir(parents=True)
    groups = shards(files, a.jobs)
    print(f"{a.tier}: {len(files)} files in {len(groups)} shards, -m '{marks}', logs in {out}", flush=True)
    began = time.monotonic()
    info = run_shards(groups, marks, a.pytest_args, out, a.timeout)
    outcome, secs = read_results(sorted(out.glob("shard*.jsonl")))
    bad = sorted(t for t, o in outcome.items() if o in ("failed", "killed"))
    rerun = {} if a.no_rerun or len(bad) > 50 else rerun_alone(bad, marks, out, a.timeout)
    wall = time.monotonic() - began
    if a.save_durations and a.tier == "full" and not a.pytest_args:  # only a complete run sets the split
        DURATIONS.write_text(json.dumps({f: round(s, 1) for f, s in sorted(secs.items())}, indent=0) + "\n")
    text, ok = summary(a.tier, wall, groups, info, outcome, secs, rerun, known_failures(), out)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

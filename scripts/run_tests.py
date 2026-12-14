#!/usr/bin/env python3
"""Run the Python test suite in parallel shards. Usage (docs/4-testing.md):

    scripts/run_tests.py fast            # everything but @slow, in parallel: the everyday run
    scripts/run_tests.py changed         # only the tests that import what this branch changed
    scripts/run_tests.py full            # every default test incl. @slow: the one pre-merge run
    scripts/run_tests.py full --save-durations   # and rewrite tests/durations.json from this run
    scripts/run_tests.py load            # only the @load_sensitive tests, in one process, nothing else running
    scripts/run_tests.py pg              # the files that skip without Postgres, on a throwaway server (needs CALLSTATE_PG_*)
    scripts/run_tests.py fast -- -x -k voice   # extra pytest arguments after --
    scripts/run_tests.py full --compare results/test-runs/<run>   # also fail on a test of that run that passed and no longer does, or whose skip changed

Files are packed into one shard per CPU, longest first, by tests/durations.json (only `full --save-durations`
rewrites it), so the split is the same every run. A shard past --timeout is stopped. Every failed test is then run again on its own, one
after another: passing alone marks it a flake, failing again marks it real. Both fail the run (zero-flake rule: a test
that passes only sometimes is a failing test); the rerun only says which kind it is. The summary is printed and kept in results/test-runs/<tier>-<time>/."""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
DURATIONS = TESTS / "durations.json"
DEFAULT_WEIGHT = 3.0  # seconds assumed for a file with no recorded time
# whole-suite inputs: a change here runs the fast tier instead of a mapped subset
EVERYTHING = {"tests/conftest.py", "pytest.ini", "pyproject.toml", "uv.lock", "scripts/run_tests.py"}
IGNORED = re.compile(r"^(docs/|results/|[^/]+\.md$)")  # prose; a .md under prompts/ or flows/ is data


def default_marks() -> str:
    """The -m expression in pytest.ini's addopts. A second -m replaces it, so every tier extends this one."""
    return re.search(r'-m\s+"([^"]+)"', (ROOT / "pytest.ini").read_text()).group(1)


def load_files() -> list[str]:
    """Test files that hold a @load_sensitive test or take the clock_bound fixture: the load tier runs these and no other tier runs the marked tests."""
    return sorted(str(p.relative_to(ROOT)) for p in TESTS.glob("test_*.py") if "mark.load_sensitive" in p.read_text() or "clock_bound" in p.read_text())


PG_GATES = ("not os.environ.get(\"CALLSTATE_PG_HOST\")", "STORE_BACKENDS=postgres", "Postgres only")  # a file that skips without a server says one of these
PG_RESTARTS = {"tests/test_callstate_pg_faults.py", "tests/test_callstate_pg_live.py"}  # pause or restart the server: run alone, by hand


def pg_files() -> list[str]:
    """Test files that skip without a Postgres server: the pg tier runs them, because the shipped store is Postgres."""
    found = (str(p.relative_to(ROOT)) for p in TESTS.glob("test_*.py") if any(g in p.read_text() for g in PG_GATES))
    return sorted(set(found) - PG_RESTARTS - {"tests/test_run_tests.py"})


def models_present() -> bool:
    """Every models/ file scripts/fetch_models.py downloads (deploy/manifest.toml, not optional) is in place: a partial fetch reads as missing."""
    files = [e["path"] for e in tomllib.loads((ROOT / "deploy" / "manifest.toml").read_text()).get("file", [])
             if e["path"].startswith("models/") and not e.get("optional")]
    return bool(files) and all((ROOT / f).is_file() for f in files)


def python() -> str:
    venv = ROOT / ".venv/bin/python"
    return str(venv) if venv.exists() else sys.executable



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



def rows(logs: list[Path]):
    """Every JSON row the shards logged. A shard that never started has no log; a line cut short by a killed shard is dropped."""
    for log in logs:
        for line in log.read_text().splitlines() if log.exists() else []:
            try:
                yield json.loads(line)
            except ValueError:
                continue


def read_results(logs: list[Path]) -> tuple[dict[str, str], dict[str, float]]:
    """outcome per test id (passed, failed, skipped, xfailed, xpassed, killed) and seconds per test file (setup + call + teardown)."""
    outcome: dict[str, str] = {}
    secs: dict[str, float] = defaultdict(float)
    for r in rows(logs):
        tid = r["id"]
        if r["when"] == "start":
            outcome.setdefault(tid, "killed")  # replaced once its phases report
            continue
        secs[tid.split("::")[0]] += r["s"]
        if r["outcome"] == "failed":
            outcome[tid] = "failed"
        elif outcome.get(tid) != "failed" and (r["when"] == "call" or r["outcome"] == "skipped"):
            # an expected failure is logged as skipped, an unexpected pass as passed: count each apart from real skips and passes
            outcome[tid] = {"skipped": "xfailed", "passed": "xpassed"}.get(r["outcome"], r["outcome"]) if r.get("xfail") else r["outcome"]
    return outcome, dict(secs)


def model_failures(logs: list[Path]) -> set[str]:
    """Ids of the needs_models tests that failed for want of a models/ file (the conftest logs `models_cause` on that row)."""
    return {r["id"] for r in rows(logs) if r.get("models_cause")}


def skip_reasons(logs: list[Path]) -> dict[str, int]:
    """Skipped tests grouped by their reason: a skip that changes reason is a gate that changed, even when the count holds."""
    reasons: dict[str, int] = defaultdict(int)
    for r in rows(logs):
        if r.get("reason") is not None and not r.get("xfail"):
            reasons[r["reason"]] += 1
    return dict(reasons)


MODELS_MISSING = "models missing: run scripts/fetch_models.py"


def outcomes(logs: list[Path]) -> dict[str, list]:
    """[outcome, skip reason or None] per test id: what a later --compare reads back (outcomes.json)."""
    outcome, _ = read_results(logs)
    why = {r["id"]: r["reason"] for r in rows(logs) if r.get("reason") is not None and not r.get("xfail")}
    return {t: [o, why.get(t) if o == "skipped" else None] for t, o in outcome.items()}


def read_baseline(run_dir: Path) -> tuple[dict[str, list], bool]:
    """The outcomes of a finished run: its outcomes.json, or, for a run that wrote none (main's runner), the same read from its shard
    logs, flagged True: those logs hold no skip reason and log an xfail as a skip. Raises ValueError, before any test runs, when neither is there."""
    try:
        return json.loads((run_dir / "outcomes.json").read_text()), False
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        raise ValueError(f"--compare {run_dir}: outcomes.json is unreadable ({e})") from e
    if logs := sorted(run_dir.glob("shard*.jsonl")):
        return outcomes(logs), True
    raise ValueError(f"--compare {run_dir}: needs outcomes.json or the shard*.jsonl logs of a finished run")


def compare_outcomes(before: dict, after: dict, from_logs: bool = False, allow_removed=()) -> tuple[list[str], list[str]]:
    """(changes that fail the run, ids that are new), test by test. A change fails unless the test now passes: passed to failed or
    skipped, xfailed to skipped, a skip whose reason changed, a removed id that no --allow-removed glob names. A new id is listed, not a
    failure. From shard logs a baseline xfail reads as a skip with no reason: skipped to xfailed passes there and reasons are not compared."""
    bad = []
    for t, (was, why) in sorted(before.items()):
        head, bracket, tail = t.partition("[")  # the clock_bound split: name -> name[functional], name[p] -> name[functional-p]
        key = t if t in after else f"{head}[functional{'-' + tail if bracket else ']'}"
        if key not in after:
            if not any(t == g or fnmatch.fnmatchcase(t, g) for g in allow_removed):
                bad.append(f"{t}: {was} -> removed")
            continue
        now, why_now = after[key]
        if now == "passed" or (from_logs and (was, now) == ("skipped", "xfailed")):
            continue
        if now != was:
            bad.append(f"{t}: {was} -> {now}")
        elif was == "skipped" and why is not None and why != why_now:
            bad.append(f"{t}: skip '{why}' -> '{why_now}'")
    return bad, sorted(set(after) - set(before))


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



def summary(tier, wall, groups, info, outcome, secs, rerun, out, reasons=None, compared=None, model_failed=frozenset(), models_absent=False) -> tuple[str, bool]:
    """With models_absent, a test that failed for want of a models/ file is one named bucket (one cause), not a failure of its own;
    any other failure of a needs_models test is a real failure. The run fails only when that bucket is not empty."""
    counts = defaultdict(int)
    for o in outcome.values():
        counts[o] += 1
    bad = sorted(t for t, o in outcome.items() if o in ("failed", "killed"))
    no_models = [t for t in bad if models_absent and t in model_failed]
    bad = [t for t in bad if t not in no_models]
    flaky = [t for t in bad if rerun.get(t) == "passed"]
    still = [t for t in bad if rerun.get(t) != "passed"]
    real = still
    shard_s = [v["s"] for v in info.values()]
    timeouts = [i for i, v in info.items() if v["rc"] == "timeout"]
    crashed = [i for i, v in info.items() if v["rc"] not in (0, 1, 5, "timeout")]
    drift, added = compared or ([], [])
    ok = not bad and not crashed and not timeouts and not drift and not no_models  # a flake fails the run too; a stopped shard never ran the files after its stuck test
    lines = [f"# {tier} tier: {'PASS' if ok else 'FAIL'} in {wall:.0f} s wall",
             f"shards {len(groups)}, each {min(shard_s, default=0)}-{max(shard_s, default=0)} s; "
             f"test time {sum(secs.values()):.0f} s",
             "tests: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())),
             f"failed {len(real)}, flaky {len(flaky)}" + (f", needs models {len(no_models)}" if models_absent else "")]
    if models_absent:
        lines.insert(1, MODELS_MISSING)
    (out / "counts.json").write_text(json.dumps(dict(counts), sort_keys=True) + "\n")
    if reasons:
        lines += ["", "## Skips by reason"] + [f"- {n:5d}  {r}" for r, n in sorted(reasons.items(), key=lambda x: (-x[1], x[0]))]
    if models_absent:
        lines += ["", f"## Tests that need models/ ({len(no_models)}): one cause, counted apart from the failures below"] + [f"- {t}" for t in no_models]
    if drift:
        lines += ["", "## Differs from the baseline run (a test that no longer passes, a changed skip, a removed test)"] + [f"- {d}" for d in drift]
    if added:
        lines += ["", f"## New tests since the baseline run ({len(added)}): listed, not a failure"] + [f"- {t}" for t in added]
    for title, ids in (("Failed (failed again alone)", real),
                       ("Flaky (failed in the run, passed alone): still a failure, fix the cause", flaky)):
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
    ap.add_argument("tier", choices=["fast", "changed", "full", "load", "pg"])
    ap.add_argument("--jobs", type=int, default=os.cpu_count(), help="parallel shards (default: CPU count)")
    ap.add_argument("--timeout", type=float, default=900, help="seconds before a shard is stopped (default 900)")
    ap.add_argument("--base", default="main", help="changed tier: compare with the merge base of this ref")
    ap.add_argument("--compare", type=Path, metavar="RUN_DIR",
                    help="a finished run's folder (results/test-runs/...): fail on any of its tests that passed and no longer does, whose skip changed, or that is gone")
    ap.add_argument("--allow-removed", action="append", default=[], metavar="GLOB", help="--compare: a test id gone on purpose (repeatable)")
    ap.add_argument("--no-rerun", action="store_true", help="do not run failures again alone")
    ap.add_argument("--save-durations", action="store_true",
                    help="full tier: write this run's per-file times to tests/durations.json (commit it to change the split)")
    ap.add_argument("pytest_args", nargs="*", help="after --: passed to every pytest shard")
    a = ap.parse_args()

    baseline = None
    if a.compare:  # read before the run: a bad path fails now, not after the full run
        try:
            baseline = read_baseline(a.compare)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    models_absent = a.tier in ("fast", "full") and not models_present()
    if models_absent:
        print(MODELS_MISSING, file=sys.stderr)
    if a.tier == "pg":
        if not os.environ.get("CALLSTATE_PG_HOST"):
            print("pg tier: set CALLSTATE_PG_HOST and the other CALLSTATE_PG_* keys of a throwaway server (docs/4-testing.md, Running on Postgres)", file=sys.stderr)
            return 2
        os.environ["STORE_BACKENDS"] = "postgres"
        a.jobs = min(a.jobs, 6)  # each running test holds about 4 of the role's 30 connections
    marks = default_marks() + (" and load_sensitive" if a.tier == "load"
                               else " and not load_sensitive" + ("" if a.tier == "full" else " and not slow"))
    files = load_files() if a.tier == "load" else pg_files() if a.tier == "pg" else sorted(str(p.relative_to(ROOT)) for p in TESTS.glob("test_*.py"))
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
    groups = shards(files, 1 if a.tier == "load" else a.jobs)  # load: one process, so nothing of ours competes
    print(f"{a.tier}: {len(files)} files in {len(groups)} shards, -m '{marks}', logs in {out}", flush=True)
    began = time.monotonic()
    info = run_shards(groups, marks, a.pytest_args, out, a.timeout)
    logs = sorted(out.glob("shard*.jsonl"))
    outcome, secs = read_results(logs)
    model_failed = model_failures(logs)
    bad = sorted(t for t, o in outcome.items() if o in ("failed", "killed") and not (models_absent and t in model_failed))  # no rerun fixes a missing file
    rerun = {} if a.no_rerun or len(bad) > 50 else rerun_alone(bad, marks, out, a.timeout)
    wall = time.monotonic() - began
    if a.save_durations and a.tier == "full" and not a.pytest_args:  # only a complete run sets the split
        DURATIONS.write_text(json.dumps({f: round(s, 1) for f, s in sorted(secs.items())}, indent=0) + "\n")
    after = outcomes(logs)
    (out / "outcomes.json").write_text(json.dumps(after, sort_keys=True) + "\n")
    compared = compare_outcomes(baseline[0], after, baseline[1], a.allow_removed) if baseline is not None else None
    text, ok = summary(a.tier, wall, groups, info, outcome, secs, rerun, out, skip_reasons(logs), compared, model_failed, models_absent)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

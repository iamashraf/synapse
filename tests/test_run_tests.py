"""scripts/run_tests.py: the shard split, how results are read back, and the changed-files map."""
import json

import pytest

from scripts import run_tests as rt


def test_shards_are_longest_first_balanced_and_the_same_every_time(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "DURATIONS", tmp_path / "d.json")
    (tmp_path / "d.json").write_text(json.dumps({"a": 10, "b": 6, "c": 5, "d": 1}))
    groups = rt.shards(["d", "c", "b", "a", "new"], 2)
    assert groups == rt.shards(["a", "b", "c", "d", "new"], 2)
    assert sorted(sum(groups, [])) == ["a", "b", "c", "d", "new"]
    assert groups == [["a", "new"], ["b", "c", "d"]]


def test_results_mark_a_test_that_never_reported_as_killed(tmp_path):
    rows = [{"id": "t::ok", "when": "start"}, {"id": "t::ok", "when": "setup", "outcome": "passed", "s": 0.1},
            {"id": "t::ok", "when": "call", "outcome": "passed", "s": 1.0},
            {"id": "t::ok", "when": "teardown", "outcome": "passed", "s": 0.1},
            {"id": "t::bad", "when": "start"}, {"id": "t::bad", "when": "setup", "outcome": "passed", "s": 0},
            {"id": "t::bad", "when": "call", "outcome": "passed", "s": 0},
            {"id": "t::bad", "when": "teardown", "outcome": "failed", "s": 0},
            {"id": "t::skip", "when": "start"}, {"id": "t::skip", "when": "setup", "outcome": "skipped", "s": 0},
            {"id": "t::hung", "when": "start"}, {"id": "t::hung", "when": "setup", "outcome": "passed", "s": 0}]
    (log := tmp_path / "s.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    outcome, secs = rt.read_results([log])
    assert outcome == {"t::ok": "passed", "t::bad": "failed", "t::skip": "skipped", "t::hung": "killed"}
    assert round(secs["t"], 1) == 1.2


@pytest.mark.parametrize("rerun,flaky", [("passed", 1), ("failed", 0)])
def test_a_failure_fails_the_run_even_when_it_passes_alone(rerun, flaky, tmp_path):
    info = {0: {"s": 1, "rc": 1}}
    text, ok = rt.summary("fast", 1, [["tests/test_a.py"]], info, {"t::a": "failed", "t::b": "passed"}, {"t": 1.0}, {"t::a": rerun}, tmp_path)
    assert not ok and f"flaky {flaky}" in text


@pytest.mark.slow
def test_a_changed_module_maps_to_the_tests_that_import_it_through_helpers():
    picked = rt.tests_for(["tests/voice_session.py"])
    assert "tests/test_verify_flow.py" in picked
    assert "tests/test_console_users.py" not in picked
    assert rt.tests_for(["docs/4-testing.md"]) == []
    assert rt.tests_for(["tests/conftest.py"]) is None


def test_a_load_sensitive_test_runs_in_the_load_tier_and_in_no_other():
    """The marker is registered (--strict-markers), the load tier collects every marked test, and the tiers' expression leaves them out."""
    import subprocess
    import sys

    def collect(marks):
        out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-m", marks, *rt.load_files()],
                             cwd=rt.ROOT, capture_output=True, text=True).stdout
        return {line for line in out.splitlines() if "::" in line}
    load, rest = collect(rt.default_marks() + " and load_sensitive"), collect(rt.default_marks() + " and not load_sensitive")
    assert load and load.isdisjoint(rest)


def test_an_expected_failure_and_a_skip_count_apart(tmp_path):
    rows = [{"id": "t::x", "when": "call", "outcome": "skipped", "s": 0, "xfail": True},
            {"id": "t::s", "when": "setup", "outcome": "skipped", "s": 0, "reason": "needs postgres"},
            {"id": "t::s2", "when": "setup", "outcome": "skipped", "s": 0, "reason": "needs postgres"},
            {"id": "t::up", "when": "call", "outcome": "passed", "s": 0, "xfail": True},
            {"id": "t::ok", "when": "call", "outcome": "passed", "s": 0}]
    (log := tmp_path / "s.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    outcome, _ = rt.read_results([log])
    assert outcome == {"t::x": "xfailed", "t::s": "skipped", "t::s2": "skipped", "t::up": "xpassed", "t::ok": "passed"}
    assert rt.skip_reasons([log]) == {"needs postgres": 2}


BEFORE = {"t::p": ["passed", None], "t::s": ["skipped", "gate"], "t::x": ["xfailed", None], "t::f": ["failed", None], "t::gone": ["passed", None]}


def test_compare_goes_by_test_id_and_a_new_test_is_listed_not_failed():
    assert rt.compare_outcomes(BEFORE, BEFORE) == ([], [])
    assert rt.compare_outcomes(BEFORE, {**BEFORE, "t::new": ["passed", None]}) == ([], ["t::new"])
    better = {**BEFORE, "t::s": ["passed", None], "t::x": ["passed", None], "t::f": ["passed", None]}
    assert rt.compare_outcomes(BEFORE, better) == ([], [])  # a test that now passes is no loss
    worse = {"t::p": ["skipped", "gate"], "t::s": ["skipped", "other gate"], "t::x": ["skipped", "x"], "t::f": ["failed", None], "t::new": ["failed", None]}
    assert rt.compare_outcomes(BEFORE, worse) == (["t::gone: passed -> removed", "t::p: passed -> skipped", "t::s: skip 'gate' -> 'other gate'",
                                                   "t::x: xfailed -> skipped"], ["t::new"])
    assert rt.compare_outcomes(BEFORE, worse, allow_removed=["t::go*"])[0][0] == "t::p: passed -> skipped"
    assert rt.compare_outcomes(BEFORE, {**BEFORE, "t::p": ["failed", None]})[0] == ["t::p: passed -> failed"]


def test_compare_follows_the_clock_bound_rename_and_matches_an_exact_bracketed_id():
    before = {"t::a": ["passed", None], "t::b[p]": ["passed", None], "t::c": ["passed", None], "t::d[500-boom]": ["passed", None],
              "t::e": ["passed", None], "t::f": ["passed", None]}
    after = {"t::a[functional]": ["passed", None], "t::b[functional-p]": ["failed", None], "t::c[functional]": ["skipped", "x"]}
    bad, new = rt.compare_outcomes(before, after, allow_removed=["t::d[500-boom]", "t::e"])
    assert bad == ["t::b[p]: passed -> failed", "t::c: passed -> skipped", "t::f: passed -> removed"]  # a renamed test is compared, a moved one stays removed
    assert new == ["t::a[functional]", "t::b[functional-p]", "t::c[functional]"]


def main_style_baseline(tmp_path, rows):
    """A run folder as main's runner leaves it: shard logs with id and outcome per phase, no reason, no xfail flag, no json."""
    (d := tmp_path / "main-run").mkdir()
    (d / "shard0.jsonl").write_text("".join(json.dumps(dict(zip(("id", "when", "outcome", "s"), r))) + "\n" for r in rows))
    (d / "shard0.out").write_text("")
    return d


def test_a_baseline_without_json_is_read_from_its_shard_logs(tmp_path):
    d = main_style_baseline(tmp_path, [("t::p", "call", "passed", 0), ("t::s", "setup", "skipped", 0), ("t::x", "call", "skipped", 0)])
    before, from_logs = rt.read_baseline(d)
    assert from_logs and before == {"t::p": ["passed", None], "t::s": ["skipped", None], "t::x": ["skipped", None]}
    now = {"t::p": ["passed", None], "t::s": ["skipped", "gate"], "t::x": ["xfailed", None], "t::new": ["passed", None]}
    assert rt.compare_outcomes(before, now, from_logs) == ([], ["t::new"])  # main logs an xfail as a skip, with no reason
    assert rt.compare_outcomes(before, now)[0] == ["t::x: skipped -> xfailed"]  # allowed only for a baseline read from main's logs
    assert rt.compare_outcomes(before, {**now, "t::p": ["failed", None]}, from_logs)[0] == ["t::p: passed -> failed"]


def test_the_pg_tier_runs_the_postgres_gated_files_and_not_the_ones_that_restart_the_server():
    files = rt.pg_files()
    assert {"tests/test_callstate_pg_constraints.py", "tests/test_callstate_graph_engine.py", "tests/test_callstate_pg_primitives.py"} <= set(files)
    assert not {"tests/test_callstate_pg_faults.py", "tests/test_callstate_pg_live.py"} & set(files)
    assert "tests/test_run_tests.py" not in files


def test_the_pg_tier_refuses_to_start_without_a_server(monkeypatch, capsys):
    monkeypatch.delenv("CALLSTATE_PG_HOST", raising=False)
    monkeypatch.setattr("sys.argv", ["run_tests.py", "pg"])
    assert rt.main() == 2
    assert "CALLSTATE_PG_HOST" in capsys.readouterr().err


PROBE = ("import pytest\n\ndef test_ok():\n    pass\n\ndef test_skip():\n    pytest.skip('gate')\n\n"
         "@pytest.mark.xfail(reason='known')\ndef test_xfail():\n    assert False\n\n"
         "@pytest.mark.needs_models\ndef test_models():\n    pass\n")


def probe_run(d, source):
    """A real pytest run of `source` with tests/conftest.py as its plugin: the log it writes is what the shards write."""
    import os
    import subprocess
    import sys
    (d / "test_probe.py").write_text(source)
    log = d / "probe.jsonl"
    env = os.environ | {"SYNAPSE_TEST_LOG": str(log), "PYTHONPATH": f"{rt.TESTS}:{rt.ROOT}"}
    subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "conftest", "-W", "ignore", "test_probe.py"],
                   cwd=d, env=env, capture_output=True, text=True, timeout=300, check=False)
    return log


@pytest.fixture(scope="module")
def probe_log(tmp_path_factory):
    return probe_run(tmp_path_factory.mktemp("probe"), PROBE)


# three needs_models tests that fail: only the first fails for want of a models/ file
MODELS_PROBE = ("import pytest\n\n@pytest.mark.needs_models\ndef test_model_file():\n    open('/nowhere/models/x.onnx')\n\n"
                "@pytest.mark.needs_models\ndef test_code_bug():\n    raise ValueError('bad shape from models/x.onnx')\n\n"
                "@pytest.mark.needs_models\ndef test_other_file():\n    open('/nowhere/other.txt')\n")


@pytest.fixture(scope="module")
def models_probe_log(tmp_path_factory):
    return probe_run(tmp_path_factory.mktemp("models_probe"), MODELS_PROBE)


def test_what_the_conftest_logs_reads_back_as_pass_skip_xfail_and_a_skip_reason(probe_log):
    outcome, _ = rt.read_results([probe_log])
    assert {k.split("::")[1]: v for k, v in outcome.items()} == {"test_ok": "passed", "test_skip": "skipped", "test_xfail": "xfailed", "test_models": "passed"}
    assert rt.skip_reasons([probe_log]) == {"gate": 1}  # the xfail is not a skip
    assert rt.model_failures([probe_log]) == set()  # test_models passed


def test_only_a_missing_models_file_is_logged_as_the_cause(models_probe_log):
    """A needs_models test that fails for any other reason (a code bug, another missing file) is a real failure."""
    outcome, _ = rt.read_results([models_probe_log])
    assert set(outcome.values()) == {"failed"} and len(outcome) == 3
    assert {t.split("::")[1] for t in rt.model_failures([models_probe_log])} == {"test_model_file"}


def run_main(monkeypatch, tmp_path, probe_log, *argv, models=True):
    """rt.main() with the shards replaced by the probe's real log; returns (exit code, shards started)."""
    import shutil
    root = tmp_path / f"repo{len(list(tmp_path.glob('repo*')))}"  # a run folder is named by the second: one repo per call
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "tests" / "test_probe.py").write_text("")
    started = []

    def shards_ran(groups, marks, extra, out, timeout):
        started.append(groups)
        shutil.copy(probe_log, out / "shard0.jsonl")
        return {0: {"rc": 1, "s": 1}}
    for name, value in (("ROOT", root), ("TESTS", root / "tests"), ("DURATIONS", root / "d.json")):
        monkeypatch.setattr(rt, name, value)
    monkeypatch.setattr(rt, "run_shards", shards_ran)
    monkeypatch.setattr(rt, "models_present", lambda: models)
    monkeypatch.setattr(rt, "default_marks", lambda: "not claude")
    monkeypatch.setattr("sys.argv", ["run_tests.py", *argv])
    return rt.main(), started


def run_dir(root):
    """The one run folder run_main made under this repo."""
    (d,) = (root / "results" / "test-runs").iterdir()
    return d


def test_compare_passes_against_its_own_outcomes_and_fails_on_a_lost_pass_or_skip_reason(monkeypatch, tmp_path, probe_log, capsys):
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--no-rerun")[0] == 0
    first = run_dir(tmp_path / "repo0")
    kept = json.loads((first / "outcomes.json").read_text())
    assert {k.split("::")[1]: v for k, v in kept.items()} == {"test_ok": ["passed", None], "test_skip": ["skipped", "gate"],
                                                             "test_xfail": ["xfailed", None], "test_models": ["passed", None]}
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(first), "--no-rerun")[0] == 0
    ok_id = next(k for k in kept if k.endswith("::test_ok"))
    skip_id = next(k for k in kept if k.endswith("::test_skip"))
    (moved := tmp_path / "moved").mkdir()
    (moved / "outcomes.json").write_text(json.dumps({**kept, skip_id: ["skipped", "old gate"], "gone::test": ["passed", None]}))
    capsys.readouterr()
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(moved), "--no-rerun")[0] == 1
    out = capsys.readouterr().out
    assert f"{skip_id}: skip 'old gate' -> 'gate'" in out and "gone::test: passed -> removed" in out
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(moved), "--allow-removed", "gone::*", "--no-rerun")[0] == 1
    (moved / "outcomes.json").write_text(json.dumps({**kept, "gone::test": ["passed", None]}))
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(moved), "--allow-removed", "gone::*", "--no-rerun")[0] == 0
    (moved / "outcomes.json").write_text(json.dumps({k: v for k, v in kept.items() if k != ok_id}))
    capsys.readouterr()
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(moved), "--no-rerun")[0] == 0  # a new test passes the gate
    assert f"New tests since the baseline run (1)" in (out := capsys.readouterr().out) and ok_id in out.split("## New tests")[1]


def test_compare_against_main_s_shard_logs(monkeypatch, tmp_path, probe_log, capsys):
    """main's runner writes no json and logs an xfail as a skip: its run folder is still a baseline."""
    ids = {k.split("::")[1]: k for k in rt.read_results([probe_log])[0]}
    rows = [(ids["test_ok"], "call", "passed", 0), (ids["test_skip"], "setup", "skipped", 0), (ids["test_xfail"], "call", "skipped", 0)]
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(main_style_baseline(tmp_path, rows)), "--no-rerun")[0] == 0
    assert ids["test_models"] in capsys.readouterr().out.split("## New tests")[1]
    lost = [(ids["test_ok"], "call", "passed", 0), ("tests/test_old.py::test_gone", "call", "passed", 0)]
    (tmp_path / "main-run" / "shard0.jsonl").write_text("".join(json.dumps(dict(zip(("id", "when", "outcome", "s"), r))) + "\n" for r in lost))
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(tmp_path / "main-run"), "--no-rerun")[0] == 1


def test_a_missing_baseline_stops_the_run_before_any_test_starts(monkeypatch, tmp_path, probe_log, capsys):
    code, started = run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(tmp_path / "nope"))
    assert code == 2 and started == [] and "outcomes.json" in capsys.readouterr().err
    (old := tmp_path / "old").mkdir()
    (old / "counts.json").write_text(json.dumps({"passed": 2}))  # counts alone say nothing per test
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(old)) == (2, [])
    (old / "outcomes.json").write_text("{not json")
    assert run_main(monkeypatch, tmp_path, probe_log, "fast", "--compare", str(old)) == (2, [])


def failing(ids):
    return {t: "failed" for t in ids}


def test_failures_that_need_models_are_one_named_bucket_apart_from_the_real_failures(tmp_path):
    info = {0: {"s": 1, "rc": 1}}
    outcome = {"t::a": "passed", "t::real": "failed", **failing(f"t::m{i}" for i in range(3))}
    needs = frozenset(f"t::m{i}" for i in range(3)) | {"t::a"}
    text, ok = rt.summary("full", 1, [["t.py"]], info, outcome, {"t": 1.0}, {"t::real": "failed"}, tmp_path, None, None, needs, True)
    assert not ok and text.count(rt.MODELS_MISSING) == 1 and rt.MODELS_MISSING == "models missing: run scripts/fetch_models.py"
    assert "failed 1, flaky 0, needs models 3" in text
    failed = text.split("## Failed")[1].split("##")[0]
    assert "t::real" in failed and "t::m0" not in failed
    assert text.count("t::m0") == 1  # listed once, as a group
    only, ok = rt.summary("full", 1, [["t.py"]], info, failing(["t::m0"]), {"t": 1.0}, {}, tmp_path, None, None, needs, True)
    assert not ok and "failed 0," in only and "## Failed" not in only
    clean, ok = rt.summary("full", 1, [["t.py"]], {0: {"s": 1, "rc": 0}}, {"t::a": "passed"}, {"t": 1.0}, {}, tmp_path, None, None, needs, True)
    assert ok and rt.MODELS_MISSING in clean  # absent models alone do not fail a run that selected no test needing them
    present, ok = rt.summary("full", 1, [["t.py"]], info, failing(["t::m0"]), {"t": 1.0}, {"t::m0": "failed"}, tmp_path, None, None, needs, False)
    assert not ok and rt.MODELS_MISSING not in present and "t::m0" in present.split("## Failed")[1]  # models present: a real failure


def test_the_run_checks_for_models_once_up_front_and_does_not_rerun_what_a_missing_file_fails(monkeypatch, tmp_path, models_probe_log, capsys):
    reran = []
    monkeypatch.setattr(rt, "rerun_alone", lambda ids, *a: reran.extend(ids) or {t: "failed" for t in ids})
    code, started = run_main(monkeypatch, tmp_path, models_probe_log, "full", models=False)
    out, err = capsys.readouterr()
    assert code == 1 and started and rt.MODELS_MISSING in err
    assert sorted(t.split("::")[1] for t in reran) == ["test_code_bug", "test_other_file"]
    assert "failed 2, flaky 0, needs models 1" in out
    failed = out.split("## Failed")[1].split("##")[0]
    assert "test_code_bug" in failed and "test_other_file" in failed and "test_model_file" not in failed


def test_models_are_present_only_when_every_file_the_fetch_downloads_is_there(monkeypatch, tmp_path):
    """scripts/fetch_models.py fetches each manifest file that is not optional; a partial fetch reads as missing."""
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "manifest.toml").write_text(
        '[[file]]\nname = "a"\npath = "models/a.onnx"\n\n[[file]]\nname = "b"\npath = "models/b/c.json"\n\n'
        '[[file]]\nname = "opt"\npath = "models/opt.whl"\noptional = true\n\n[[file]]\nname = "hub"\npath = "~/.cache/hub/x"\n')
    assert not rt.models_present()  # no models/
    (tmp_path / "models" / "b").mkdir(parents=True)
    assert not rt.models_present()  # empty
    (tmp_path / "models" / "a.onnx").write_text("x")
    (tmp_path / "models" / "x.part").write_text("x")
    assert not rt.models_present()  # partial
    (tmp_path / "models" / "b" / "c.json").write_text("x")
    assert rt.models_present()  # the optional file and the file outside models/ are not needed


def test_every_test_file_that_skips_for_want_of_postgres_is_in_the_pg_tier():
    """pg_files() finds the files by the words of their skip reasons: a skip that names Postgres in new words is caught here."""
    import re
    in_tier = set(rt.pg_files()) | rt.PG_RESTARTS
    named = {str(p.relative_to(rt.ROOT)) for p in rt.TESTS.glob("test_*.py") if p.name != "test_run_tests.py"
             and re.search(r"skip.*(postgres|CALLSTATE_PG)|(postgres|CALLSTATE_PG).*reason=", p.read_text(), re.I)}
    assert named and named <= in_tier, sorted(named - in_tier)


def test_every_bounded_postgres_test_runs_in_a_ci_step_on_a_postgres_server():
    """load.yml has no server, so the bounded (load_sensitive) runs of the files that skip without Postgres run in a workflow step
    of their own: in a job with CALLSTATE_PG_HOST, and with STORE_BACKENDS=postgres (without it they skip and the step passes for nothing)."""
    import os
    import shlex
    import subprocess
    import sys

    import yaml

    def collect(args):
        out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args],
                             cwd=rt.ROOT, capture_output=True, text=True, timeout=300, env=os.environ | {"STORE_BACKENDS": "postgres"}).stdout
        return {line for line in out.splitlines() if "::" in line}
    wanted = collect(["-m", rt.default_marks() + " and load_sensitive", *sorted(set(rt.pg_files()) & set(rt.load_files()))])
    assert wanted
    selected = set()
    for workflow in (rt.ROOT / ".github" / "workflows").glob("*.yml"):
        for job in yaml.safe_load(workflow.read_text())["jobs"].values():
            for step in job.get("steps", []):
                env = {**job.get("env", {}), **step.get("env", {})}
                if "-m pytest" in step.get("run", "") and env.get("STORE_BACKENDS") == "postgres" and env.get("CALLSTATE_PG_HOST"):
                    args = shlex.split(step["run"])
                    selected |= collect([a for a in args[args.index("pytest") + 1:] if a != "-q"])  # a second -q lists files, not ids
    assert wanted <= selected, sorted(wanted - selected)

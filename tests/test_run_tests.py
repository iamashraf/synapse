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

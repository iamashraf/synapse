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
    assert groups == [["a", "new"], ["b", "c", "d"]]  # 13 against 12 (a file with no time weighs 3)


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


def test_known_failures_match_a_test_its_cases_or_its_file():
    known = {"tests/test_a.py::test_x": "", "tests/test_b.py": ""}
    assert rt.is_known("tests/test_a.py::test_x[1]", known) and rt.is_known("tests/test_b.py::test_y", known)
    assert not rt.is_known("tests/test_a.py::test_xy", known)


@pytest.mark.slow  # parses every module in the tree
def test_a_changed_module_maps_to_the_tests_that_import_it_through_helpers():
    picked = rt.tests_for(["tests/voice_session.py"])
    assert "tests/test_verify_flow.py" in picked  # through verify_harness, not a direct import
    assert "tests/test_console_users.py" not in picked
    assert rt.tests_for(["docs/testing.md"]) == []
    assert rt.tests_for(["tests/conftest.py"]) is None  # whole-suite input: the fast tier

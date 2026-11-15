"""Offline tests of scripts/preflight_demo3 against tests/fake_stack.py. Named mutants are the tests whose name starts with `mutant_`:
each one breaks the preflight in the way its name says, and the test fails if the preflight lets it through."""
import pytest

from scripts import preflight_demo3 as p
from scripts.preflight import Report
from tests import fake_stack as fs


def verdicts(env):
    r = Report()
    p.check(env, r)
    return {s: v for s, v, _ in r.rows}, r


def test_a_healthy_stack_has_no_fail_and_unbuilt_features_are_not_yet():
    with fs.serve() as env:
        got, _ = verdicts(env)
    assert "FAIL" not in got.values(), got
    assert got["Langfuse viewer seeded"] == "NOT YET"
    assert got["registered connector tool active"] == "PASS" and got["grounded answer path (search returns a cited passage)"] == "PASS"


def test_mutant_fail_reported_as_pass_rbac_leak():
    with fs.serve({"/api/alerts": (200, {})}) as env:  # agent and admin may now read alerts: the matrix must say FAIL
        got, _ = verdicts(env)
    assert got["RBAC agent GET /api/alerts -> 403"] == "FAIL" and got["RBAC admin GET /api/alerts -> 403"] == "FAIL"


@pytest.mark.parametrize("over,name", [
    ({("supervisor", "/api/routing/mode"): (200, {"mode": 9})}, "routing_mode readable"),
    ({("supervisor", "/api/queue/overview"): (503, {})}, "supervisor monitor /api/queue/overview"),
    ({"/healthz": (200, {"passages": 0})}, "knowledge corpus loaded"),
    ({("POST", "/search"): (200, {"status": "no_answer", "passages": []})}, "grounded answer path (search returns a cited passage)"),
    ({"/api/public/health": (500, {})}, "Langfuse reachable"),
], ids=["routing", "monitor", "corpus", "ungrounded", "langfuse"])
def test_mutant_fail_reported_as_pass_each_broken_prerequisite(over, name):
    with fs.serve(over) as env:
        got, _ = verdicts(env)
    assert got[name] == "FAIL", got


def test_mutant_fail_reported_as_pass_console_down_and_bad_login():
    with fs.serve({"/api/health": (503, {})}) as env:
        assert verdicts(env)[0]["console healthy"] == "FAIL"
    with fs.serve({("login", ""): True}) as env:
        assert verdicts(env)[0]["sign in as admin"] == "FAIL"


def test_a_missing_roster_is_a_fail_with_the_seed_hint():
    with fs.serve() as env:
        env["roster"] += ".gone"
        got, r = verdicts(env)
    assert got["seed roster has admin, supervisor and agent"] == "FAIL" and "stack.sh seed" in r.rows[1][2]


def test_mutant_not_yet_treated_as_fail_exit_code(capsys):
    with fs.serve({("admin", "/api/tools"): (200, {"items": [{"name": "balance", "connector": None, "state": "active"}]})}) as env:
        env.update(studio=None, caller=None, knowledge=None)
        got, _ = verdicts(env)
        assert {"NOT YET"} <= set(got.values()) and "FAIL" not in got.values()
        assert p.run(env) == 0  # NOT YET alone never fails the run
        assert p.run(env, strict=True) == 1  # only --strict does
    with fs.serve({"/api/health": (503, {})}) as env:
        assert p.run(env) == 1


def test_mutant_secret_printed(capsys):
    with fs.serve({"/api/alerts": (200, {"password": fs.PW})}) as env:  # a FAIL path with the secret in the body
        p.run(env)
        env_text = capsys.readouterr().out
    assert fs.PW not in env_text and fs.TOKEN not in env_text


def test_selftest_mode_runs_offline_and_exits_zero(capsys):
    assert p.main(["--selftest"]) == 0
    assert "FAIL" not in capsys.readouterr().out.replace("0 FAIL", "")

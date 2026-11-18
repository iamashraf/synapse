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


# ---- demo3-preflight-r2: scenarios 1, 2, 7b, 11, the body-print survivor, knowledge with no host port ----
import json  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

def scen(compose_text=None, tmp_path=None, flows_root=None):
    r = Report()
    env = {"compose": []}
    if compose_text is not None:
        f = tmp_path / "c.yaml"
        f.write_text(compose_text)
        env["compose"] = [str(f)]
    if flows_root is not None:
        env["flows_root"] = str(flows_root)
    p.scenarios(env, r)
    return {s: v for s, v, _ in r.rows}, r


def test_scenarios_on_the_repo_cover_builtin_tools_handoff_voice_and_engine():
    got, _ = scen()
    assert "FAIL" not in got.values(), got
    assert any(k.startswith("scenario 1 ") and v == "PASS" for k, v in got.items())
    assert got["scenario 2 specialists defined"] == "PASS" and got["scenario 7b tier table lets a voice match count"] == "PASS"
    assert got["scenario 11 FLOW_ENGINE valid"] == "NOT YET"  # no compose given: unset means direct


def test_scenario_flags_read_from_compose(tmp_path):
    got, _ = scen('  SYNAPSE_VOICE_AS_STRONG: "1"\n  ESCALATION_HUMANS: "1"\n  FLOW_ENGINE: langgraph\n', tmp_path)
    assert got["scenario 7b SYNAPSE_VOICE_AS_STRONG on in the demo compose"] == "PASS"
    assert got["scenario 2 ESCALATION_HUMANS on in the demo compose"] == "PASS" and got["scenario 11 FLOW_ENGINE valid"] == "PASS"


def test_mutant_bad_engine_reported_as_pass(tmp_path):
    got, _ = scen("  FLOW_ENGINE: langgrph\n", tmp_path)
    assert got["scenario 11 FLOW_ENGINE valid"] == "FAIL"


def test_mutant_missing_flows_reported_as_pass(tmp_path):
    got, _ = scen(tmp_path=tmp_path, flows_root=tmp_path)  # no flow folders: unbuilt is NOT YET, never PASS
    assert not any(k.startswith("scenario 1 ") and v == "PASS" for k, v in got.items())
    assert "NOT YET" in got.values() and "FAIL" not in got.values()


def test_mutant_response_body_printed_on_connector_check(capsys):
    leak = {"name": "fx_rate", "connector": "bank-fx", "state": "active", "auth": fs.PW, "note": fs.TOKEN}
    with fs.serve({("admin", "/api/tools"): (200, {"items": [leak]}), "/healthz": (200, {"passages": 3, "token": fs.TOKEN}),
                   ("POST", "/search"): (200, {"status": "ok", "passages": [{"document": "d", "text": fs.PW}]})}) as env:
        p.run(env)
    out = capsys.readouterr().out
    assert fs.PW not in out and fs.TOKEN not in out


def test_knowledge_checked_through_exec_when_there_is_no_host_port():
    seen = []

    def runner(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"status": "ok", "passages": 12}), "")

    with fs.serve() as env:
        env.update(knowledge=None, knowledge_exec="podman exec -T knowledge", exec_runner=runner)
        got, _ = verdicts(env)
    assert got["knowledge corpus loaded (via exec)"] == "PASS" and seen[0][:3] == ["podman", "exec", "-T"]


def test_mutant_exec_failure_or_empty_corpus_reported_as_pass():
    for rc, out in ((1, ""), (0, json.dumps({"passages": 0})), (0, "not json")):
        with fs.serve() as env:
            env.update(knowledge=None, knowledge_exec="x", exec_runner=lambda c, **k: subprocess.CompletedProcess(c, rc, out, ""))
            assert verdicts(env)[0]["knowledge corpus loaded (via exec)"] == "FAIL", (rc, out)
    with fs.serve() as env:
        env.update(knowledge=None, knowledge_exec="x", exec_runner=lambda c, **k: (_ for _ in ()).throw(FileNotFoundError()))
        assert verdicts(env)[0]["knowledge corpus loaded (via exec)"] == "FAIL"


def test_every_demo_path_scenario_is_a_check_or_a_named_fixme():
    from pathlib import Path
    spec = (Path(__file__).parent.parent / "e2e/tests/demo3.spec.mjs").read_text()
    for needle in ("voice opt-in", "chat verification", "caller page", "turn-taking", "tools-registry-r2", "mtls-pin-r"):
        assert needle in spec  # 7a 7d 6 12 1b 10: fixme titles carry their branch
    with fs.serve() as env:
        env["compose"] = []
        got, _ = verdicts(env)
        s, _ = scen()
    names = " ".join(list(got) + list(s))
    for needle in ("RBAC", "routing_mode", "supervisor monitor", "knowledge corpus", "Langfuse", "scenario 1 ", "scenario 2 ", "scenario 7b", "scenario 11"):
        assert needle in names, needle


def test_mutant_no_specialists_reported_as_pass(monkeypatch):
    monkeypatch.setattr(p.specialists, "names", lambda: frozenset())
    assert scen()[0]["scenario 2 specialists defined"] == "FAIL"


def test_login_accepts_only_the_real_204_no_body():
    with fs.serve() as env:  # the fake answers login like the console: 204, empty body
        assert verdicts(env)[0]["sign in as admin"] == "PASS"
    with fs.serve({("login", "status"): 200}) as env:
        assert verdicts(env)[0]["sign in as admin"] == "FAIL"


def test_mutant_login_treated_as_200_only_fails_the_selftest(monkeypatch):
    def only_200(base, name, password):
        c = p.httpx.Client()
        st, _ = p.call(c, "POST", f"{base}/api/login", json={"username": name, "password": password})
        return c if st == 200 else None
    monkeypatch.setattr(p, "login", only_200)
    assert p.main(["--selftest"]) != 0


def test_login_sends_origin_equal_to_the_console_base_url():
    with fs.serve() as env:
        assert verdicts(env)[0]["sign in as admin"] == "PASS"
        assert p.login(env["console"], "nobody", "x") is None
        assert fs.login_status(env["console"], origin=None) == 403
        assert fs.login_status(env["console"], origin="http://evil.example") == 403
        assert fs.login_status(env["console"], origin=env["console"]) == 401  # passes the Origin gate, then bad credentials


def test_mutant_login_without_origin_header_fails_the_selftest(monkeypatch):
    def no_origin(base, name, password):
        c = p.httpx.Client()
        st, _ = p.call(c, "POST", f"{base}/api/login", json={"username": name, "password": password}, headers={"origin": ""})
        return c if st == 204 else None
    monkeypatch.setattr(p, "login", no_origin)
    assert p.main(["--selftest"]) != 0


@pytest.mark.parametrize("argv", [["--bogus"], ["junk"], ["--selftest", "--bogus"], ["--strict", "x"]])
def test_unknown_args_fail_closed_exit_2_and_run_nothing(argv, monkeypatch, capsys):
    monkeypatch.setattr(p, "run", lambda *a, **k: pytest.fail("a run started"))
    assert p.main(argv) == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_spec_takes_204_login_csrf_from_api_me_and_gates_the_write():
    spec = (Path(__file__).parent.parent / "e2e/tests/demo3.spec.mjs").read_text()
    assert "toBe(204)" in spec and "/api/me" in spec and ".csrf" in spec and "(await r.json()).csrf" not in spec
    assert "DEMO3_ALLOW_WRITES" in spec

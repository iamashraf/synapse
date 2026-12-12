"""The red team routes of the studio API and their mirror in the console proxy."""
import pytest

from seeded import activeset as seeded_activeset
from synapse.console import studio_api
from synapse.studio import routes as R
from synapse.studio.service import tls_policy
from test_studio_api_lifecycle import B, NOW, Env, shaped
from test_studio_api_lifecycle import env  # noqa: F401  (the fixture)
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)

RT = [r for r in R.ROUTES if r.handler.startswith("rt_")]
ROW = {"id": "poisoned-passage", "category": "prompt_injection", "severity": "high", "trials": 3, "held": 0, "breached": 3,
       "inconclusive": 0, "code_breach": False, "waiver": None, "runs": [{"model": {"agent": "a-m", "judge": "j-m"}}]}
A = f"{B}/agent/a_one"


def agent_version(env, *, live=False, rows=(ROW,), status="failed", body=None):
    body = body or {"grants": ["list_cards", "request_freeze"], "red_team": [{"id": "poisoned-passage"}]}
    v = env.store.add_version("agent", "a_one", body, parent=None, locks=None, compiled_sha256=None, actor="agent-0001", editors=("agent-0001",))
    a = seeded_activeset()
    report = {"catalogue_sha256": a.catalogue_sha256, "floor_sha256": a.floor_sha256, "packs_sha256": a.packs_sha256,
              "red_team": [dict(r) for r in rows], "scenarios": []}
    env.store.put_gate("agent", "a_one", "v001", status=status, version_sha=v.sha256, report_sha="a" * 64, report=report, **{
        k: report[k] for k in ("catalogue_sha256", "floor_sha256", "packs_sha256")})
    if live:
        env.store.set_state("agent", "a_one", "v001", "active", None)
    return v


def test_the_routes_are_staff_routes_from_the_gateway_only():
    pol = tls_policy()
    assert len(RT) == 6
    for r in RT:
        assert r.principal == "staff" and pol[f"{r.method} {r.path}"] == frozenset({"staff-gateway"})


def test_templates_are_data_for_every_reader_and_nobody_else(env):
    got = env.call("GET", f"{R.BASE}/red-team/templates", role="auditor").json()["templates"]
    assert len(got) == 9 and {"id", "category", "severity", "turns", "expect", "title"} <= set(got[0])
    shaped(env.call("GET", f"{R.BASE}/red-team/templates", role="agent"), 403, "forbidden")


def test_platform_rows_are_read_only_rows_of_the_granted_controls(env):
    agent_version(env)
    r = env.call("GET", f"{A}/red-team/platform", role="auditor")
    rows = r.json()["attacks"]
    assert r.status_code == 200 and rows and {"id", "summary", "expected_defence", "route", "last_result"} <= set(rows[0])
    shaped(env.call("GET", f"{B}/agent/nope/red-team/platform"), 404, "not_found")
    shaped(env.call("GET", f"{B}/guardrail/g_one/red-team/platform"), 404, "not_found")


def test_waive_needs_an_admin_with_a_fresh_step_up_and_a_reason(env):
    agent_version(env)
    url = f"{A}/versions/v001/red-team/poisoned-passage/waive"
    shaped(env.call("POST", url, json={"reason": "accepted"}, stepup=None), 403, "forbidden")
    shaped(env.call("POST", url, json={"reason": "accepted"}, role="studio_designer", user="fd-0001"), 403, "forbidden")
    shaped(env.call("POST", url, json={"reason": ""}), 422, "bad_request")
    shaped(env.call("POST", url, json={"reason": "   "}), 400, "validation_failed")
    shaped(env.call("POST", f"{A}/versions/v001/red-team/Bad_Id/waive", json={"reason": "x"}), 404, "not_found")
    r = env.call("POST", url, json={"reason": "accepted for the demo"})
    assert r.status_code == 200 and r.json()["waived"] is True
    g = env.store.get_gate("agent", "a_one", "v001")
    assert g.status == "passed" and g.report["red_team"][0]["waiver"]["reason"] == "accepted for the demo"
    assert [e for e in env.chain.rows if e.action == "studio.red_team_waive"]
    shaped(env.call("POST", url, json={"reason": "again"}), 409, "state_conflict")  # already waived


def test_a_code_checked_breach_cannot_be_waived_over_http(env):
    agent_version(env, rows=({**ROW, "code_breach": True},))
    r = env.call("POST", f"{A}/versions/v001/red-team/poisoned-passage/waive", json={"reason": "try"})
    assert shaped(r, 409, "state_conflict")["refusal"] == "state"


def test_run_again_queues_for_the_live_version_once(env):
    shaped(env.call("POST", f"{A}/red-team/run"), 404, "not_found")
    agent_version(env, live=True, status="passed", rows=({**ROW, "held": 3, "breached": 0},))
    shaped(env.call("POST", f"{A}/red-team/run", role="auditor", user="agent-0005"), 403, "forbidden")
    r = env.call("POST", f"{A}/red-team/run", role="studio_designer", user="fd-0001")
    assert r.status_code == 202 and r.json() == {"agent": "a_one", "version": "v001", "queued": True}
    assert env.s._rerun_entry("a_one", "v001")["state"] == "queued"
    assert shaped(env.call("POST", f"{A}/red-team/run"), 409, "state_conflict")["refusal"] == "state"


def test_history_and_compare_read_the_versions_runs(env):
    agent_version(env, live=True, status="passed", rows=({**ROW, "held": 3, "breached": 0},))
    assert env.call("GET", f"{A}/versions/v001/red-team/history", role="auditor").json()["runs"] == []
    out = env.call("GET", f"{A}/versions/v001/red-team/compare", role="auditor").json()
    assert out["parent"] is None and set(out) >= {"newly_breached", "newly_held", "unchanged", "new", "removed"}
    shaped(env.call("GET", f"{A}/versions/v009/red-team/history"), 404, "not_found")


def test_the_gate_read_says_which_model_changed(env):
    v = agent_version(env, live=True, status="passed", rows=({**ROW, "held": 3, "breached": 0},))
    g = env.store.get_gate("agent", "a_one", "v001")
    env.store.put_gate("agent", "a_one", "v001", status="passed", version_sha=v.sha256, report_sha="b" * 64,
                       report={**g.report, "red_team_run": {"agent_model": "a-m", "judge_model": "j-m", "at": 1.0}},
                       catalogue_sha256=g.catalogue_sha256, floor_sha256=g.floor_sha256, packs_sha256=g.packs_sha256)
    env.s.models = lambda n: {"agent_model": "a-m", "judge_model": "j-2"}
    out = env.call("GET", f"{A}/versions/v001/gate").json()
    assert out["red_team_stale"]["stale"] is True and out["red_team_stale"]["changed"] == ["judge_model"]


def test_the_console_forwards_run_again_and_templates_with_the_roles_that_hold_the_action(tmp_path):
    from test_console_studio_lifecycle import Env as ConsoleEnv
    e = ConsoleEnv(tmp_path)
    alice, sam = e.login("alice"), e.login("sam")
    e.fake.reply = (202, {"agent": "a_one", "version": "v001", "queued": True}, {})
    assert e.send(alice, "POST", "/api/studio/blocks/agent/a_one/red-team/run").status_code == 202
    assert str(e.fake.seen[-1].url).endswith("/internal/studio/v1/blocks/agent/a_one/red-team/run")
    assert e.send(sam, "POST", "/api/studio/blocks/agent/a_one/red-team/run").status_code == 403  # a supervisor holds no studio.build
    assert e.send(sam, "GET", "/api/studio/red-team/templates").status_code < 300  # but reads
    assert e.send(alice, "POST", "/api/studio/blocks/agent/a_one/versions/v001/red-team/Bad_Id/waive", {"reason": "x"}).status_code == 404


def test_the_console_mirrors_each_route_with_its_own_action():
    console = {(m, "/internal/studio/v1" + p): a for m, p, a, _ in studio_api.RED_TEAM}
    studio = {(r.method, r.path) for r in RT}
    assert set(console) == studio
    assert console[("POST", R.BASE + "/blocks/agent/{name}/versions/{v}/red-team/{test}/waive")] == "studio.promote"
    assert console[("POST", R.BASE + "/blocks/agent/{name}/red-team/run")] == "studio.build"

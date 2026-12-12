"""GET /api/calls/{id}/actions: supervisor only, three fields per act, one audit row per session and call, closed audit reasons."""
import asyncio

import httpx
import pytest

from console_fixtures import CALL, CALL2, calls_env
from synapse.console import calls_api
from synapse.console.audit import JsonlAudit
from synapse.console.callstate_client import CallStateDown, HttpCallState
from synapse.console.routes_table import ROUTES

ITEMS = [{"at": "2026-11-22T10:01:02Z", "action": "freeze_card", "outcome": "done"},
         {"at": "2026-11-22T10:02:00Z", "action": "order_card", "outcome": "refused"}]


def env_with(tmp_path, items=ITEMS):
    env = calls_env(tmp_path)
    env.cs.start()
    env.cs.actions[CALL] = {"items": items, "truncated": False}
    return env


def test_supervisor_reads_actions_and_the_view_is_audited(tmp_path):
    env = env_with(tmp_path)
    r = env.sup.get(f"/api/calls/{CALL}/actions")
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": ITEMS, "truncated": False}
    row = env.audit.rows[-1]
    assert (row["action"], row["outcome"], row["reason"], row["call_id"]) == ("calls.watch", "success", "ok", CALL)


def test_agent_gets_403(tmp_path):
    env = env_with(tmp_path)
    assert env.agent.get(f"/api/calls/{CALL}/actions").status_code == 403
    assert env.cs.requests == []


def test_bad_id_never_reaches_call_state(tmp_path):
    env = env_with(tmp_path)
    assert env.sup.get("/api/calls/xyz/actions").status_code == 404
    assert env.cs.requests == []


def test_unknown_call_404(tmp_path):
    env = calls_env(tmp_path)
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 404


def test_only_real_acts_pass_the_call_actions_view(tmp_path):
    ok = [{"at": "2026-11-22T10:03:00Z", "action": "tool.write", "outcome": "done"},
          {"at": "2026-11-22T10:03:30Z", "action": "tool.confirm", "outcome": "refused"}]
    drop = [{"at": "2026-11-22T10:04:00Z", "action": "open_dispute", "outcome": "done"},
            {"at": "2026-11-22T10:04:30Z", "action": "handoff", "outcome": "refused"},
            {"at": "2026-11-22T10:05:00Z", "action": "bad name!", "outcome": "done"}]
    env = env_with(tmp_path, ITEMS + ok + drop)
    r = env.sup.get(f"/api/calls/{CALL}/actions")
    assert r.status_code == 200 and r.json()["items"] == ITEMS + ok


def test_a_runtime_tool_name_is_still_a_valid_action_name_for_corrections_and_approvals():
    from synapse.console.reviews_api import ReviewAction
    assert ReviewAction(tool="open_dispute", at=1, outcome="done").tool == "open_dispute"
    with pytest.raises(ValueError):
        ReviewAction(tool="bad name!", at=1, outcome="done")


def test_extra_fields_never_pass(tmp_path):
    env = env_with(tmp_path, [{**ITEMS[0], "card_id": "CARD-0001-A", "customer_id": "C0001"}])
    assert "CARD-0001-A" not in env.sup.get(f"/api/calls/{CALL}/actions").text


def test_outage_503_audited(tmp_path):
    env = env_with(tmp_path)
    env.cs.down = True
    r = env.sup.get(f"/api/calls/{CALL}/actions")
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    row = env.audit.rows[-1]
    assert (row["action"], row["reason"]) == ("calls.watch", "upstream_down")


def test_audit_failure_is_503_and_returns_nothing(tmp_path):
    env = env_with(tmp_path)
    env.audit.fail = True
    r = env.sup.get(f"/api/calls/{CALL}/actions")
    assert r.status_code == 503 and "freeze_card" not in r.text


def watches(env):
    return [r for r in env.audit.rows if r["action"] == "calls.watch"]


def test_a_poll_after_the_first_view_is_not_audited_again(tmp_path):
    env = env_with(tmp_path)
    env.cs.call_refusals_map[CALL] = {"items": [], "truncated": False}
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 200
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 200
    assert env.sup.get(f"/api/calls/{CALL}/refusals").status_code == 200
    assert len(watches(env)) == 1


def test_another_session_and_another_call_are_each_audited(tmp_path):
    env = env_with(tmp_path)
    env.cs.actions[CALL2] = {"items": [], "truncated": False}
    env.cs.start(CALL2)
    env.sup.get(f"/api/calls/{CALL}/actions")
    env.sup.get(f"/api/calls/{CALL2}/actions")
    env.session("sam").get(f"/api/calls/{CALL}/actions")
    rows = watches(env)
    assert [r["call_id"] for r in rows] == [CALL, CALL2, CALL]
    assert all(set(r) == set(rows[0]) for r in rows) and not any("sid" in k for k in rows[0])


def test_a_failed_audit_write_is_503_and_the_next_view_is_audited(tmp_path):
    env = env_with(tmp_path)
    env.audit.fail = True
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 503
    env.audit.fail = False
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 200
    assert [r["reason"] for r in watches(env)] == ["ok"]


def test_an_evicted_view_is_audited_again(tmp_path, monkeypatch):
    monkeypatch.setattr(calls_api, "SEEN_MAX", 1)
    env = env_with(tmp_path)
    env.cs.actions[CALL2] = {"items": [], "truncated": False}
    env.cs.start(CALL2)
    for call in (CALL, CALL2, CALL):
        env.sup.get(f"/api/calls/{call}/actions")
    assert [r["call_id"] for r in watches(env)] == [CALL, CALL2, CALL]


def test_reasons_are_in_the_real_writer(tmp_path):
    w = JsonlAudit(tmp_path / "a.jsonl", lambda: 0.0)
    w.write(1, "calls.watch", "/api/calls/x/actions", "failure", reason="upstream_down")
    w.write(1, "calls.watch", "/api/calls/x/actions", "success", reason="ok")


def test_client_calls_the_actions_route():
    seen = []

    def handler(req):
        seen.append((req.url.path, req.headers.get("x-staff-token")))
        return httpx.Response(200, json={"items": [], "truncated": False})
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(handler)))
    assert asyncio.run(cs.call_actions(CALL)) == {"items": [], "truncated": False}
    assert seen == [(f"/staff/calls/{CALL}/actions", "t" * 40)]


def test_route_table_lists_actions():
    assert ("GET", "/api/calls/{call_id}/actions", "calls.watch") in ROUTES

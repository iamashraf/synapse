"""GET /api/calls/{id}/refusals: supervisor only (calls.watch), three fields per row, one audit row per view."""
import asyncio

import httpx

from console_fixtures import CALL, PW, calls_env
from synapse.console.callstate_client import HttpCallState
from synapse.console.routes_table import ROUTES

ITEMS = [{"at": "2026-11-22T10:01:02Z", "action": "chat_verify_start", "outcome": "refused"},
         {"at": "2026-11-22T10:02:00Z", "action": "handoff", "outcome": "refused"}]


def env_with(tmp_path, items=ITEMS):
    env = calls_env(tmp_path)
    env.cs.start()
    env.cs.call_refusals_map[CALL] = {"items": items, "truncated": False}
    return env


def test_gating(tmp_path):
    env = env_with(tmp_path)
    env.app.state.ctx.users.add_user("x-su", PW, "superuser")
    su = env.session("x-su")
    assert env.sup.get(f"/api/calls/{CALL}/refusals").status_code == 200
    env.cs.requests.clear()
    for c in (env.agent, env.admin, su):
        assert c.get(f"/api/calls/{CALL}/refusals").status_code == 403
    assert env.cs.requests == []


def test_shape_and_unknown_action_dropped(tmp_path):
    env = env_with(tmp_path, ITEMS + [{"at": "2026-11-22T10:03:00Z", "action": "freeze_card", "outcome": "refused"},
                                      {"at": "2026-11-22T10:04:00Z", "action": "otp_verify", "outcome": "allowed"}])
    r = env.sup.get(f"/api/calls/{CALL}/refusals")
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": ITEMS, "truncated": False}


def test_the_guard_lock_row_passes(tmp_path):
    lock = {"at": "2026-11-22T10:05:00Z", "action": "guard_lock", "outcome": "refused"}
    r = env_with(tmp_path, ITEMS + [lock]).sup.get(f"/api/calls/{CALL}/refusals")
    assert r.status_code == 200 and r.json()["items"] == ITEMS + [lock]


def test_extra_upstream_fields_never_leave(tmp_path):
    env = env_with(tmp_path, [{**ITEMS[0], "customer_id": "C0001", "reason": "no match", "call_ref": "7e8f90"}])
    r = env.sup.get(f"/api/calls/{CALL}/refusals")
    assert r.status_code == 200 and set(r.json()["items"][0]) == {"at", "action", "outcome"}
    assert "customer_id" not in r.text and "C0001" not in r.text and "reason" not in r.text and "no match" not in r.text


def test_bad_id_404(tmp_path):
    env = env_with(tmp_path)
    assert env.sup.get("/api/calls/xyz/refusals").status_code == 404
    assert env.sup.get(f"/api/calls/{'b' * 32}/refusals").status_code == 404  # unknown call
    assert env.cs.requests[-1] == ("refusals", "b" * 32) and ("refusals", "xyz") not in env.cs.requests


def test_upstream_down_503(tmp_path):
    env = env_with(tmp_path)
    env.cs.down = True
    r = env.sup.get(f"/api/calls/{CALL}/refusals")
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and "1234" not in r.text
    row = env.audit.rows[-1]
    assert (row["action"], row["reason"], row["call_id"]) == ("calls.watch", "upstream_down", CALL)


def test_one_audit_row_per_read(tmp_path):
    env = env_with(tmp_path)
    before = len(env.audit.rows)
    env.sup.get(f"/api/calls/{CALL}/refusals")
    rows = env.audit.rows[before:]
    assert [(r["action"], r["outcome"], r["reason"], r["call_id"]) for r in rows] == [("calls.watch", "success", "ok", CALL)]


def test_audit_failure_is_503_and_returns_nothing(tmp_path):
    env = env_with(tmp_path)
    env.audit.fail = True
    r = env.sup.get(f"/api/calls/{CALL}/refusals")
    assert r.status_code == 503 and "chat_verify_start" not in r.text


def test_client_calls_both_routes():
    seen = []

    def handler(req):
        seen.append((req.url.path, dict(req.url.params), req.headers.get("x-staff-token")))
        if req.url.path.endswith("/missing/refusals"):
            return httpx.Response(404, json={})
        return httpx.Response(200, json={"items": [], "truncated": False})
    cs = HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(handler)))
    assert asyncio.run(cs.call_refusals(CALL)) == {"items": [], "truncated": False}
    assert asyncio.run(cs.call_refusals("missing")) is None
    assert asyncio.run(cs.refusals(500)) == {"items": [], "truncated": False}
    assert seen == [(f"/staff/calls/{CALL}/refusals", {}, "t" * 40), ("/staff/calls/missing/refusals", {}, "t" * 40),
                    ("/staff/refusals", {"limit": "500"}, "t" * 40)]


def test_route_table_lists_refusals():
    assert ("GET", "/api/calls/{call_id}/refusals", "calls.watch") in ROUTES

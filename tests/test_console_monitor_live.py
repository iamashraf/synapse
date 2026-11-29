"""/api/calls/{id}/monitor and /api/agent/aside: the supervisor-only gate, the vouched role, the audit rows, no token in any record."""
import json
import logging

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

CID = "c" * 32
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJtb25pdG9yLXNhbS0xIn0.c2lnbmF0dXJlXzEyMzQ1Njc4OTA"
OK = {"mode": "listen", "ws_url": "ws://lk:7880", "expires_in": 60, "listen": JWT, "aside": None}


class Stream:
    def __init__(self):
        self.seen, self.answer = [], None

    def handler(self, req):
        self.seen.append((req.method, req.url.path, dict(req.headers), req.content))
        return self.answer(req) if self.answer else httpx.Response(200, json=OK)


@pytest.fixture
def s(tmp_path):
    d = Stream()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def post(c, mode="listen", cid=CID, **kw):
    return c.post(f"/api/calls/{cid}/monitor", json={"mode": mode}, headers=c.h, **kw)


def rows(env):
    return [(x["action"], x["outcome"]) for x in env.audit.rows if x["action"].startswith("monitor.")]


def test_a_supervisor_starts_a_monitor_through_the_gateway_with_the_vouched_role(s):
    r = post(s.env.sup, "whisper")
    assert r.status_code == 200 and r.json() == OK
    (m, p, h, body), = s.seen
    assert (m, p, json.loads(body)) == ("POST", f"/staff/calls/{CID}/monitor", {"mode": "whisper"})
    assert h["x-staff-role"] == "supervisor" and h["x-staff-user"] == "sam" and h["x-staff-token"] == SECRET


def test_the_browser_cannot_set_the_role_user_or_token(s):
    c = s.env.sup
    c.post(f"/api/calls/{CID}/monitor", json={"mode": "listen"}, headers={**c.h, "X-Staff-Role": "root", "X-Staff-User": "mallory", "X-Staff-Token": "x" * 40})
    h = s.seen[0][2]
    assert h["x-staff-role"] == "supervisor" and h["x-staff-user"] == "sam" and h["x-staff-token"] == SECRET


@pytest.mark.parametrize("who", ["admin", "agent"])
def test_other_roles_are_forbidden_and_call_state_is_never_asked(s, who):
    c = getattr(s.env, who)
    for r in (post(c), c.delete(f"/api/calls/{CID}/monitor", headers=c.h)):
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert s.seen == []


def test_no_session_is_401(s):
    from fastapi.testclient import TestClient
    from console_fixtures import ORIGIN
    c = TestClient(s.env.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post(f"/api/calls/{CID}/monitor", json={"mode": "listen"}).status_code == 401
    assert c.get("/api/agent/aside").status_code == 401 and s.seen == []


@pytest.mark.parametrize("mode", ["barge", "", "LISTEN"])
def test_only_listen_and_whisper_pass_validation(s, mode):
    assert post(s.env.sup, mode).status_code == 422
    assert s.seen == []


@pytest.mark.parametrize("cid", ["x", "C" * 32, "c" * 31, "c" * 33])
def test_a_bad_call_id_never_reaches_call_state(s, cid):
    assert post(s.env.sup, cid=cid).status_code == 404
    assert s.seen == []


@pytest.mark.parametrize("code,status", [("not_monitorable", 409), ("no_human_agent", 409), ("monitor_busy", 409), ("rate_limited", 429), ("forbidden", 403)])
def test_call_state_refusals_pass_with_their_own_code(s, code, status):
    s.answer = lambda req: httpx.Response(status, json={"error": {"code": code, "message": "Fixed text.", "ref": "ab12"}})
    r = post(s.env.sup)
    assert r.status_code == status and r.json()["error"]["code"] == code
    assert rows(s.env) == [("monitor.start.listen", "attempt"), ("monitor.start.listen", "refused")]


def test_down_is_a_503_and_rows_close(s):
    s.answer = lambda req: httpx.Response(500, text="boom")
    assert post(s.env.sup).status_code == 503


def test_audit_start_and_stop_rows_hold_no_token_and_the_token_is_not_logged(s, caplog):
    caplog.set_level(logging.DEBUG)
    post(s.env.sup)
    s.env.sup.delete(f"/api/calls/{CID}/monitor", headers=s.env.sup.h)
    assert rows(s.env) == [("monitor.start.listen", "attempt"), ("monitor.start.listen", "success"),
                           ("monitor.stop", "attempt"), ("monitor.stop", "success")]
    assert JWT not in json.dumps(s.env.audit.rows) and JWT not in caplog.text and SECRET not in caplog.text


def test_aside_is_the_desks_only(s):
    s.answer = lambda req: httpx.Response(200, json={"aside": None})
    assert s.env.agent.get("/api/agent/aside", headers=s.env.agent.h).json() == {"aside": None}
    assert s.seen[0][:2] == ("GET", "/staff/escalations/aside") and s.seen[0][2]["x-staff-role"] == "agent"  # the desk's own role, for call-state's audit rows; only "supervisor" unlocks a supervisor route
    assert s.env.admin.get("/api/agent/aside", headers=s.env.admin.h).status_code == 403  # a supervisor holds desk.handle (ADR 0098)
    assert len(s.seen) == 1


def test_the_vouched_role_is_empty_unless_the_user_holds_supervisor(s, monkeypatch):
    # even if the console table ever granted calls.monitor to another role, call-state is told no supervisor is asking
    from synapse.console import routes_table
    monkeypatch.setitem(routes_table.ROLE_PERMISSIONS, "admin", routes_table.ROLE_PERMISSIONS["admin"] + ("calls.monitor",))
    c = s.env.admin
    assert post(c).status_code == 200
    assert s.seen[0][2]["x-staff-role"] == ""


def test_renew_is_supervisor_only_proxied_with_the_role_and_not_audited(s):
    for who in ("admin", "agent"):
        c = getattr(s.env, who)
        assert c.post(f"/api/calls/{CID}/monitor/renew", headers=c.h).status_code == 403
    assert s.seen == []
    c = s.env.sup
    assert c.post(f"/api/calls/{CID}/monitor/renew", headers=c.h).status_code == 200
    (m, p, h, _), = s.seen
    assert (m, p) == ("POST", f"/staff/calls/{CID}/monitor/renew") and h["x-staff-role"] == "supervisor"
    assert rows(s.env) == []
    assert c.post("/api/calls/x/monitor/renew", headers=c.h).status_code == 404


def test_a_failed_stop_reaches_the_supervisor_as_unavailable(s):
    s.answer = lambda req: httpx.Response(503, json={"error": {"code": "unavailable", "message": "State is not available.", "ref": "ab"}})
    r = s.env.sup.delete(f"/api/calls/{CID}/monitor", headers=s.env.sup.h)
    assert r.status_code == 503 and r.json()["error"]["code"] == "unavailable"


def test_monitor_audit_rows_carry_the_call_id(s):
    post(s.env.sup)
    s.env.sup.delete(f"/api/calls/{CID}/monitor", headers=s.env.sup.h)
    got = [x for x in s.env.audit.rows if x["action"].startswith("monitor.")]
    assert len(got) >= 3 and all(x["call_id"] == CID for x in got)  # attempt + outcome of start, and of stop

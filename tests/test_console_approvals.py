"""/api/approvals and /api/calls/{id}/coach: the console's proxy to call-state's staff review and coach routes. The console
authorises (approvals.decide for agents and supervisors, calls.coach for supervisors), vouches the role, checks CSRF, and
writes an attempt and an outcome row for every decision; bodies are closed codes and handles only."""
import json

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

RID, CID = "0123456789abcdef", "c" * 32


class CS:
    def __init__(self):
        self.seen = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append((req.method, req.url.path, dict(req.headers), json.loads(req.content) if req.content else None))
        if req.url.path == "/staff/approvals":
            return httpx.Response(200, json={"approvals": [], "server_time": 1.0})
        return httpx.Response(200, json={"id": RID, "state": "approved"})


@pytest.fixture
def cs(tmp_path):
    d = CS()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def rows(env, prefix):
    return [(x["action"], x["outcome"]) for x in env.audit.rows if x["action"].startswith(prefix)]


def test_an_agent_lists_claims_and_decides_with_its_own_name_and_role(cs):
    a = cs.env.agent
    assert a.get("/api/approvals", headers=a.h).status_code == 200
    assert a.post(f"/api/approvals/{RID}/claim", json={"version": 1}, headers=a.h).status_code == 200
    assert a.post(f"/api/approvals/{RID}/decide", json={"outcome": "edit", "version": 2, "card": "card-2"}, headers=a.h).status_code == 200
    paths = [(m, p) for m, p, _, _ in cs.seen]
    assert paths == [("GET", "/staff/approvals"), ("POST", f"/staff/approvals/{RID}/claim"), ("POST", f"/staff/approvals/{RID}/decide")]
    assert all(h["x-staff-id"] == "agent-0001" and h["x-staff-role"] == "agent" and h["x-staff-token"] == SECRET for _, _, h, _ in cs.seen)
    assert cs.seen[-1][3] == {"outcome": "edit", "version": 2, "card": "card-2"}
    assert rows(cs.env, "approval.") == [("approval.claim", "attempt"), ("approval.claim", "success"),
                                         ("approval.edit", "attempt"), ("approval.edit", "success")]


def test_a_supervisor_is_vouched_as_supervisor_and_may_coach(cs):
    s = cs.env.sup
    assert s.get("/api/approvals", headers=s.h).status_code == 200
    assert s.post(f"/api/calls/{CID}/coach", json={"code": "calm_and_brief"}, headers=s.h).status_code == 200
    assert [h["x-staff-role"] for _, _, h, _ in cs.seen] == ["supervisor", "supervisor"]
    assert cs.seen[-1][1] == f"/staff/calls/{CID}/coach" and rows(cs.env, "call.coach") == [("call.coach", "attempt"), ("call.coach", "success")]


@pytest.mark.parametrize("body", [{"code": "say something nice"}, {"code": "calm_and_brief", "text": "x"}, {}])
def test_coach_takes_a_closed_code_only(cs, body):
    s = cs.env.sup
    assert s.post(f"/api/calls/{CID}/coach", json=body, headers=s.h).status_code == 422
    assert cs.seen == []


def test_roles_and_csrf(cs):
    a, admin = cs.env.agent, cs.env.admin
    assert a.post(f"/api/calls/{CID}/coach", json={"code": "calm_and_brief"}, headers=a.h).status_code == 403  # agents do not coach
    assert admin.get("/api/approvals", headers=admin.h).status_code == 403
    assert a.post(f"/api/approvals/{RID}/claim", json={"version": 1}).status_code == 403  # no CSRF token
    assert cs.seen == []


@pytest.mark.parametrize("path,body", [("/api/approvals/nothex/claim", {"version": 1}),
                                       (f"/api/approvals/{RID}/decide", {"outcome": "approve", "version": 1, "card": "4111 1111"}),
                                       (f"/api/approvals/{RID}/decide", {"outcome": "maybe", "version": 1}),
                                       (f"/api/approvals/{RID}/claim", {"version": 0})])
def test_a_bad_id_or_body_never_reaches_call_state(cs, path, body):
    a = cs.env.agent
    assert a.post(path, json=body, headers=a.h).status_code in (404, 422)
    assert cs.seen == []


def test_call_states_own_refusal_and_coach_answers_reach_the_browser_as_themselves(tmp_path):
    """Built from call-state's real answers (staff_escalation._fail, the coach route's JSON), not a fake 200."""
    from synapse.callstate.staff_escalation import _fail

    def handler(req):
        if req.url.path.endswith("/coach"):
            return httpx.Response(200, json={"ok": True})
        r = _fail("conflict")
        return httpx.Response(r.status_code, content=r.body, headers={"content-type": "application/json"})
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(handler))
    env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    a, s = env.agent, env.sup
    r = a.post(f"/api/approvals/{RID}/claim", json={"version": 1}, headers=a.h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert s.post(f"/api/calls/{CID}/coach", json={"code": "check_in"}, headers=s.h).status_code == 200

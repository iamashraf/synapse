"""/api/calls/{id}/end: calls.end only (supervisors), the vouched role sent by the console, one attempt and one outcome row naming
the supervisor, call-state's refusals passed with their own code."""
import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console import routes_table
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

CID = "c" * 32


class Stream:
    def __init__(self):
        self.seen, self.answer = [], None

    def handler(self, req):
        self.seen.append((req.method, req.url.path, dict(req.headers)))
        return self.answer(req) if self.answer else httpx.Response(200, json={"call_id": CID, "state": "ended"})


@pytest.fixture
def s(tmp_path):
    d = Stream()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def post(c, cid=CID):
    return c.post(f"/api/calls/{cid}/end", headers=c.h)


def rows(env):
    return [(x["action"], x["outcome"], x["call_id"]) for x in env.audit.rows if x["action"] == "calls.end"]


def test_only_the_supervisor_role_holds_calls_end():
    assert [r for r, p in routes_table.ROLE_PERMISSIONS.items() if "calls.end" in p] == ["supervisor"]


def test_a_supervisor_ends_a_call_with_the_vouched_role_and_name_and_two_audit_rows(s):
    r = post(s.env.sup)
    assert r.status_code == 200 and r.json() == {"call_id": CID, "state": "ended"}
    (m, p, h), = s.seen
    assert (m, p) == ("POST", f"/staff/calls/{CID}/end")
    assert h["x-staff-role"] == "supervisor" and h["x-staff-id"] == "sup-0001" and h["x-staff-token"] == SECRET
    assert rows(s.env) == [("calls.end", "attempt", CID), ("calls.end", "success", CID)]


@pytest.mark.parametrize("who", ["agent", "admin"])
def test_an_agent_or_an_admin_cannot_end_a_call_and_call_state_is_never_asked(s, who):
    r = post(getattr(s.env, who))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden" and s.seen == []


@pytest.mark.parametrize("code,status", [("end_refused", 409), ("end_forbidden", 403)])
def test_call_states_refusals_pass_with_their_own_code(s, code, status):
    s.answer = lambda req: httpx.Response(status, json={"error": {"code": code, "message": "x", "ref": "a" * 12}})
    r = post(s.env.sup)
    assert (r.status_code, r.json()["error"]["code"]) == (status, code)
    assert rows(s.env) == [("calls.end", "attempt", CID), ("calls.end", "refused", CID)]


def test_a_malformed_call_id_is_refused_without_asking_call_state(s):
    r = post(s.env.sup, "not-an-id")
    assert (r.status_code, r.json()["error"]["code"]) == (409, "end_refused") and s.seen == []

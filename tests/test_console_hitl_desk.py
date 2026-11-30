"""The console hop for HITL phases 3 and 4: the hand-back's optional closed summary, the correction read and write. Bodies are
closed codes and handles; the role is the console's own; call-state's refusals pass with their code; one attempt and outcome row."""
import json

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

CID, EID = "c" * 32, "a" * 12
SUMMARY = {"disposition": "resolved", "done": ["card_freeze"], "todo": ["card_replacement"], "mood": "calm", "identity_checked": True}


class Stream:
    def __init__(self):
        self.seen, self.answer = [], None

    def handler(self, req):
        self.seen.append((req.method, req.url.path, dict(req.headers), req.content))
        return self.answer(req) if self.answer else httpx.Response(200, json={"ok": True})


@pytest.fixture
def s(tmp_path):
    d = Stream()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def test_the_hand_back_summary_goes_through_unchanged_and_no_body_stays_no_body(s):
    c = s.env.agent
    assert c.post(f"/api/agent/escalations/{EID}/end", headers=c.h, json=SUMMARY).status_code == 200
    assert c.post(f"/api/agent/escalations/{EID}/end", headers=c.h).status_code == 200
    (m, p, _, body), (_, _, _, empty) = s.seen
    assert (m, p, json.loads(body)) == ("POST", f"/staff/escalations/{EID}/hand_back", SUMMARY)
    assert not empty


@pytest.mark.parametrize("bad", [{**SUMMARY, "done": ["tell them it is frozen"]}, {**SUMMARY, "disposition": "transferred"},
                                 {**SUMMARY, "note": "x"}, {**SUMMARY, "identity_checked": "yes"}])
def test_a_summary_off_the_closed_lists_never_reaches_call_state(s, bad):
    c = s.env.agent
    assert c.post(f"/api/agent/escalations/{EID}/end", headers=c.h, json=bad).status_code == 422
    assert s.seen == []


@pytest.mark.parametrize("who,role", [("agent", "agent"), ("sup", "supervisor")])
def test_agent_and_supervisor_correct_with_their_vouched_role(s, who, role):
    c = getattr(s.env, who)
    assert c.get(f"/api/calls/{CID}/correction", headers=c.h).status_code == 200
    r = c.post(f"/api/calls/{CID}/correct", headers=c.h, json={"field": "card", "value": "card-2", "current": "card-1"})
    assert r.status_code == 200
    (_, p1, h1, _), (_, p2, h2, body) = s.seen
    assert (p1, p2) == (f"/staff/calls/{CID}/correction", f"/staff/calls/{CID}/correct")
    assert h1["x-staff-role"] == h2["x-staff-role"] == role
    assert json.loads(body) == {"field": "card", "value": "card-2", "current": "card-1"}
    acts = [(x["outcome"], x["call_id"]) for x in s.env.audit.rows if x["action"] == "call.correct"]
    assert acts == [("attempt", CID), ("success", CID)]


@pytest.mark.parametrize("body", [{"field": "tier", "value": "card-2", "current": "card-1"},
                                  {"field": "card", "value": "4111111111111111", "current": "card-1"},
                                  {"field": "card", "value": "card-2"}])
def test_a_bad_correction_never_reaches_call_state(s, body):
    c = s.env.agent
    assert c.post(f"/api/calls/{CID}/correct", headers=c.h, json=body).status_code == 422
    assert s.seen == []


def test_admin_cannot_correct_and_a_refusal_passes_with_its_code(s):
    assert s.env.admin.post(f"/api/calls/{CID}/correct", headers=s.env.admin.h,
                            json={"field": "card", "value": "card-2", "current": "card-1"}).status_code == 403
    s.answer = lambda req: httpx.Response(409, json={"error": {"code": "conflict", "message": "Fixed text.", "ref": "ab12"}})
    c = s.env.agent
    r = c.post(f"/api/calls/{CID}/correct", headers=c.h, json={"field": "card", "value": "card-2", "current": "card-1"})
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")

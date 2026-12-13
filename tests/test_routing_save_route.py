"""PUT /staff/routing saves the queues through Engine.save_routing; the console's /api/routing proxies it."""
import copy
import json

import httpx
import pytest

from console_fixtures import SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState
from test_staff_escalation import World  # noqa: F401  (fixture helpers)

PATH = "/staff/routing"
Q = {"qid": "cards", "name": "Cards", "skills": ["cards"], "hours": "always", "tz": "UTC",
     "priority": 1, "ring_s": 20, "max_wait_s": 180, "sl_target_s": 30, "wrapup_s": 120}
DOC = {"queues": [Q, {**Q, "qid": "general", "name": "General", "skills": [], "priority": 0}],  # the store lists by qid
       "queue_map": {"front_door": "general"}, "skill_fallback_s": 60}


@pytest.fixture
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def put(w, doc, user="adm-0001"):
    return w.c.put(PATH, json=doc, headers=w.h(user))


def with_(**kw):
    d = copy.deepcopy(DOC)
    d.update(kw)
    return d


def test_default_read_then_save_and_read_back(w):
    assert [q["qid"] for q in w.c.get(PATH, headers=w.h()).json()["queues"]] == ["general"]
    r = put(w, DOC)
    assert r.status_code == 200 and r.json() == DOC == w.c.get(PATH, headers=w.h()).json()
    ch = w.app.state.escalation.store.changes()
    assert {a for _, a, *_ in ch} == {"adm-0001"} and any(f == "queue.cards" for _, _, f, *_ in ch)


def test_same_body_twice_changes_nothing_more(w):
    put(w, DOC)
    n = len(w.app.state.escalation.store.changes())
    assert put(w, DOC, "sup-0002").json() == DOC
    assert len(w.app.state.escalation.store.changes()) == n
    assert [q.qid for q in w.app.state.escalation.store.queues()] == ["cards", "general"]
    assert {q.qid: q.changed_by for q in w.app.state.escalation.store.queues()} == {"cards": "adm-0001", "general": ""}


@pytest.mark.parametrize("doc", [
    with_(queues=[{**Q, "qid": "Bad Name"}] + DOC["queues"][1:]),
    with_(queues=[{**Q, "skills": ["magic"]}] + DOC["queues"][1:]),
    with_(queue_map={"unknown_agent": "general"}),
    with_(queue_map={"front_door": "nowhere"}),
    with_(queues=[]),
    with_(queues=DOC["queues"] + DOC["queues"][:1]),
    with_(queues=[{**Q, "tz": "Mars/Base"}] + DOC["queues"][1:]),
    with_(queues=[{**Q, "hours": {"mon": [["09:00", "08:00"]]}}] + DOC["queues"][1:]),
    with_(skill_fallback_s=9999),
])
def test_a_bad_document_is_refused_with_the_fixed_body_and_changes_nothing(w, doc):
    r = put(w, doc)
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_routing"
    assert "Mars" not in r.text and "magic" not in r.text
    assert [q.qid for q in w.app.state.escalation.store.queues()] == ["general"]
    assert [r["outcome"] for r in w.rows() if r["action"] == "staff.routing_save"] == ["refused"]


@pytest.mark.parametrize("mut", [lambda d: d.update(x=1), lambda d: d["queues"][0].update(changed_by="eve"),
                                 lambda d: d["queues"][0].pop("tz"), lambda d: d.pop("queue_map"),
                                 lambda d: d["queues"][0].update(priority="1"), lambda d: d.update(skill_fallback_s=True)])
def test_wrong_fields_are_refused_by_the_closed_body(w, mut):
    d = copy.deepcopy(DOC)
    mut(d)
    assert put(w, d).status_code == 422 and [q.qid for q in w.app.state.escalation.store.queues()] == ["general"]


def test_identities_that_are_not_staff_are_refused(w):
    assert w.c.put(PATH, json=DOC, headers={"X-Staff-Id": "adm-0001"}).status_code == 403
    assert put(w, DOC, "caller-x1").status_code == 400
    assert w.c.get(PATH, headers=w.h("caller-x1")).status_code == 400


def test_a_save_is_audited_ok(w):
    put(w, DOC)
    assert [(r["outcome"], r["reason"]) for r in w.rows() if r["action"] == "staff.routing_save"] == [("ok", "routing saved")]


class Up:
    def __init__(self):
        self.seen = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append((req.method, req.url.path, req.headers["x-staff-id"], req.content))
        return httpx.Response(200, json=DOC)


@pytest.fixture
def con(tmp_path):
    up = Up()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(up.handler))
    up.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return up


@pytest.mark.parametrize("who", ["admin", "sup"])
def test_console_admin_and_supervisor_read_and_save(con, who):
    c = getattr(con.env, who)
    assert c.get("/api/routing").json() == DOC
    assert c.put("/api/routing", json=DOC, headers=c.h).json() == DOC
    assert con.seen[-1][:2] == ("PUT", PATH) and json.loads(con.seen[-1][3]) == DOC


def test_console_agent_is_refused_and_call_state_is_never_asked(con):
    assert con.env.agent.get("/api/routing").status_code == 403
    assert con.env.agent.put("/api/routing", json=DOC, headers=con.env.agent.h).status_code == 403
    assert con.seen == []


def test_console_refuses_an_open_body_before_asking_call_state_and_audits_a_save(con):
    c = con.env.admin
    assert c.put("/api/routing", json={**DOC, "x": 1}, headers=c.h).status_code == 422 and con.seen == []
    c.put("/api/routing", json=DOC, headers=c.h)
    assert [x["outcome"] for x in con.env.audit.rows if x["action"] == "routing.queues"] == ["attempt", "success"]

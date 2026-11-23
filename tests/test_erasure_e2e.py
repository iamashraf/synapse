"""Console erasure -> call-state forget -> memory delete -> audit row, with the real call-state app, the real memory
service and the real JsonlAudit (which refuses a reason outside its closed set). Only the sockets are replaced."""
import json

import httpx
from console_fixtures import PW, Clock, Env
from fastapi.testclient import TestClient
from test_forget_me import ORIGIN, STAFF, as_peer, env_strong, mem  # noqa: F401  (fixtures)
from test_voice_callstate import staff_file  # noqa: F401  (autouse: the staff token file)

from synapse.console.audit import JsonlAudit
from synapse.console.callstate_client import HttpCallState
from synapse.console.calls_api import CallsConfig
from synapse.tls.policies import CALLSTATE

CID = "C1001"
BODY = {"customer_id": CID, "confirm": True, "confirm_customer_id": CID}


def console(tmp_path, callstate_app):
    c = TestClient(as_peer(callstate_app, CALLSTATE, "console"), base_url=ORIGIN, headers={"Origin": ORIGIN})

    def handler(r):
        a = c.request(r.method, r.url.path, headers={k: v for k, v in r.headers.items() if k != "host"}, content=r.content)
        return httpx.Response(a.status_code, content=a.content, headers={"content-type": "application/json"})
    client = HttpCallState("http://callstate:8800", httpx.AsyncClient(base_url="http://callstate:8800", transport=httpx.MockTransport(handler)),
                           staff_token=STAFF["X-Staff-Token"])
    path = tmp_path / "audit.jsonl"
    e = Env(tmp_path, calls=CallsConfig(client=client), audit=JsonlAudit(path, Clock()))
    e.app.state.ctx.users.add_user("su", PW, "superuser")
    s = e.session("su")
    return s, lambda: [json.loads(x) for x in path.read_text().splitlines() if '"erasure.run"' in x]


def test_erasure_end_to_end_success(tmp_path, env_strong, mem):  # noqa: F811
    s, rows = console(tmp_path, env_strong.app)
    assert mem.rows() != []
    r = s.post("/api/admin/erasure", json=BODY, headers=s.h)
    assert r.status_code == 200 and r.json() == {"done": True, "remaining": [], "customer": "C**01"}
    assert mem.rows() == []  # the memory service really deleted
    assert [(x["outcome"], x["reason"]) for x in rows()] == [("attempt", "ok"), ("success", "forgotten")]


def test_erasure_end_to_end_memory_failure_is_not_success(tmp_path, env_strong, mem):  # noqa: F811
    mem.down = 2  # both tries fail
    s, rows = console(tmp_path, env_strong.app)
    r = s.post("/api/admin/erasure", json=BODY, headers=s.h)
    assert r.status_code == 200 and r.json() == {"done": False, "remaining": ["memory"], "customer": "C**01"}
    assert mem.rows() != []
    assert [(x["outcome"], x["reason"]) for x in rows()][-1] == ("failure", "partial_memory")

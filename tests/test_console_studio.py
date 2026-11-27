"""/api/studio/chat/*: an admin in the console submits a builder-chat job and gets a stored draft, through the real console gateway
app and the real studio service (real staff identity, no TestStaff), with a fake model client."""
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import HOST, ORIGIN, PW, Clock, Rows
from synapse.console.app import create_app
from synapse.studio import service
from synapse.studio.api import staff
from synapse.studio.assistant.http import HttpPort, HttpQueue, Studio
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.worker import AssistantWorker
from synapse.studio.routes import BASE
from test_studio_api_foundation import Chain, Peer
from test_studio_service import GUARDRAIL, PROPOSE, SAY, Scripted

API = "/api/studio/chat"
CARD = "4111 1111 1111 1111"


class Stack:
    def __init__(self, tmp_path, *, wrap=lambda a: a, seen=None):
        self.chain = Chain()
        self.studio = service.build_service({"STUDIO_DB": str(tmp_path / "s.db")}, chain=self.chain, port=8804)  # the real staff seam
        self.seen = seen if seen is not None else []

        def spy(app):
            async def run(scope, receive, send):
                if scope["type"] == "http":
                    self.seen.append(dict(scope["headers"]))
                await app(scope, receive, send)
            return run
        transport = httpx.ASGITransport(app=wrap(spy(Peer(self.studio))))  # Peer: the mTLS identity layer
        client = httpx.AsyncClient(base_url="http://studio:8804", transport=transport, headers={"x-peer": "staff-gateway"})
        self.audit = Rows()
        self.app = create_app(data_dir=tmp_path / "console", clock=Clock(), audit=self.audit, studio=client)
        for name, role in (("alice", "admin"), ("sam", "supervisor"), ("ann", "agent")):
            self.app.state.ctx.users.add_user(name, PW, role)
        self.alice, self.sam, self.ann = (self.login(n) for n in ("alice", "sam", "ann"))
        w = TestClient(Peer(self.studio), base_url="http://studio:8804", headers={"x-peer": "studio-assistant"}, raise_server_exceptions=False)
        self.worker_studio = Studio(w)
        self.queue, self.port = HttpQueue(self.worker_studio), HttpPort(self.worker_studio)

    def login(self, name):
        c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
        assert c.post("/api/login", json={"username": name, "password": PW}).status_code == 204
        c.h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
        return c

    def worker(self, model):
        return AssistantWorker(self.queue, self.port, model, prompt="P", limits=AssistantLimits(), clock=lambda: 0.0)

    def chat(self, text="build me a guardrail", client=None):
        c = client or self.alice
        self.port.heartbeat()
        sid = c.post(f"{API}/sessions", headers=c.h).json()["id"]
        r = c.post(f"{API}/sessions/{sid}/messages", headers=c.h, json={"text": text})
        return sid, r


@pytest.fixture
def stack(tmp_path):
    return Stack(tmp_path)


def test_admin_chat_to_a_stored_draft_through_the_real_gateway(stack):
    sid, r = stack.chat()
    assert r.status_code == 202, r.text
    assert stack.worker(Scripted(PROPOSE, SAY)).run_once() is True  # the worker's tool call is judged by the role the gateway asserted
    msgs = stack.alice.get(f"{API}/sessions/{sid}/messages").json()["items"]
    assert [m["role"] for m in msgs] == ["admin", "assistant"]
    (prop,) = stack.alice.get(f"{API}/sessions/{sid}/proposals").json()["items"]
    assert (prop["kind"], prop["name"], prop["status"]) == ("guardrail", "strict_bank", "staged")
    acc = stack.alice.post(f"{API}/sessions/{sid}/proposals/{prop['id']}/accept", headers=stack.alice.h,
                           json={"change_ids": [c["id"] for c in prop["diff"]["changes"]], "if_match_rev": 0})
    assert acc.status_code == 200, acc.text
    assert acc.json()["name"] == "strict_bank"
    assert [x["action"] for x in stack.audit.rows if x["action"].startswith("studio.chat")].count("studio.chat.message") == 2  # attempt + outcome


@pytest.mark.parametrize("who", ["sam", "ann"])
def test_non_admin_submit_is_refused_at_the_gateway(stack, who):  # mutant: non-admin submit accepted
    c = getattr(stack, who)
    stack.seen.clear()
    assert c.post(f"{API}/sessions", headers=c.h).status_code == 403
    assert stack.seen == []  # the studio was never asked


def test_signed_out_is_401(stack):
    c = TestClient(stack.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post(f"{API}/sessions").status_code == 401


def test_role_comes_from_the_session_not_the_body_or_headers(stack):  # mutant: role taken from request body
    stack.port.heartbeat()
    sid = stack.alice.post(f"{API}/sessions", headers=stack.alice.h).json()["id"]
    stack.seen.clear()
    h = {**stack.alice.h, "X-Synapse-Staff": "mallory;admin;", "X-Test-Staff": "mallory;admin;"}
    r = stack.alice.post(f"{API}/sessions/{sid}/messages", headers=h, json={"text": "hi", "role": "auditor", "user": "mallory"})
    assert r.status_code in (202, 400, 422)
    assert stack.seen[-1][b"x-synapse-staff"] == b"alice;admin;"
    # the studio itself: only the gateway peer is believed, and a body field is no identity
    direct = TestClient(Peer(stack.studio), base_url="http://studio:8804", raise_server_exceptions=False)
    body = {"text": "x", "role": "admin"}
    as_agent = direct.post(f"{BASE}/assistant/sessions", headers={"x-peer": "staff-gateway", "x-synapse-staff": "ann;agent;"}, json=body)
    assert as_agent.status_code == 403
    assert direct.post(f"{BASE}/assistant/sessions", headers={"x-peer": "agent", "x-synapse-staff": "alice;admin;"}).status_code in (401, 403)
    assert direct.post(f"{BASE}/assistant/sessions", headers={"x-peer": "staff-gateway", "x-test-staff": "alice;admin;"}).status_code == 401


def test_the_stored_draft_comes_back_masked(stack):  # mutant: unmasked draft returned
    sid, r = stack.chat()
    leaky = {**GUARDRAIL, "title": f"Card {CARD} rule"}
    from synapse.studio.assistant.worker import ModelReply
    stack.worker(Scripted(ModelReply("draft.propose", {"kind": "guardrail", "name": "strict_bank", "body": leaky}, 100), SAY)).run_once()
    out = stack.alice.get(f"{API}/sessions/{sid}/proposals")
    assert out.status_code == 200
    assert CARD not in out.text and "4111" not in out.text
    assert stack.alice.get(f"{API}/sessions/{sid}/proposals").json()["items"][0]["id"].startswith("p")  # ids pass untouched


def test_a_secret_in_the_message_is_refused_and_a_studio_outage_is_503(tmp_path):
    s = Stack(tmp_path)
    assert s.chat(text=f"my card {CARD}")[1].status_code == 400
    s.chain.fail = True  # the studio's own audit is down: it refuses, the gateway does not pretend
    assert s.alice.post(f"{API}/sessions", headers=s.alice.h).status_code in (502, 503)


def test_gateway_audit_outage_blocks_the_call(stack):
    stack.audit.fail = True
    stack.seen.clear()
    assert stack.alice.post(f"{API}/sessions", headers=stack.alice.h).status_code == 503
    assert stack.seen == []


def test_unconfigured_studio_is_503(tmp_path):
    app = create_app(data_dir=tmp_path / "c", clock=Clock(), audit=Rows())
    app.state.ctx.users.add_user("alice", PW, "admin")
    c = TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    c.post("/api/login", json={"username": "alice", "password": PW})
    h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
    assert c.post(f"{API}/sessions", headers=h).json()["error"]["code"] == "not_configured"


CAPTURE = Path(__file__).parents[1] / "synapse/console/web/src/api/gatewayShapes/assistant-chat.json"


def builder_page_bodies(stack) -> dict:
    """The /builder page's calls in its order (endpoints.ts: start, send, poll messages and proposals, accept), with the worker's
    turn on a scripted model between. Random ids and clock-made times are replaced, so the bodies are the same every run."""
    c = stack.alice
    stack.port.heartbeat()
    session = c.post(f"{API}/sessions", headers=c.h).json()
    sid = session["id"]
    ack = c.post(f"{API}/sessions/{sid}/messages", headers=c.h, json={"text": "build me a guardrail"}).json()
    assert stack.worker(Scripted(PROPOSE, SAY)).run_once() is True
    msgs = c.get(f"{API}/sessions/{sid}/messages?limit=100").json()
    props = c.get(f"{API}/sessions/{sid}/proposals").json()
    pid = props["items"][0]["id"]
    accept = c.post(f"{API}/sessions/{sid}/proposals/{pid}/accept", headers=c.h,
                    json={"change_ids": [x["id"] for x in props["items"][0]["diff"]["changes"]], "if_match_rev": 0}).json()
    text = json.dumps({"session": {**session, "created_at": "T", "last_at": "T"}, "ack": ack, "messages": msgs,
                       "proposals": props, "accept": accept}, indent=2, sort_keys=True)
    return json.loads(text.replace(sid, "s0000000000000001").replace(pid, "p0000000000000001"))


def test_the_builder_page_calls_answer_as_the_committed_capture(stack):
    # the web parsers read this capture (gatewayShapes.test.ts): the real gateway's bodies, not the fixtures' guess at them
    assert builder_page_bodies(stack) == json.loads(CAPTURE.read_text()), "regenerate the capture from builder_page_bodies"


def test_a_bad_session_id_is_404_without_asking_the_studio(stack):
    stack.seen.clear()
    assert stack.alice.get(f"{API}/sessions/..%2Fx/messages").status_code == 404
    assert stack.alice.get(f"{API}/sessions/s123/proposals").status_code == 404
    assert stack.seen == []

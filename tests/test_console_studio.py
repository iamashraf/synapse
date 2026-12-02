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
    assert [m["role"] for m in msgs] == ["admin", "tool", "assistant"]  # the staged step is an ok row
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


def _turn(stack, sid, body, base_rev=None, text="change it"):
    from synapse.studio.assistant.model import ModelReply
    assert stack.alice.post(f"{API}/sessions/{sid}/messages", headers=stack.alice.h, json={"text": text}).status_code == 202
    propose = ModelReply("draft.propose", {"kind": "guardrail", "name": "strict_bank", "body": body, "base_rev": base_rev}, 100)
    assert stack.worker(Scripted(propose, SAY)).run_once() is True
    return stack.alice.get(f"{API}/sessions/{sid}/proposals").json()["items"][-1]


def _save(stack, sid, prop):
    return stack.alice.post(f"{API}/sessions/{sid}/proposals/{prop['id']}/accept", headers=stack.alice.h,
                            json={"change_ids": [c["id"] for c in prop["diff"]["changes"]], "if_match_rev": prop["base_rev"] or 0})


def test_voice_mode_iterates_one_draft_turn_by_turn_through_the_gateway(stack):
    """Builder voice mode: each turn's proposal is saved before the next turn starts, so each builds on the last revision."""
    stack.port.heartbeat()
    sid = stack.alice.post(f"{API}/sessions", headers=stack.alice.h).json()["id"]
    first = _turn(stack, sid, GUARDRAIL)
    assert _save(stack, sid, first).json()["rev"] == 1
    second = _turn(stack, sid, {**GUARDRAIL, "max_reply_sentences": 3}, base_rev=1)  # the model read the saved draft
    assert second["base_rev"] == 1
    r = _save(stack, sid, second)
    assert (r.status_code, r.json()["rev"]) == (200, 2), r.text
    assert [x["action"] for x in stack.audit.rows].count("studio.chat.accept") == 4  # attempt + outcome per save, as a click


def test_a_turn_staged_before_the_last_save_goes_stale(stack):
    """Why voice mode holds the next utterance until the last proposal is saved: a proposal on an old revision is refused."""
    stack.port.heartbeat()
    sid = stack.alice.post(f"{API}/sessions", headers=stack.alice.h).json()["id"]
    assert _save(stack, sid, _turn(stack, sid, GUARDRAIL)).status_code == 200
    one = _turn(stack, sid, {**GUARDRAIL, "max_reply_sentences": 3}, base_rev=1)
    two = _turn(stack, sid, {**GUARDRAIL, "max_reply_sentences": 4}, base_rev=1)  # staged before `one` was saved
    assert _save(stack, sid, one).status_code == 200
    assert _save(stack, sid, two).status_code in (409, 412)


DRAFTS = "/api/studio/drafts"


def _saved_draft(stack):
    stack.port.heartbeat()
    sid = stack.alice.post(f"{API}/sessions", headers=stack.alice.h).json()["id"]
    assert _save(stack, sid, _turn(stack, sid, GUARDRAIL)).status_code == 200


def test_admin_reviews_the_whole_saved_draft_with_its_revision(stack):
    _saved_draft(stack)
    r = stack.alice.get(f"{DRAFTS}/guardrail/strict_bank")
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["kind"], d["name"], d["rev"], d["body"]["refusal"]) == ("guardrail", "strict_bank", 1, "out_of_scope_cards")
    assert d["validation"] is None and d["active_version"] is None
    assert stack.alice.get(f"{DRAFTS}/guardrail/nothing_here").status_code == 404


def test_submit_makes_a_candidate_and_never_activates(stack):
    _saved_draft(stack)
    r = stack.alice.post(f"{DRAFTS}/guardrail/strict_bank/submit", headers=stack.alice.h, json={"expected_rev": 1})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "candidate"  # approval and activation stay with the gated lifecycle
    d = stack.alice.get(f"{DRAFTS}/guardrail/strict_bank").json()
    assert d["validation"]["ok"] is True and d["active_version"] is None
    assert [x["action"] for x in stack.audit.rows].count("studio.draft.submit") == 2  # attempt + outcome


def test_a_second_submit_and_a_submit_after_a_new_change_are_what_the_lifecycle_says(stack):
    """With no approve route served: the same body is not submitted twice, and a changed draft makes a new candidate."""
    _saved_draft(stack)
    url = f"{DRAFTS}/guardrail/strict_bank/submit"
    first = stack.alice.post(url, headers=stack.alice.h, json={"expected_rev": 1})
    assert stack.alice.get(f"{DRAFTS}/guardrail/strict_bank").json()["waiting_version"] == "v001"
    again = stack.alice.post(url, headers=stack.alice.h, json={"expected_rev": 1})
    sid = stack.alice.post(f"{API}/sessions", headers=stack.alice.h).json()["id"]
    assert _save(stack, sid, _turn(stack, sid, {**GUARDRAIL, "max_reply_sentences": 3}, base_rev=1)).status_code == 200
    assert stack.alice.get(f"{DRAFTS}/guardrail/strict_bank").json()["waiting_version"] is None
    after = stack.alice.post(url, headers=stack.alice.h, json={"expected_rev": 2})
    assert (first.status_code, first.json()["version"]) == (200, "v001")
    assert again.status_code == 409
    assert (after.status_code, after.json()["version"]) == (200, "v002")  # v001 still waits for an approver beside it


def test_a_studio_audit_outage_on_submit_is_a_503(stack):
    _saved_draft(stack)
    stack.chain.fail = True
    r = stack.alice.post(f"{DRAFTS}/guardrail/strict_bank/submit", headers=stack.alice.h, json={"expected_rev": 1})
    assert r.status_code in (502, 503)


def test_submit_on_an_old_revision_is_refused(stack):
    _saved_draft(stack)
    r = stack.alice.post(f"{DRAFTS}/guardrail/strict_bank/submit", headers=stack.alice.h, json={"expected_rev": 0})
    assert r.status_code == 412


def test_review_and_submit_are_admin_only_and_submit_needs_csrf(stack):
    _saved_draft(stack)
    for c in (stack.sam, stack.ann):
        assert c.get(f"{DRAFTS}/guardrail/strict_bank").status_code == 403
        assert c.post(f"{DRAFTS}/guardrail/strict_bank/submit", headers=c.h, json={"expected_rev": 1}).status_code == 403
    assert stack.alice.post(f"{DRAFTS}/guardrail/strict_bank/submit", json={"expected_rev": 1}).status_code == 403


def test_a_bad_kind_or_name_is_404_without_asking_the_studio(stack):
    stack.seen.clear()
    assert stack.alice.get(f"{DRAFTS}/nope/strict_bank").status_code == 404
    assert stack.alice.get(f"{DRAFTS}/guardrail/..%2Fx").status_code == 404
    assert stack.seen == []


def test_a_bad_session_id_is_404_without_asking_the_studio(stack):
    stack.seen.clear()
    assert stack.alice.get(f"{API}/sessions/..%2Fx/messages").status_code == 404
    assert stack.alice.get(f"{API}/sessions/s123/proposals").status_code == 404
    assert stack.seen == []


def test_closing_a_chat_frees_a_slot_owner_only_and_audited(stack):  # the studio holds three open chats per admin
    c = stack.alice
    sids = [c.post(f"{API}/sessions", headers=c.h).json()["id"] for _ in range(3)]
    assert c.post(f"{API}/sessions", headers=c.h).status_code == 429
    stack.app.state.ctx.users.add_user("bob", PW, "admin")
    bob = stack.login("bob")
    assert bob.delete(f"{API}/sessions/{sids[0]}", headers=bob.h).status_code == 404  # another admin's chat looks missing
    stack.seen.clear()
    assert stack.sam.delete(f"{API}/sessions/{sids[0]}", headers=stack.sam.h).status_code == 403
    assert stack.seen == []  # a non-admin never reaches the studio
    assert c.delete(f"{API}/sessions/nope", headers=c.h).status_code == 404
    stack.audit.rows.clear()
    r = c.delete(f"{API}/sessions/{sids[0]}", headers=c.h)
    assert r.status_code == 200 and r.json()["status"] == "closed"
    assert [(x["action"], x["outcome"]) for x in stack.audit.rows] == [("studio.chat.close", "attempt"), ("studio.chat.close", "ok")]
    assert c.post(f"{API}/sessions", headers=c.h).status_code == 201


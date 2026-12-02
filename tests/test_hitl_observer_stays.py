"""The silent observer stays on while a person holds the call (HITL spec section 10): after a take-over the caller's turns
still reach the transcript and the observer, its signals still land on the call, a person's turn is kept, and the call-end
summary input holds both sides. Same proof on both flow engines."""
import asyncio
import os

import httpx
import pytest
from fake_claude import AsyncFakeSDK, tool_reply
from opentelemetry import trace

from synapse.control.client import CallStateControl
from synapse.control.engine import Engine
from synapse.control.observers import ObserverModel
from synapse.control.scores import DropSink
from synapse.control.service import SignalOnly, jobs_from_events
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import CALLSTATE
from synapse.workers import common
from synapse.workers.waiting import person_held

from session_harness import BASE
from test_callstate_staff_wiring import H, STAFF


@pytest.fixture
def staff_env(tmp_path, monkeypatch):
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))


PROMPTS = {n: f"{n} prompt" for n in ("sentiment", "guardrail", "quality", "supervisor")}
ANGRY = "this is useless, I am so angry"


@pytest.mark.parametrize("engine", ["direct", "langgraph"])
def test_the_observer_and_the_record_stay_on_after_a_take_over(tmp_path, monkeypatch, staff_env, engine):
    import session_harness
    from session_harness import lost_card_harness
    monkeypatch.setenv("FLOW_ENGINE", engine)
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.setattr(session_harness.FakeDispatcher, "remove_participant", lambda self, room, identity: None, raising=False)
    h = lost_card_harness(tmp_path, engine=True, responses=[])

    @h.session.on("conversation_item_added")  # the worker's house listener, which queues each recorded line for call-state
    def _(ev):
        if ev.item.type == "message" and ev.item.role == "user":
            asyncio.get_running_loop().create_task(h.deps.client.transcript("caller", ev.item.text_content))
    sup = {**H, "X-Staff-User": "sue", "X-Staff-Role": "supervisor"}

    async def take():
        r = await h.http.post(f"/staff/calls/{h.call_id}/take_over", json={"display_name": "Sue"}, headers=sup)
        assert r.status_code == 200, r.text
    h.runner.run(take())
    h.deps.mode = "passive"
    h.run(ANGRY)  # dropped by the gate, but kept for the record and the observer
    h.runner.run(asyncio.sleep(0.2))
    person_held(h.session, "I am Sue, I have your card")  # what the directive pump does for a typed person turn

    async def watch():
        events = (await h.http.get("/staff/events?after=0", headers=H)).json()["items"]
        lines = [(e["data"]["who"], e["data"]["text"]) for e in events if e["kind"] == "call.transcript"]
        assert ("caller", ANGRY) in lines  # the caller's turn after the take-over reaches the feed the observer reads
        jobs = [j for e in events for j in jobs_from_events([e])]
        replies = [tool_reply("SentimentOut", {"label": "angry", "reason": "r"}),
                   tool_reply("QualityOut", {"on_policy": True, "grounded": True, "progressed": True, "reason": "r"})] * 4
        guarded = PolicyMiddleware(h.app, CALLSTATE)

        async def as_observer(scope, receive, send):  # the observer's identity, as its certificate gives it
            if scope["type"] == "http":
                scope["state"] = {"peer": "observer"}
            await guarded(scope, receive, send)
        cs = CallStateControl(BASE, "ctl", transport=httpx.ASGITransport(app=as_observer))
        eng = Engine(ObserverModel(AsyncFakeSDK(replies), PROMPTS), SignalOnly(cs), DropSink(), trace.get_tracer("t"), PROMPTS, guard=False)
        for j in jobs:
            await eng.handle(j)
        after = (await h.http.get("/staff/events?after=0", headers=H)).json()["items"]
        # the signal lands on the call while a person owns it
        assert any(e["kind"] == "call.signal" and e["data"]["name"] == "sentiment" and e["data"]["value"] == "angry" for e in after)
    h.runner.run(watch())

    saved = {}

    class Memory:
        call_id = "m"

        async def save(self, kind, text):
            saved[kind] = text

    async def summarise(*a, **kw):
        return "summary"
    monkeypatch.setattr(common, "summarise", summarise)
    h.runner.run(common.save_call_memory(h.session, Memory()))  # the hang-up save: both sides, then a summary
    assert ANGRY in saved["transcript"] and "[person] I am Sue, I have your card" in saved["transcript"]
    assert saved["summary"] == "summary"

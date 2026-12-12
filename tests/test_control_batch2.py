"""Batch 2 control fixes: a 403 is re-probed after a cool-down, a timed-out call books an estimate, the supervisor
honours its binding timeout and books the escalated model."""
import asyncio

import httpx

from synapse.control import client as client_mod
from synapse.control.client import CallStateControl
from synapse.control.observers import ObserverModel
from synapse.control.supervisor import Conflict, ask_supervisor
from tests.fake_claude import AsyncFakeSDK, Delay, tool_reply


def test_forbidden_clears_after_the_cooldown(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(client_mod.time, "monotonic", lambda: clock[0])
    cs = CallStateControl("http://cs", "t", transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    assert asyncio.run(cs.post_verdict("c", 1, "pass", "none", "r")) is False
    assert cs.forbidden
    clock[0] += client_mod.FORBIDDEN_COOLDOWN_S + 1
    assert not cs.forbidden


def test_supervisor_books_the_model_that_answered():
    class M(ObserverModel):
        async def ask(self, observer, system, user, schema, timeout, max_tokens=0):
            o = await super().ask(observer, system, user, schema, timeout)
            o.model = "claude-haiku-4-5"
            return o

    class Led:
        got = []

        def record_counts(self, agent, u, model):
            Led.got.append(model)
    sdk = AsyncFakeSDK([tool_reply("SupervisorOut", {"action": "none", "reason": "ok"})])
    asyncio.run(ask_supervisor(M(sdk), Conflict(signals=("a",)), "p", 7.0, Led()))
    assert Led.got == ["claude-haiku-4-5"]

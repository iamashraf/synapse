"""Batch 2 control fixes: a 403 is re-probed after a cool-down, a timed-out call books an estimate, the supervisor
honours its binding timeout and books the escalated model."""
import asyncio

import httpx

from synapse.control import client as client_mod
from synapse.control.client import CallStateControl
from synapse.control.observers import ObserverModel
from synapse.control.service import CappedModel
from synapse.control.spend import DaySpend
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


def test_a_timed_out_call_books_an_estimate(tmp_path):
    spend = DaySpend(str(tmp_path / "s.json"), 100.0)
    m = CappedModel(AsyncFakeSDK([Delay(1.0, tool_reply("SentimentOut", {"label": "calm", "reason": "r"}))]),
                    {"sentiment": "p"}, spend=spend)
    obs = asyncio.run(m.ask("sentiment", "system", "user text", __import__("synapse.control.observers", fromlist=["x"]).SentimentOut, 0.05))
    assert obs.error == "TimeoutError" and spend.usd > 0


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


def test_the_spend_file_is_synced_before_the_rename(tmp_path, monkeypatch):
    import os
    calls = []
    real = os.fsync
    monkeypatch.setattr("synapse.control.spend.os.fsync", lambda fd: (calls.append(fd), real(fd))[1])
    spend = DaySpend(str(tmp_path / "s.json"), 100.0)
    from synapse.control.observers import Usage
    asyncio.run(spend.book("claude-haiku-4-5", Usage(100, 10)))
    assert len(calls) == 1 and (tmp_path / "s.json").read_text().startswith("{")


def test_in_flight_calls_hold_their_estimate_so_the_cap_is_hard(tmp_path):
    """control:L12. Two lanes pass the check together: without a hold both go out, with it the second is refused."""
    from synapse.control.observers import SentimentOut
    spend = DaySpend(str(tmp_path / "s.json"), 1e-9)
    ok = tool_reply("SentimentOut", {"label": "calm", "reason": "r"})
    sdk = AsyncFakeSDK([Delay(0.05, ok), Delay(0.05, ok)])
    m = CappedModel(sdk, {"sentiment": "p"}, spend=spend)

    async def two():
        return await asyncio.gather(m.ask("sentiment", "s", "u", SentimentOut, 5), m.ask("sentiment", "s", "u", SentimentOut, 5))
    a, b = asyncio.run(two())
    assert sorted([a.error, b.error], key=str) == [None, "SpendCap"] and len(sdk.calls) == 1
    assert spend.held == 0.0  # settled to the real cost

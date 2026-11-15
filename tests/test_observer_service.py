import asyncio
from types import SimpleNamespace

import yaml

from synapse.control.engine import Engine, TurnJob
from synapse.control.observers import ObserverModel
from synapse.control.service import (LedgerModel, NoTextSink, ObserverService, SignalOnly, jobs_from_events)
from synapse.usage import UsageLedger
from tests.fake_claude import AsyncFakeSDK, tool_reply

PROMPTS = {n: f"{n} prompt" for n in ("sentiment", "guardrail", "quality", "supervisor")}
SECRET = "my pin is 4821 sk-ant-SECRETSECRET"


def job(turn=1, text="hello"):
    return TurnJob("a" * 32, turn, text, "agent", "", [], "", False, {})


class CS:
    def __init__(self):
        self.signals, self.other = [], []

    async def post_signal(self, call_id, turn, name, value, reason):
        self.signals.append((name, value, reason))
        return True

    async def post_intervention(self, *a):
        self.other.append("iv")

    async def post_verdict(self, *a):
        self.other.append("verdict")


def build(replies, cap=2.0, cs=None):
    cs = cs or CS()
    sdk = AsyncFakeSDK(replies)
    led = UsageLedger()
    m = LedgerModel(sdk, PROMPTS, ledger=led, cap_usd=cap)
    sink = NoTextSink()
    return Engine(m, SignalOnly(cs), sink, __import__("opentelemetry.trace", fromlist=["x"]).get_tracer("t"), PROMPTS, guard=False), cs, led, sdk, sink


def sent(label="angry"):
    return tool_reply("SentimentOut", {"label": label, "reason": SECRET}, inp=100, out=10)


def test_ledger_records_observer_and_signal_has_no_text_no_writes():
    eng, cs, led, sdk, sink = build([sent()])
    asyncio.run(eng.handle(job()))
    assert led.agents()["observer"].requests == 1
    assert cs.signals == [("sentiment", "angry", "")]  # fixed code, no reason text
    assert cs.other == [] and len(sdk.calls) == 1  # no guard call, no intervention, no verdict
    assert all(s.comment == "" and SECRET not in repr(s) for s in sink.out)


def test_spend_cap_refuses_without_model_call():
    eng, cs, led, sdk, _ = build([sent(), sent()], cap=0.0)
    asyncio.run(eng.handle(job()))
    assert sdk.calls == [] and cs.signals == []


def test_queue_drops_oldest():
    svc = ObserverService(build([sent()])[0], maxlen=2)
    for t in (1, 2, 3):
        svc.submit(job(t))
    assert [j.turn for j in svc.q] == [2, 3] and svc.dropped == 1


def test_observer_failure_never_raises_into_feeder():
    class Boom(CS):
        async def post_signal(self, *a):
            raise RuntimeError("down")
    eng = build([sent()], cs=Boom())[0]
    svc = ObserverService(eng)
    svc.submit(job())  # submit is sync and does not touch the engine
    async def go():
        stop = asyncio.Event()
        t = asyncio.create_task(svc.run(stop))
        await asyncio.sleep(0.2)
        stop.set()
        await t
    asyncio.run(go())
    assert not svc.q


def test_only_final_masked_lines_become_jobs():
    ev = [{"id": "c", "kind": "call.transcript", "data": {"who": "caller", "text": "hi", "seq": 1, "final": True}},
          {"id": "c", "kind": "call.transcript", "data": {"who": "caller", "text": "h", "seq": 2, "final": False}},
          {"id": "c", "kind": "call.step", "data": {}}]
    assert [j.caller_text for j in jobs_from_events(ev)] == ["hi"]


def test_compose_profile_and_default_unchanged():
    svc = yaml.safe_load(open("deploy/compose.yaml"))["services"]["observer"]
    assert svc["profiles"] == ["observer"]

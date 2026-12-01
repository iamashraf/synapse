import asyncio
from types import SimpleNamespace

import yaml

from synapse.control.engine import Engine, TurnJob
from synapse.control.observers import ObserverModel
from synapse.control.service import (LedgerModel, ObserverService, SignalOnly, jobs_from_events)
from synapse.usage import UsageLedger
from tests.fake_claude import AsyncFakeSDK, tool_reply

PROMPTS = {n: f"{n} prompt" for n in ("sentiment", "guardrail", "quality", "supervisor")}
SECRET = "my pin is 4821 sk-ant-api03-SECRET9SECRET"  # a real key shape: the masker wants a digit in it


class Sink:
    def __init__(self):
        self.out = []

    def put(self, score):
        self.out.append(score)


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


def build(replies, cap=2.0, cs=None):  # cap=None: the module default
    cs = cs or CS()
    sdk = AsyncFakeSDK(replies)
    led = UsageLedger()
    m = LedgerModel(sdk, PROMPTS, ledger=led, **({} if cap is None else {"cap_usd": cap}))
    sink = Sink()
    return Engine(m, SignalOnly(cs), sink, __import__("opentelemetry.trace", fromlist=["x"]).get_tracer("t"), PROMPTS, guard=False), cs, led, sdk, sink


def sent(label="angry"):
    return tool_reply("SentimentOut", {"label": label, "reason": SECRET}, inp=100, out=10)


def test_ledger_records_observer_and_signal_keeps_the_masked_reason_no_other_writes():
    eng, cs, led, sdk, sink = build([sent()])
    asyncio.run(eng.handle(job()))
    assert led.agents()["observer"].requests == 1
    [(name, value, reason)] = cs.signals
    assert (name, value) == ("sentiment", "angry") and reason  # the reason is kept, masked
    assert cs.other == [] and len(sdk.calls) == 1  # no guard call, no intervention, no verdict
    assert [s.comment for s in sink.out if s.name == "observer.sentiment"] == [reason]
    for secret in ("4821", "sk-ant-", "SECRET9SECRET"):
        assert secret not in reason and secret not in repr(sink.out)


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


# ---- observer-svc-r2 ----

def test_default_spend_cap_is_two_dollars_per_process_and_stops_the_next_call(monkeypatch):
    from synapse.usage import PRICES
    eng, cs, led, sdk, _ = build([sent(), sent()], cap=None)
    m = eng.model
    assert m.cap_usd == 2.0
    p = PRICES[m.model]
    reply = (100 * p.input + 10 * p.output) / 1_000_000  # what the one scripted reply costs
    led.record("observer", input=int((2.0 - reply / 2) / p.input * 1_000_000), cache_read=0, cache_creation=0, output=0, model=m.model)
    asyncio.run(eng.handle(job()))  # just under the cap: runs, and its tokens push it over
    assert len(sdk.calls) == 1 and [s[:2] for s in cs.signals] == [("sentiment", "angry")]
    asyncio.run(eng.handle(job(2)))
    assert len(sdk.calls) == 1 and len(cs.signals) == 1  # refused without a model call


class Feed:
    def __init__(self, items):
        self.items, self.sent = items, False

    async def get(self, path, params=None):
        body = {"items": [] if self.sent else self.items, "next": 1, "gap": False}
        self.sent = True
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


def run_poll(eng, items):
    from synapse.control.service import poll
    svc = ObserverService(eng)

    async def go():
        stop = asyncio.Event()
        t = asyncio.gather(poll(svc, Feed(items), stop, every=0.01), svc.run(stop))
        await asyncio.sleep(0.3)
        stop.set()
        await t
    asyncio.run(go())


CID = "a" * 32
LINE = {"id": CID, "kind": "call.transcript", "data": {"who": "caller", "text": "hello", "seq": 1, "final": True}}
ENDED = {"id": CID, "kind": "call.ended", "data": {"reason": "hangup"}}


def test_call_ended_event_ends_the_calls_usage_after_its_queued_turns():
    eng, cs, *_ = build([sent()])
    run_poll(eng, [LINE, ENDED])
    assert cs.signals and CID not in eng._ledgers  # the turn ran first (else its ledger would be back), then end_call popped it


def test_call_ended_for_an_unseen_call_is_harmless():
    eng = build([])[0]
    run_poll(eng, [ENDED])
    assert not eng._ledgers


def test_end_call_is_not_called_for_a_line_or_before_the_end(monkeypatch):
    eng, *_ = build([sent()])
    seen = []
    monkeypatch.setattr(eng, "end_call", seen.append)
    run_poll(eng, [LINE])
    assert seen == []


def test_feed_client_sends_the_staff_token_header_the_feed_checks():
    from synapse.control.service import feed_client
    c = feed_client("http://callstate:8800", "tok" * 12)
    assert c.headers["X-Staff-Token"] == "tok" * 12 and "authorization" not in c.headers

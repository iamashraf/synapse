"""The say, collect and action realisers on fixture flows. A scripted call-state and a fake session; no model,
no network. The fixture flows are built through the repo's loader and validator."""
import asyncio
import logging
from types import SimpleNamespace

import pytest

from synapse.flow import loader
from synapse.flow.graphview import graph_view
from synapse.flow.validate import validate
from synapse.workers import lines
from synapse.workers.human import StaffOnCall
from synapse.workers.flow_direct import DirectEngine
from synapse.workers.flow_steps import LINES, StepRealiser
from seeded import CATALOGUE

CALL = "0123456789abcdef0123456789abcdef"
CLOSED = {"choice_freeze", "choice_other", "unclear"}


def fixture(*, start="greet", required=True, tries=2) -> object:
    doc = loader.load_text(f"""
schema: 1
flow: say_flow
start: {start}
steps:
  greet:
    type: say
    line: GREETING
    required: {str(required).lower()}
    timeout_s: 10
    on: {{ok: pick, timeout: bye}}
  pick:
    type: collect
    slot: choice
    prompt_line: KEYPAD_ENTRY
    tries: {tries}
    timeout_s: 30
    options:
      freeze: [freeze my card, block my card]
      other: [something else]
    on: {{choice_freeze: done, choice_other: act, unclear: bye, timeout: bye}}
  act:
    type: action
    action: list_cards
    timeout_s: 10
    on: {{ok: done, refused: greet, error: bye}}
  done: {{type: end}}
  bye: {{type: end}}
""", fmt="yaml")
    assert validate(doc, CATALOGUE).ok, validate(doc, CATALOGUE).issues
    return doc


class Speech:
    def __init__(self, interrupted):
        self.interrupted = interrupted

    def __await__(self):
        yield from asyncio.sleep(0).__await__()
        return self


class Escalates:
    """call-state's escalate route for a fault handoff: the caller is queued for a person."""
    async def escalate(self, trigger, reason, attachment=None):
        return {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}


class FakeSession:
    """Speaks instantly; `cuts` says, per say call, whether the caller cut that speech off. A model call raises."""
    def __init__(self, cuts=()):
        self.said, self.cuts, self.shut = [], list(cuts), False
        self.llm = self.generate_reply = self._model
        self.userdata = SimpleNamespace(call_id="c1", mode="active", staff=StaffOnCall(), end_reason="", end_hint="",
                                        lines=lines, fault=None, pump=None, client=Escalates())

    def _model(self, *a, **kw):
        raise AssertionError("the model must not be called on a say, collect or action step")

    def say(self, text, **kw):
        self.said.append(text)
        return Speech(self.cuts.pop(0) if self.cuts else False)

    def shutdown(self, **kw):
        self.shut = True


class FakeClient:
    """Call-state's flow routes over the fixture doc; any other method fails the test."""
    def __init__(self, doc):
        self.doc, self.call_id, self.calls = doc, CALL, []
        self.step, self.seq = doc.start, 0

    def _view(self):
        return {"line": "main", "flow": "say_flow", "version": "v001", "sha256": "ab" * 32, "step": self.step,
                "type": self.doc.steps[self.step].type, "deadline_in": None, "turns": 0, "seq": self.seq,
                "effects_done": False, "path": []}

    async def get_flow_graph(self):
        self.calls.append(("get_flow_graph",))
        return {"position": self._view(), "graph": graph_view(self.doc)}

    async def get_flow(self):
        self.calls.append(("get_flow",))
        return self._view()

    async def flow_event(self, event, from_step, seq):
        self.calls.append(("event", event, from_step, seq))
        self.step, self.seq = self.doc.steps[from_step].on[event], seq + 1
        return self._view()

    async def flow_entered(self, step):
        self.calls.append(("entered", step))
        return {}

    def events(self) -> list[str]:
        return [c[1] for c in self.calls if c[0] == "event"]


class Rig:
    def __init__(self, doc, cuts=()):
        self.client, self.session = FakeClient(doc), FakeSession(cuts)
        self.engine = DirectEngine(self.client, self.session)

    async def start(self):
        await self.engine.start()
        await self.settle()

    async def settle(self):
        for _ in range(30):
            await asyncio.sleep(0)

    async def hear(self, text):
        assert await self.engine.realiser.heard(text) is True
        await self.settle()


def run(coro_fn):
    async def go():
        await coro_fn()
    asyncio.run(go())


def test_say_speaks_line_then_moves_on():
    async def go():
        r = Rig(fixture())
        await r.start()
        assert r.session.said[0] == LINES["GREETING"] and r.session.said.count(LINES["GREETING"]) == 1
        assert ("entered", "greet") in r.client.calls and r.client.events() == ["ok"]
        assert r.engine.view.step == "pick"
    run(go)


def test_say_required_repeats_once_when_cut():
    async def go():
        r = Rig(fixture(required=True), cuts=[True])
        await r.start()
        assert r.session.said[:2] == [LINES["GREETING"]] * 2 and r.client.events() == ["ok"]
        r = Rig(fixture(required=True), cuts=[True, True])
        await r.start()
        assert r.session.said.count(LINES["GREETING"]) == 2 and r.client.events() == ["ok"]
    run(go)


def test_say_not_required_does_not_repeat_when_cut():
    async def go():
        r = Rig(fixture(required=False), cuts=[True])
        await r.start()
        assert r.session.said.count(LINES["GREETING"]) == 1 and r.client.events() == ["ok"]
    run(go)


def test_collect_choice_routes_by_classifier_not_model():
    async def go():
        r = Rig(fixture())
        await r.start()
        assert r.session.said[-1] == LINES["KEYPAD_ENTRY"] and ("entered", "pick") in r.client.calls
        await r.hear("yes please block my card")
        assert r.client.events() == ["ok", "choice_freeze"] and r.engine.view.step == "done"
    run(go)


@pytest.mark.parametrize("tries", [1, 2, 3])
def test_collect_unclear_after_tries(tries):
    async def go():
        r = Rig(fixture(tries=tries))
        await r.start()
        for n in range(tries):
            assert r.session.said.count(LINES["KEYPAD_ENTRY"]) == n + 1
            assert "unclear" not in r.client.events()
            await r.hear("hmm what")
        assert r.session.said.count(LINES["KEYPAD_ENTRY"]) == tries
        assert r.client.events() == ["ok", "unclear"] and r.engine.view.step == "bye"
    run(go)


def test_collect_never_sends_caller_text_to_service():
    async def go():
        secret = "my card 4111111111111111 pin 4821"
        r = Rig(fixture(tries=2))
        await r.start()
        await r.hear(f"{secret} block my card")
        r2 = Rig(fixture(tries=1))
        await r2.start()
        await r2.hear(secret)
        for rig in (r, r2):
            for call in rig.client.calls:
                assert not any(x in repr(call) for x in ("4111", "4821", "block my card", "my card"))
    run(go)


@pytest.mark.parametrize("text", ["freeze my card", "something else", "choice_evil", "ok; timeout", "", "?" * 5,
                                  "x" * 500, "freeze my card something else"])
def test_collect_label_event_is_in_the_closed_set(text):
    async def go():
        r = Rig(fixture(tries=1))
        await r.start()
        await r.hear(text)
        assert r.client.events()[1:] and set(r.client.events()[1:]) <= CLOSED
    run(go)


def test_collect_whose_event_post_fails_says_trouble_and_listens_once_more():
    async def go():
        r = Rig(fixture())
        await r.start()
        fails = [0]

        async def down(*a, **kw):
            fails[0] += 1
            raise OSError("call-state down")
        r.client.flow_event = down
        await r.hear("yes please block my card")
        assert r.session.said[-1] == lines.MODEL_TROUBLE and r.engine.realiser.listening and r.engine.view.step == "pick"
        await r.hear("yes please block my card")
        assert fails[0] == 2 and lines.FAULT_HANDOFF in r.session.said and r.session.said.count(lines.MODEL_TROUBLE) == 1
        assert r.session.userdata.end_reason == "" and not r.session.shut and r.session.userdata.fault is not None
        await asyncio.sleep(0)
        said = list(r.session.said)
        await r.hear("yes please block my card")
        assert fails[0] == 2 and r.session.said == said and r.engine.realiser.listening
        r2 = Rig(fixture())
        await r2.start()
        post2, r2.client.flow_event = r2.client.flow_event, down
        await r2.hear("yes please block my card")
        r2.client.flow_event = post2
        await r2.hear("yes please block my card")
        assert r2.client.events()[-1] == "choice_freeze" and r2.engine.view.step == "done"
    run(go)


def test_say_whose_ok_post_fails_retries_once_then_goes_to_a_person():
    async def go():
        r = Rig(fixture())
        fails = [0]

        async def down(*a, **kw):
            fails[0] += 1
            raise OSError("call-state down")
        r.client.flow_event = down
        await r.start()
        assert fails[0] == 2 and lines.FAULT_HANDOFF in r.session.said and r.session.userdata.fault is not None
        assert not r.session.shut and r.session.userdata.end_reason == ""
    run(go)


def test_collect_with_call_state_fully_down_is_never_silent_and_goes_to_a_person():
    async def go():
        r = Rig(fixture())
        await r.start()

        async def down(*a, **kw):
            raise OSError("call-state down")
        r.client.flow_turn = r.client.flow_event = down
        assert r.engine.turn_completed("yes please block my card") is True
        await r.settle()
        assert r.session.said[-1] == lines.MODEL_TROUBLE and r.engine.realiser.listening
        assert r.engine.turn_completed("yes please block my card") is True
        await r.settle()
        assert lines.FAULT_HANDOFF in r.session.said and r.session.userdata.end_reason == "" and not r.session.shut
    run(go)


def test_a_turn_while_the_answer_is_posted_is_the_steps_and_dropped():
    """The collect's answer is in flight: the caller's next turn is taken by the step (never the model) and dropped."""
    async def go():
        r = Rig(fixture())
        await r.start()
        gate, post = asyncio.Event(), r.client.flow_event

        async def parked(*a):
            await gate.wait()
            return await post(*a)
        r.client.flow_event = parked
        answer = asyncio.create_task(r.engine.realiser.heard("freeze my card"))
        await r.settle()
        assert r.engine.realiser.listening and await r.engine.realiser.heard("something else") is True
        gate.set()
        assert await answer is True
        await r.settle()
        assert r.client.events() == ["ok", "choice_freeze"] and r.engine.view.step == "done"
    run(go)


@pytest.mark.parametrize("start", ["greet", "pick"])
def test_a_say_or_collect_whose_step_was_left_while_its_line_played_acts_no_more(start):
    """Call-state moved the position while the line played: the old step posts no ok and opens no ask on the new one."""
    async def go():
        r = Rig(fixture(start=start))
        gate, say = asyncio.Event(), r.session.say

        async def parked(text, **kw):
            await gate.wait()
            return await say(text, **kw)
        r.session.say = parked
        await r.start()
        r.client.step, r.client.seq = "act", 1
        await r.engine.observed(await r.client.get_flow())
        gate.set()
        await r.settle()
        assert r.client.events() == [] and (("entered", start) not in r.client.calls) and not r.engine.realiser.listening
    run(go)


def test_a_turn_taken_before_a_fault_handoff_is_not_heard_after_it():
    async def go():
        r = Rig(fixture())
        await r.start()
        asks = r.session.said.count(LINES["KEYPAD_ENTRY"])
        assert r.engine.turn_completed("hmm what") is True
        r.engine.halt()
        await r.settle()
        assert r.session.said.count(LINES["KEYPAD_ENTRY"]) == asks
    run(go)


def test_collect_ignores_a_turn_when_no_ask_is_open():
    async def go():
        r = Rig(fixture())
        assert await r.engine.realiser.heard("freeze my card") is False
    run(go)


def test_action_step_worker_makes_no_action_call():
    async def go():
        r = Rig(fixture(start="act"))
        await r.start()
        assert r.session.said == [] and {c[0] for c in r.client.calls} <= {"get_flow_graph", "get_flow"}
        r.client.step, r.client.seq = "done", 1
        await r.engine.observed(await r.client.get_flow())
        await r.settle()
        assert r.engine.view.step == "done" and not r.client.events() and ("entered", "act") not in r.client.calls
    run(go)


def test_action_step_never_posts_failed():
    async def go():
        r = Rig(fixture(start="act"))
        await r.start()
        await r.settle()
        assert "failed" not in r.client.events() and r.client.events() == []
        await r.engine.realiser.enter(r.engine.view, r.session)
        await r.settle()
        assert r.client.events() == [] and all(c[0] != "entered" for c in r.client.calls)
    run(go)


def test_say_and_collect_transitions_log_call_id_flow_step_event(caplog):
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from synapse.workers import flow_direct
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    flow_direct.tracer = provider.get_tracer("t")

    async def go():
        r = Rig(fixture())
        with caplog.at_level(logging.INFO, logger="synapse.workers.flow_direct"):
            await r.start()
            await r.hear("freeze my card")
    run(go)
    msgs = [r.getMessage() for r in caplog.records]
    for step, event in (("pick", "ok"), ("done", "choice_freeze")):
        assert any(f"call {CALL}: flow say_flow@v001 step {step} event {event} via deliver" in m for m in msgs)
    spans = [s for s in exporter.get_finished_spans() if s.attributes["synapse.flow.via"] == "deliver"]
    assert [(s.attributes["synapse.flow.step"], s.attributes["synapse.flow.event"]) for s in spans] == [("pick", "ok"), ("done", "choice_freeze")]
    assert all(s.attributes["langfuse.session.id"] == CALL and s.attributes["synapse.flow"] == "say_flow@v001" for s in spans)


# --- an escalate step reached by a route that is not handoff_human (a `when` route, an error edge)

PERSON = """
schema: 1
flow: say_flow
start: pick
steps:
  pick:
    type: collect
    slot: choice
    prompt_line: KEYPAD_ENTRY
    tries: 1
    timeout_s: 30
    options:
      freeze: [freeze my card, block my card]
      other: [something else]
    on: {choice_freeze: done, choice_other: done, unclear: person, timeout: done}
  person: {type: escalate, queue: general}
  done: {type: end}
"""


class PathClient(FakeClient):
    """FakeClient whose view carries the moves, as call-state's does."""
    def __init__(self, doc):
        super().__init__(doc)
        self.path = []

    def _view(self):
        return super()._view() | {"path": list(self.path)}

    async def flow_event(self, event, from_step, seq):
        await super().flow_event(event, from_step, seq)
        self.path.append({"step": self.step, "event": event})
        return self._view()


class Queue:
    """call-state's escalate route: `answer` is what it returns, or an exception it raises."""
    def __init__(self, answer):
        self.answer, self.raised = answer, []

    async def escalate(self, trigger, reason, attachment=None):
        self.raised.append((trigger, reason, attachment))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def directives(self, after, wait):
        return {"directives": [], "mode": "active"}


QUEUED = {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}


def person_rig(answer):
    doc = loader.load_text(PERSON, fmt="yaml")
    assert validate(doc, CATALOGUE).ok, validate(doc, CATALOGUE).issues
    r = Rig(doc)
    r.client = PathClient(doc)
    r.engine = DirectEngine(r.client, r.session)
    r.session.userdata.client = Queue(answer)
    return r


def test_an_escalate_step_reached_by_a_route_queues_the_caller_and_says_so():
    """Two unclear answers route to the person step: code queues the caller (flow_step) and says call-state's queued line."""
    async def go():
        r = person_rig(QUEUED)
        await r.start()
        await r.hear("hmm what")
        assert r.engine.view.step == "person" and r.session.userdata.client.raised == [("flow_step", "flow", None)]
        assert r.session.said[-1] == lines.ESCALATION["queued"] and r.session.userdata.mode == "waiting"
        assert ("entered", "person") in r.client.calls and r.session.userdata.fault is None and not r.session.shut
    run(go)


@pytest.mark.parametrize("edge", ["handoff_human", "over_limit"])
def test_an_escalate_step_after_handoff_human_or_while_queued_raises_nothing_more(edge):
    """request_human and guard flags queue through /escalate before call-state moves to the step: no second escalation.
    over_limit to a person is taken the same way, on the caller's yes."""
    import dataclasses

    async def go():
        r = person_rig(QUEUED)
        await r.start()
        at = dataclasses.replace(r.engine.view, step="person", type="escalate", seq=1, path=(("person", edge),))
        await r.engine.realiser.enter(at, r.session)
        r.session.userdata.mode = "waiting"
        await r.engine.realiser.enter(dataclasses.replace(at, path=(("person", "no"),)), r.session)
        await r.settle()
        assert r.session.userdata.client.raised == [] and r.session.userdata.fault is None
    run(go)


@pytest.mark.parametrize("answer", [OSError("call-state down"), {"eid": "e1", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}])
def test_an_escalate_step_nobody_can_take_goes_to_the_fault_handoff_never_an_end(answer):
    async def go():
        r = person_rig(answer)
        await r.start()
        await r.hear("hmm what")
        assert r.engine.view.step == "person" and r.session.userdata.fault is not None
        assert lines.ESCALATION["nobody"] not in r.session.said and not r.session.shut and r.session.userdata.end_reason == ""
    run(go)


class MovesTo:
    """An engine whose confirm_over moves call-state to `step_type`, posting before anything is said."""
    def __init__(self, step_type, said):
        self.view, self._type, self._said, self.posted = None, step_type, said, []

    async def confirm_over(self, event):
        self.posted.append((event, len(self._said)))
        self.view = SimpleNamespace(type=self._type)


@pytest.mark.parametrize("step_type, heard", [("escalate", False), ("agent", True)])
def test_a_declined_confirmation_that_routes_to_a_person_does_not_say_the_not_confirmed_line(step_type, heard):
    """declines == 2 sends freeze_confirm's `no` to the person step: the caller is not told 'What would you like to do?'."""
    from synapse.workers.tools.freeze import not_confirmed
    session = FakeSession()
    engine = MovesTo(step_type, session.said)
    ctx = SimpleNamespace(userdata=SimpleNamespace(client=None, engine=engine), session=session)
    asyncio.run(not_confirmed(ctx, "no", lines.FREEZE_NOT_CONFIRMED))
    assert engine.posted == [("no", 0)] and (lines.FREEZE_NOT_CONFIRMED in session.said) is heard

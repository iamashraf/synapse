"""Gap 3: when no person can take the call, a line whose agent only passes callers to a person says one fixed goodbye and
ends through its own `bye` edge. The four cases: flag off, nobody signed in, outside hours, queue timeout."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest

from livekit.agents import StopResponse
from synapse.workers import lines
from synapse.workers.escalation_lines import NO_COLLEAGUE, UNAVAILABLE, escalation_line
from synapse.workers.human import StaffOnCall, make_request_human_tool
from synapse.workers.waiting import DirectivePump

GOODBYE = "I am sorry, I cannot reach a colleague right now. Please call back later. Goodbye."
HUMAN_ONLY = SimpleNamespace(tools=[], on={"handoff_human": "human", "max_turns": "bye", "max_turns": "bye"})
WITH_TOOLS = SimpleNamespace(tools=["list_cards"], on={"handoff_human": "human", "max_turns": "bye"})


class Engine:
    def __init__(self):
        self.delivered, self.seen = [], []

    async def observed(self, view):
        self.seen.append(view)

    async def deliver(self, event, *, said=False):
        self.delivered.append((event, said))


class Client:
    def __init__(self, answer=None, boom=False, directives=None):
        self.answer, self.boom, self.polled = answer, boom, directives

    async def escalate(self, trigger, reason, attachment=None):
        if self.boom == "down":
            raise httpx.ConnectError("call-state down")
        if self.boom:
            req = httpx.Request("POST", "http://cs/escalate")
            raise httpx.HTTPStatusError("no route", request=req, response=httpx.Response(404, request=req))
        return self.answer

    async def directives(self, after, wait, mode=None):
        await asyncio.sleep(0.01)
        if self.polled is None:
            raise RuntimeError("down")
        return self.polled

    async def get_flow(self):
        return {"step": "front"}


class Agent:
    def __init__(self, step):
        self._step, self._claim = step, None

    def _claim_turn(self, kind):
        self._claim = kind
        return True


def setup(step=HUMAN_ONLY, **kw):
    said, engine = [], Engine()
    deps = SimpleNamespace(client=Client(**kw), mode="active", pump=None, engine=engine, end_reason="", end_hint="",
                           call_id="c1", fault=None, lines=lines, staff=StaffOnCall(), ended=asyncio.Event())
    session = SimpleNamespace(say=lambda text, **kw: said.append(text), current_agent=Agent(step))
    return SimpleNamespace(userdata=deps, session=session), said, engine


def run(ctx):
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))


def test_the_goodbye_is_the_fixed_line():
    assert NO_COLLEAGUE == GOODBYE


def test_flag_off_no_route_says_goodbye_and_ends_by_the_bye_edge():
    ctx, said, engine = setup(boom=True)
    run(ctx)
    assert said == [GOODBYE] and engine.delivered == [("max_turns", True)]


def test_call_state_unreachable_on_a_person_only_step_hands_over_and_never_ends():
    """Call-state down is a fault, not "nobody can come". The fault line, a bounded retry, and no bye edge."""
    async def go():
        ctx, said, engine = setup(boom="down")
        engine.halt = lambda: None
        with pytest.raises(StopResponse):
            await make_request_human_tool()(ctx, reason="asked_for_person")
        await asyncio.sleep(0)
        return ctx, said, engine
    ctx, said, engine = asyncio.run(go())
    assert said[0] == lines.FAULT_HANDOFF and GOODBYE not in said and engine.delivered == []
    assert ctx.userdata.fault is not None and ctx.userdata.end_reason == ""


@pytest.mark.parametrize("key", ["nobody", "outside_hours", "escalation_limit"])
def test_nobody_free_or_outside_hours_says_goodbye_not_keep_helping(key):
    ctx, said, engine = setup(answer={"state": "closed", "mode": "active", "directives": [{"seq": 1, "key": key}]})
    run(ctx)
    assert said == [GOODBYE] and engine.delivered == [("max_turns", True)]
    assert escalation_line(key) not in said and UNAVAILABLE not in said


def test_queue_timeout_in_the_pump_says_goodbye_and_ends():
    ctx, said, engine = setup(directives={"directives": [{"seq": 5, "key": "timeout"}], "mode": "active"})

    async def go():
        from synapse.workers.human import end_call_no_colleague
        spoken = []

        async def say(t):
            spoken.append(t)
        pump = DirectivePump(ctx.userdata.client, say, lambda m: None, wait=0, dead_end=lambda: end_call_no_colleague(ctx.userdata, ctx.session))
        task = asyncio.create_task(pump.run())
        await asyncio.sleep(0.05)
        task.cancel()
        return spoken
    spoken = asyncio.run(go())
    assert spoken == [] and said == [GOODBYE] and engine.delivered == [("max_turns", True)]


@pytest.mark.parametrize("make", [
    lambda: setup(WITH_TOOLS, boom=True),
    lambda: setup(WITH_TOOLS, answer={"state": "closed", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}),
])
def test_a_step_with_tools_keeps_the_old_line_and_the_call_goes_on(make):
    ctx, said, engine = make()
    run(ctx)
    assert GOODBYE not in said and said and engine.delivered == []


CAPPED = {"eid": None, "state": "refused", "mode": "active", "directives": [{"seq": 1, "key": "escalation_limit"}]}


@pytest.mark.parametrize("step,line", [(WITH_TOOLS, escalation_line("escalation_limit")), (HUMAN_ONLY, GOODBYE)])
def test_the_cap_answer_with_no_eid_says_its_line_or_the_goodbye(step, line):
    ctx, said, engine = setup(step, answer=CAPPED)
    run(ctx)
    assert said == [line]


def test_real_engine_person_line_flag_off_says_goodbye_once_and_ends_on_bye(tmp_path):
    from fake_llm import call
    from session_harness import harness
    from test_worker_flow import flow_now, settle_posts
    from synapse.flow import lines as flow_lines, store
    import shutil
    root = tmp_path / "flows"
    shutil.copytree(store.FLOWS_ROOT, root)
    flow_lines.bind("main", "person_line", "v001", number=None, label="Main line", exposure="public", approval=None,
                    actor="t", channel="shell", root=root)
    h = harness(tmp_path, engine=True, flows_root=root, responses=[call("person", "request_human", reason="asked_for_person")])
    h.run("person")
    settle_posts(h)
    texts = h.assistant_texts()
    assert texts.count(GOODBYE) == 1 and UNAVAILABLE not in texts
    from synapse.workers.lines import LAPSE
    assert LAPSE not in texts
    assert flow_now(h)["step"] == "bye"


@pytest.mark.parametrize("key", ["queued", "reassure", "accepted", "back_to_ai"])
def test_any_other_directive_keeps_its_own_line_on_a_human_only_step(key):
    ctx, said, engine = setup(answer={"state": "queued", "mode": "waiting", "directives": [{"seq": 1, "key": key}]})
    run(ctx)
    assert said == [escalation_line(key)] and engine.delivered == []


def test_the_goodbye_is_warmed_and_a_chat_call_gets_its_written_wording():
    assert NO_COLLEAGUE in lines.fixed_lines()
    assert lines.CHAT.NO_COLLEAGUE != NO_COLLEAGUE and "Goodbye" not in lines.CHAT.NO_COLLEAGUE
    ctx, said, _ = setup(boom=True)
    ctx.userdata.lines = lines.CHAT
    run(ctx)
    assert said == [lines.CHAT.NO_COLLEAGUE]

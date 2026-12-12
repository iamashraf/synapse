"""Task 11 opus-review fixes (M1, S1 to S5, N1 to N3): each test was written before its fix."""
import pytest

pytest.importorskip("langgraph")
import asyncio

from test_flow_engine_langgraph import P, Real, at, clock, d, lg  # noqa: F401 (clock is a fixture)

from synapse.callstate import flowstate
import httpx
from session_harness import BASE
from synapse.workers.common import CallStateClient


# --- M1

def test_unconfirm_restart_resyncs_without_a_hold(clock, tmp_path):
    """A call-state restart takes the position back from the action step to its confirm step with no move."""
    async def go():
        w = Real(tmp_path)
        await w.to_action_step()
        flowstate.unconfirm(w.app.state.calls[w.id]["flow"], w.clk())
        await w.engine.observed(await w.engine.client.get_flow())
        assert w.engine.view.step == "freeze_confirm" and w.engine.holds == 0 and w.engine.session.said == []
        assert await at(w.engine) == ("freeze_confirm__wait",)
        await w.engine.aclose()
    asyncio.run(go())


# --- S1: a model for the action and confirm steps, with no tools

import pytest  # noqa: E402
from fake_llm import call, say  # noqa: E402
from session_harness import lost_card_harness  # noqa: E402
from test_flow_graph_llm import graph_llm  # noqa: E402
from test_worker_flow import Scripted, chunk, collect, flow_now, flows_for, settle_posts, tool_set  # noqa: E402

from livekit.agents.llm import ChoiceDelta  # noqa: E402
from synapse.workers import lines  # noqa: E402


@pytest.mark.parametrize("step", ["freeze", "freeze_confirm"])
def test_graph_llm_answers_on_action_and_confirm_steps_with_no_tools(step):
    inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="hi"))])
    out = asyncio.run(collect(graph_llm(inner, step), tool_set()))
    assert [c.delta.content for c in out] == ["hi"] and inner.offered == [[]]


def test_graph_llm_still_refuses_say_collect_and_end_steps():
    from synapse.flow import loader
    from synapse.flow.graphview import graph_view
    from test_flow_graph_llm import NoGraph
    from test_worker_flow import VIEW
    from test_worker_flow_steps import fixture
    from synapse.workers.flow_engine import PositionView
    from synapse.workers.flow_langgraph import GraphLLM
    g = graph_view(fixture())
    for step in ("greet", "pick", "done"):  # say, collect, end
        node = next(n for n in g["nodes"] if n["id"] == step)
        view = PositionView.from_view({**VIEW, "step": step, "type": node["type"]}, g)
        inner = Scripted([chunk(delta=ChoiceDelta(role="assistant", content="never"))])
        with pytest.raises(Exception):
            asyncio.run(collect(GraphLLM(inner, lambda: view), tool_set()))
        assert inner.offered == []


def test_caller_turns_in_the_action_window_get_a_reply_not_model_trouble(tmp_path, monkeypatch):
    """v002: freeze_card raises after a yes. Call-state stays on the action step until its expiry; the caller talks."""
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    h = lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v002"), responses=[
        call("freeze my debit card", "request_freeze", card="card-1"), say("hello", "Still here."), say("anyone", "Yes.")])
    async def boom(card, **kw):
        raise ConnectionError("lost")
    h.deps.client.freeze_card = boom
    h.deps.client.list_cards = boom  # the status read fails too: nothing tells call-state the outcome
    h.run("freeze my debit card")
    h.run("yes")
    settle_posts(h)
    assert flow_now(h)["step"] == "freeze" == h.engine.view.step  # stuck on the action step, as in the review
    h.run("hello")
    h.run("anyone")
    texts = " ".join(h.assistant_texts())
    assert "Still here." in texts and lines.MODEL_TROUBLE not in texts and lines.MODEL_CLOSING not in texts
    assert h.engine.holds == 0


# --- S2: the freezer scenarios on v002 (an action step between the confirm and lost_card)

from test_confirm import R1, R2, bank_actions, in_task  # noqa: E402

from fake_llm import calls  # noqa: E402
from synapse.workers import base  # noqa: E402


def freezer_v002(tmp_path, monkeypatch, **kw):
    monkeypatch.setenv("FLOW_ENGINE", "langgraph")
    return lost_card_harness(tmp_path, engine=True, flows_root=flows_for(tmp_path, "v002"), responses=kw.pop(
        "responses", [call("freeze my debit card", "request_freeze", card="card-1")]), **kw)


def after_freeze(h):
    settle_posts(h)
    assert h.engine.holds == 0 and flow_now(h)["step"] == "lost_card" == h.engine.view.step
    assert h.runner.run(_at(h.engine)) == ("lost_card__wait",)


async def _at(e):
    return (await e._lg.aget_state(e._cfg)).next


def test_v002_yes_freezes_and_the_graph_waits_at_lost_card(tmp_path, monkeypatch):
    h = freezer_v002(tmp_path, monkeypatch)
    h.run("freeze my debit card")
    h.run("yes")
    assert h.card() == "frozen"
    after_freeze(h)


def test_v002_slow_bank_does_not_trigger_model_trouble(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.1)
    h = freezer_v002(tmp_path, monkeypatch, delay={"freeze_card": 0.3})
    h.run("freeze my debit card")
    h.run("yes")
    assert h.card() == "frozen" and lines.MODEL_TROUBLE not in " ".join(h.assistant_texts())
    after_freeze(h)


def test_v002_two_cards_in_one_turn_are_queued(tmp_path, monkeypatch):
    h = freezer_v002(tmp_path, monkeypatch, responses=[
        calls("freeze both", ("request_freeze", {"card": "card-1"}), ("request_freeze", {"card": "card-2"}))])
    h.run("freeze both")
    assert in_task(h) and h.said(R1) and not any(s.text == R2 for s in h.says)
    h.run("yes")
    assert in_task(h) and any(s.text == R2 for s in h.says)
    h.run("yes")
    assert h.card("card-1") == h.card("card-2") == "frozen" and not h.deps.freeze_lock.locked()
    assert h.engine.holds == 0 and bank_actions(h).count("freeze_card") == 2


# --- S3: a failed first drive makes start() raise (the worker then runs the legacy path)

from test_flow_engine_langgraph import P, lg  # noqa: E402,F811
from test_worker_flow_engine import d  # noqa: E402,F811


def test_a_failed_first_drive_makes_start_raise(clock):
    async def go():
        e, c, r, _ = lg(flow=d("lost_card", seq=2, effects_done=False))

        async def boom(view, session, *, first=False):
            raise RuntimeError("no agent")
        r.enter = boom
        with pytest.raises(RuntimeError):
            await e.start()
        await e.aclose()
    asyncio.run(go())


# --- S4: a failed run leaves no stale graph seq behind

def test_a_failing_effect_then_a_good_view_is_no_false_mismatch(clock):
    async def go():
        e, c, r, _ = lg(flow=d("lost_card", seq=2))
        await e.start()
        orig, fail = r.enter, [True]

        async def flaky(view, session, *, first=False):
            if fail and fail.pop():  # fails once; an empty list used to raise IndexError here, hidden by the silent log
                raise RuntimeError("realiser")
            return await orig(view, session, first=first)
        r.enter = flaky  # the first node run in a replay raises: the run fails half way
        await e.observed(d("freeze_confirm", seq=3, deadline_in=100.0, path=P(("freeze_confirm", "confirm_request_freeze"))))
        await e.observed(d("lost_card", seq=5, path=P(("freeze_confirm", "confirm_request_freeze"), ("lost_card", "no"))))
        # the failed run held once (audible); the good view after it is no second, false mismatch
        assert e.total_holds == 1 and e.holds == 0 and e.view.step == "lost_card" and await at(e) == ("lost_card__wait",)
        await e.aclose()
    asyncio.run(go())


# --- S5: a slow deliver response never moves the cached view back

from test_flow_engine_langgraph import Rec  # noqa: E402
from test_worker_flow_engine import DOC, FakeClient, FakeSession  # noqa: E402
from synapse.workers.flow_direct import DirectEngine  # noqa: E402
from synapse.workers.flow_langgraph import LangGraphEngine  # noqa: E402
from seed_agents import FrontDoor  # noqa: E402


def engine_of(kind, c):
    return kind(c, FakeSession(FrontDoor(step=DOC.steps["front"])), Rec())


@pytest.mark.parametrize("kind", [DirectEngine, LangGraphEngine])
def test_a_slow_deliver_response_does_not_move_the_view_back(clock, kind):
    async def go():
        c = FakeClient(flow=d("freeze_confirm", seq=2, deadline_in=100.0), events=[d("lost_card", seq=3, path=P(("lost_card", "no")))])
        e = engine_of(kind, c)
        orig = c.flow_event

        async def slow(event, from_step, seq):
            r = await orig(event, from_step, seq)
            await e.observed(d("lost_card", seq=4, path=P(("lost_card", "no"), ("lost_card", "spoken"))))  # newer, taken while this one was in flight
            return r
        c.flow_event = slow
        await e.start()
        await e.deliver("no")
        assert e.view.seq == 4
        await e.aclose()
    asyncio.run(go())


# --- N1: aclose settles the queued waiters

def test_aclose_settles_queued_jobs(clock):
    async def go():
        e, c, r, _ = lg(flow=d("lost_card", seq=2))
        await e.start()
        e._driver.cancel()
        await asyncio.gather(e._driver, return_exceptions=True)  # the driver is gone: a job queued now would park its waiter
        fut = asyncio.get_running_loop().create_future()
        e._jobs.put_nowait((e.view, False, fut))
        await e.aclose()
        assert fut.done() and fut.result() is None
    asyncio.run(go())


# --- N2: deliver refuses a non-worker event locally

@pytest.mark.parametrize("kind", [DirectEngine, LangGraphEngine])
@pytest.mark.parametrize("event", ["yes", "handoff_lost_card", "confirm_freeze"])
def test_deliver_refuses_a_non_worker_event_without_asking_call_state(clock, kind, event):
    async def go():
        c = FakeClient(flow=d("lost_card", seq=2))
        e = engine_of(kind, c)
        await e.start()
        assert await e.deliver(event) is e.view and e.session.said == []
        assert not [x for x in c.calls if x[0] == "event"]
        await e.aclose()
    asyncio.run(go())


# --- N3: a spoken entry after the timeout entry still says LAPSE

@pytest.mark.parametrize("kind", [DirectEngine, LangGraphEngine])
def test_lapse_is_said_when_a_spoken_entry_follows_the_timeout_entry(clock, kind):
    bye = d("bye", seq=2, path=P(("bye", "timeout"), ("bye", "spoken")))

    async def seen():
        e = engine_of(kind, FakeClient(flow=d("front", seq=1)))
        await e.start()
        await e.observed(bye)
        assert e.session.said == [lines.LAPSE]
        await e.aclose()

    async def reread():
        c = FakeClient(flow=d("front", seq=1), events=[{"refused": "not_due", "status": 409}])
        e = engine_of(kind, c)
        await e.start()
        c.flow = bye
        await e.deliver("timeout")
        assert e.session.said == [lines.LAPSE]
        await e.aclose()
    asyncio.run(seen())
    asyncio.run(reread())


# --- item 8: after a restart mid-confirmation the resumed agent must ask again before it confirms

class RealOn(Real):
    """Real, with the engine kind chosen (the direct engine has no graph to spy on)."""
    def __init__(self, tmp_path, kind):
        super().__init__(tmp_path)
        self.kind = kind

    def card_status(self):
        return self.app.state.bank.execute("SELECT status FROM cards WHERE card_id='CARD-1001-A'").fetchone()[0]

    async def open(self):
        call = (await self.http.post("/calls")).json()
        self.id = call["call_id"]
        self.auth = {"Authorization": f"Bearer {self.app.state.calls[self.id]['worker_token']}",
                     "X-Caller-Sid": "PA_first"}  # int-3: worker requests carry the caller's sid once it has joined
        await self.http.post(f"/calls/{self.id}/caller_joined", json={"sid": "PA_first"}, headers=self.auth)
        await self.http.post(f"/calls/{self.id}/verify", headers={"X-Keypad-Token": call["keypad_token"]},
                             json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"})
        client = CallStateClient(self.id, self.app.state.calls[self.id]["worker_token"], agent="front_door",
                                 base_url=BASE, transport=httpx.ASGITransport(app=self.app))
        client.caller_sid = "PA_first"
        self.engine = self.kind(client, FakeSession(FrontDoor(step=DOC.steps["front"])), Rec())
        await self.engine.start()


@pytest.mark.parametrize("kind", [DirectEngine, LangGraphEngine])
def test_after_a_restart_confirm_freeze_needs_a_new_request_freeze(clock, tmp_path, kind):
    async def go():
        w = RealOn(tmp_path, kind)
        await w.open()
        await w.http.post(f"/calls/{w.id}/handoff", json={"to": "lost_card"}, headers=w.auth)
        r = await w.http.post(f"/calls/{w.id}/joined?flow=true", json={"agent": "lost_card"}, headers=w.auth)
        await w.engine.observed(r.json()["flow"])
        await w.act("request_freeze")
        await w.act("confirm_freeze")
        assert w.engine.view.step == "freeze"
        call = w.app.state.calls[w.id]
        flowstate.unconfirm(call["flow"], w.clk())  # the restart: the yes is gone, the position is back at the confirm step
        call["pending"] = None  # the resumed agent's join drops the freeze the previous one asked for
        await w.engine.observed(await w.engine.client.get_flow())
        assert w.engine.view.step == "freeze_confirm"
        assert (await w.act("confirm_freeze")).status_code == 403  # it never asked the caller: refused
        assert flowstate.step_of(call["flow"]).type == "confirm" and w.card_status() == "active"
        assert (await w.act("request_freeze")).status_code == 200  # asks again, hears the read-back
        assert w.engine.view.step == "freeze_confirm"
        assert (await w.act("confirm_freeze")).status_code == 200  # the caller's yes
        assert (await w.act("freeze_card")).status_code == 200
        assert w.engine.view.step == "lost_card" and w.card_status() == "frozen" and w.engine.holds == 0
        assert w.engine.session.said == []
        await w.engine.aclose()
    asyncio.run(go())


# --- a say/action cycle in a pinned doc ends the resync with a refusal, not a spin

def test_resync_on_a_say_action_cycle_raises_instead_of_looping():
    from types import SimpleNamespace as NS
    from synapse.workers.flow_engine import FlowRefused
    from synapse.workers.flow_langgraph import LangGraphEngine, _Drive
    steps = {"s": NS(type="say", required=False, on={"ok": "a"}), "a": NS(type="action", on={"ok": "s"})}
    e = object.__new__(LangGraphEngine)
    e._doc = NS(steps=steps, start="s")
    view = NS(step="s", seq=5, effects_done=False)
    with pytest.raises(FlowRefused):
        asyncio.run(asyncio.wait_for(e._resync(_Drive(view=view, first=False)), 5))

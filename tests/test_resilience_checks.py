"""Lane 6 step 2: read-only resilience checks of four demo cells. Tests pin the CURRENT behaviour; a test marked
xfail(strict=True) exposes a defect (it passes the day the defect is fixed, and strict then asks for the mark to go).
A: double submit of a money step. B: call-state down mid-call. C: escalation with nobody or a failing route.
D: memory recall failing inside lost_card / front_door."""
import asyncio
import contextlib
import shutil
from types import SimpleNamespace

import httpx
import pytest
from fake_llm import call, say
from livekit.agents import StopResponse
from session_harness import Down, lost_card_harness

from synapse.flow import store
from synapse.workers import front_door, lines, lost_card
from synapse.workers.common import CallStateClient, MemoryClient
from synapse.workers.escalation_lines import UNAVAILABLE, escalation_line
from synapse.workers.human import make_request_human_tool
from synapse.workers.waiting import DirectivePump, gate

REFUSAL_WORDS = ("refused", "no pending", "not confirmed", "already")


def committed_flows(tmp_path):
    return shutil.copytree(store.FLOWS_ROOT, tmp_path / "flows")  # the committed binding grants the order tool


def counts(h):
    acts = h.allowed_actions()
    return {n: acts.count(n) for n in ("request_freeze", "confirm_freeze", "freeze_card",
                                       "request_order_card", "confirm_order_card", "order_card", "open_dispute")}


# ---------------------------------------------------------------- A: double submit

def test_A_a_second_yes_after_the_freeze_runs_nothing(tmp_path):
    """Two yes's: the confirmation task is gone after the first, so the second is an ordinary turn for the model."""
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1"),
                                               say("yes", "Your card is already frozen.")])
    h.run("freeze my debit card")
    h.run("yes")
    h.run("yes")
    assert h.card() == "frozen"
    assert counts(h)["freeze_card"] == 1 and counts(h)["confirm_freeze"] == 1 and counts(h)["request_freeze"] == 1
    assert h.assistant_texts().count(lines.frozen_line("debit", "1111")) == 1


def test_A_a_replayed_confirm_or_freeze_after_it_ran_is_refused_by_callstate(tmp_path):
    """A retried tool call or a replayed worker request (same handle) after the freeze: 403 as data, nothing written."""
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    h.run("freeze my debit card")
    h.run("yes")
    c = h.deps.client
    for replay in (c.confirm_freeze, c.freeze_card):
        r = h.runner.run(replay("card-1"))
        assert "refused" in r and any(w in r["refused"] for w in REFUSAL_WORDS), r
    assert counts(h)["freeze_card"] == 1 and h.card() == "frozen"


def test_A_a_freeze_whose_answer_was_lost_is_not_executed_twice_on_a_replay(tmp_path):
    """Ambiguous timeout: the bank froze it, the answer was lost. The worker asks the bank (list_cards) and says so;
    a replay of freeze_card afterwards writes nothing."""
    h = lost_card_harness(tmp_path, responses=[call("freeze my debit card", "request_freeze", card="card-1")])
    real = h.deps.client.freeze_card

    async def lost(card):
        await real(card)
        raise httpx.ReadTimeout("slow")
    h.deps.client.freeze_card = lost
    h.run("freeze my debit card")
    h.run("yes")
    assert lines.FREEZE_DONE_LATE in h.assistant_texts()
    h.deps.client.freeze_card = real
    assert "refused" in h.runner.run(real("card-1"))
    assert counts(h)["freeze_card"] == 1


def test_A_a_second_freeze_request_on_a_frozen_card_is_a_fixed_line_not_a_read_back(tmp_path):
    h = lost_card_harness(tmp_path, responses=[call("freeze", "request_freeze", card="card-1"),
                                               call("again", "request_freeze", card="card-1")])
    h.run("freeze")
    h.run("yes")
    h.run("again")
    assert h.assistant_texts()[-1] == lines.FREEZE_ALREADY
    assert counts(h)["request_freeze"] == 1  # the refusal is audited as refused, not allowed


def test_A_a_second_order_for_the_same_card_is_refused_and_nothing_is_written(tmp_path):
    h = lost_card_harness(tmp_path, flows_root=committed_flows(tmp_path),
                          responses=[call("replace my debit card", "order_replacement_card", card="card-1"),
                                     call("again", "order_replacement_card", card="card-1")])
    h.run("replace my debit card")
    h.run("yes")
    h.run("again")
    assert counts(h)["order_card"] == 1 and counts(h)["request_order_card"] == 1
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 1
    c = h.deps.client
    for replay in (c.confirm_order_card, c.order_card):
        assert "refused" in h.runner.run(replay("card-1"))
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 1


def test_A_the_second_order_is_answered_by_a_fixed_line_not_model_text(tmp_path):
    h = lost_card_harness(tmp_path, flows_root=committed_flows(tmp_path),
                          responses=[call("replace", "order_replacement_card", card="card-1"),
                                     call("again", "order_replacement_card", card="card-1")])
    h.run("replace")
    h.run("yes")
    n = len(h.says)
    h.run("again")
    assert [s.text for s in h.says[n:]] == [lines.ORDER_ALREADY] and lines.ORDER_ALREADY in lines.fixed_lines()
    assert "already ordered" not in " ".join(h.tool_outputs())


def test_A_open_dispute_is_refused_by_callstate_even_if_a_worker_calls_it(tmp_path):
    """The model has no dispute tool and call-state refuses open_dispute for everyone (policy OFF)."""
    h = lost_card_harness(tmp_path, responses=[])
    c = h.deps.client
    h.runner.run(c.list_transactions())
    r = h.runner.run(c.open_dispute("txn-1", "not me"))
    assert r["refused"] and counts(h)["open_dispute"] == 0
    assert h.runner.run(c.open_dispute("txn-1", "not me"))["refused"] == r["refused"]  # a replay is refused the same way


# ---------------------------------------------------------------- B: call-state down mid-call

def test_B_a_failed_record_read_never_stops_the_turn_and_says_nothing_extra(tmp_path):
    """_tell_verification swallows the failure (log, type only): no spoken line, the model answers on its last-known tier."""
    h = lost_card_harness(tmp_path, responses=[say("hello", "How can I help?")], fail_on="get_record")
    h.run("hello")
    assert h.assistant_texts()[-1] == "How can I help?" and not [s for s in h.says if s.text != lines.GREETING]


@pytest.mark.parametrize("tool,args", [("list_cards", {}), ("check_balance", {}), ("list_transactions", {}),
                                       ("request_freeze", {"card": "card-1"}), ("order_replacement_card", {"card": "card-1"})])
def test_B_the_caller_hears_a_fixed_line_when_the_bank_is_down(tmp_path, tool, args):
    """Each bank tool with call-state down: BANK_DOWN said by code (in the fixed set), no instruction text for the model."""
    h = lost_card_harness(tmp_path, responses=[call("go", tool, **args)], client=Down())
    h.run("go")
    spoken = [s.text for s in h.says if s.text != lines.GREETING]
    assert spoken == [lines.BANK_DOWN] and lines.BANK_DOWN in lines.fixed_lines()
    assert h.tool_outputs() == [""]  # StopResponse: the model gets no tool result to word


def test_B_call_state_dying_during_the_read_back_ends_in_the_fixed_failed_line_and_no_exception(tmp_path):
    """request_freeze works, then every later call-state call fails (confirm_freeze, get_flow in the finally):
    FREEZE_FAILED by code, nothing frozen, lock free. confirm_over* swallow their own errors, so the finally cannot
    replace StopResponse with an exception."""
    h = lost_card_harness(tmp_path, responses=[call("freeze", "request_freeze", card="card-1")])
    c = h.deps.client

    async def dead(*a, **k):
        raise httpx.ConnectError("down")
    for name in ("confirm_freeze", "freeze_card", "get_flow", "flow_event", "list_cards"):
        setattr(c, name, dead)
    h.run("freeze")
    h.run("yes")
    assert lines.FREEZE_FAILED in h.assistant_texts() and h.card() == "active" and not h.deps.freeze_lock.locked()
    assert len(h.tool_outputs()) <= 1 and "Error" not in (h.tool_outputs() or [""])[-1]


def test_B_a_freeze_with_call_state_down_freezes_nothing_and_holds_no_lock(tmp_path):
    h = lost_card_harness(tmp_path, responses=[call("freeze", "request_freeze", card="card-1")], client=Down())
    h.run("freeze")
    assert not h.deps.freeze_lock.locked() and h.card() == "active"


def test_B_client_posts_that_feed_the_live_view_never_raise_when_call_state_is_down():
    """Transcript, update, speaking, cut: a dead service gives None/False. agent.py queues transcript lines and a
    separate task posts them (agent.py post_transcript), so a 5 s timeout never sits in a turn."""
    def boom(request):
        raise httpx.ConnectError("down")
    c = CallStateClient("c1", "t", agent="front_door", base_url="http://x", transport=httpx.MockTransport(boom))

    async def go():
        assert await c.transcript("caller", "hi") is None
        assert await c.transcript("agent", "hi") is None
        assert await c.transcript_update(0, "hi") is False
        assert await c.speaking("caller", True) is False
        assert await c.transcript_cut("agent") is False
        for read in (c.get_record, c.get_state, c.list_cards):
            with pytest.raises(httpx.ConnectError):  # reads and actions raise: each call site must catch (see B table)
                await read()
    asyncio.run(go())


def test_B_a_failed_cancel_in_waiting_mode_is_silent_and_keeps_waiting():
    """Pins the current behaviour: the turn is dropped with no spoken line (gate has no session), mode stays waiting."""
    class Dead:
        async def cancel_escalation(self):
            raise httpx.ConnectError("down")
    deps = SimpleNamespace(mode="waiting", client=Dead())
    with pytest.raises(StopResponse):
        asyncio.run(gate(deps, "never mind"))
    assert deps.mode == "waiting"


def test_B_the_pump_keeps_polling_after_call_state_errors():
    class Flaky:
        def __init__(self):
            self.n = 0

        async def directives(self, after, wait, mode=None):
            self.n += 1
            if self.n < 3:
                raise httpx.ConnectError("down")
            raise asyncio.CancelledError

    async def go():
        said = []
        pump = DirectivePump(Flaky(), said.append, lambda m: None, backoff=0)
        with pytest.raises(asyncio.CancelledError):
            await pump.run()
        assert pump.client.n == 3 and said == []
    asyncio.run(go())


# ---------------------------------------------------------------- C: escalation with nobody / a failing route

def human_ctx(client, mode="active"):
    said = []
    agent = SimpleNamespace(_claim=None)
    agent._claim_turn = lambda kind: (setattr(agent, "_claim", kind), True)[1]
    deps = SimpleNamespace(client=client, mode=mode, pump=None)
    return SimpleNamespace(userdata=deps, session=SimpleNamespace(say=said.append, current_agent=agent)), deps, said


def _timeout(r):
    raise httpx.ReadTimeout("slow")


@pytest.mark.parametrize("handler", [
    lambda r: httpx.Response(503, json={"detail": "boom"}),
    lambda r: httpx.Response(404, json={"detail": "Not Found"}),  # flag off: the route is absent
    _timeout,
], ids=["5xx", "route-absent", "timeout"])
def test_C_a_failing_escalate_route_says_the_fixed_unavailable_line_and_the_call_goes_on(handler):
    client = CallStateClient("c1", "t", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(handler))
    ctx, deps, said = human_ctx(client)
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [UNAVAILABLE] and deps.mode == "active"


def test_C_the_unavailable_line_is_in_the_pre_rendered_fixed_set():
    assert UNAVAILABLE in lines.fixed_lines()


def test_C_nobody_ready_is_the_fixed_nobody_line_and_the_mode_stays_active():
    class Nobody:
        async def escalate(self, *a, **k):
            return {"state": "closed", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}
    ctx, deps, said = human_ctx(Nobody())
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [escalation_line("nobody")] and deps.mode == "active"


def test_C_a_request_human_with_the_route_absent_leaves_the_flow_position_and_the_next_turn_working(tmp_path):
    """Real call-state without ESCALATION_HUMANS (no /escalate route): UNAVAILABLE by code, the agent is still the
    active one in call-state, and the next caller turn reaches the model."""
    h = lost_card_harness(tmp_path, start=lambda **kw: lost_card.LostCard(humans=True, **kw),
                          responses=[call("a person please", "request_human", reason="asked_for_person"),
                                     say("cards", "Sure.")])
    h.run("a person please")
    assert UNAVAILABLE in [s.text for s in h.says]
    assert h.record()["active"] == "lost_card" and h.deps.mode == "active"
    h.run("cards")
    assert h.assistant_texts()[-1] == "Sure."


def test_C_a_timeout_after_the_server_queued_the_caller_says_queued_not_unavailable():
    """Ambiguous timeout: call-state queued the caller but the answer was lost. The tool asks call-state (one read, no wait):
    the caller hears the queued line and the mode is waiting; UNAVAILABLE ('I'll keep helping you myself') is never said."""
    async def esc(*a, **k):
        raise httpx.ReadTimeout("slow")

    async def directives(after, wait):
        assert wait == 0
        return {"directives": [{"seq": 1, "key": "queued"}], "mode": "waiting"}
    ctx, deps, said = human_ctx(SimpleNamespace(escalate=esc, directives=directives))
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [escalation_line("queued")] and deps.mode == "waiting"


def test_C_a_timeout_when_the_server_did_not_queue_the_caller_still_says_unavailable():
    async def esc(*a, **k):
        raise httpx.ReadTimeout("slow")

    async def directives(after, wait):
        return {"directives": [], "mode": "active"}
    ctx, deps, said = human_ctx(SimpleNamespace(escalate=esc, directives=directives))
    with pytest.raises(StopResponse):
        asyncio.run(make_request_human_tool()(ctx, reason="asked_for_person"))
    assert said == [UNAVAILABLE] and deps.mode == "active"


# ---------------------------------------------------------------- E: waiting mode (a signed-in agent who is not Ready)

def test_E_the_first_dropped_turn_in_waiting_mode_says_the_notice_once_and_the_model_is_not_asked(tmp_path):
    h = lost_card_harness(tmp_path, responses=[say("hello", "never said")])
    h.deps.mode = "waiting"
    h.run("hello")
    h.run("hello again")
    notices = [s.text for s in h.says if s.text == lines.WAITING_NOTICE]
    assert notices == [lines.WAITING_NOTICE] and lines.WAITING_NOTICE in lines.fixed_lines()
    assert h.assistant_texts()[-1] != "never said" and "chat" in lines.WAITING_NOTICE and "carry on" in lines.WAITING_NOTICE


def test_E_the_notice_is_not_said_in_active_or_passive_mode_or_for_a_cancel():
    said = []
    for mode in ("active", "passive"):
        d = SimpleNamespace(mode=mode, client=None)
        with contextlib.suppress(StopResponse):
            asyncio.run(gate(d, "hello", lambda: said.append(1)))
    class C:
        async def cancel_escalation(self):
            return {}
    d = SimpleNamespace(mode="waiting", client=C())
    asyncio.run(gate(d, "never mind", lambda: said.append(1)))
    assert said == [] and d.mode == "active"


def test_E_the_wait_is_bounded_by_the_seeded_queue_max_wait_of_180_seconds():
    """The bound lives in call-state: the seeded queue's max_wait_s is the deadline set at queueing (R3). That the timeout line
    follows and the mode returns to active is pinned by test_escalation_engine (181 s)."""
    import sqlite3

    from synapse.escalation import machine
    from synapse.escalation.model import Snapshot
    from synapse.escalation.store import EscalationStore
    q = EscalationStore(sqlite3.connect(":memory:", isolation_level=None)).queue_for("front_door")
    assert q.max_wait_s == 180
    snap = Snapshot(q.ring_s, q.max_wait_s, q.sl_target_s, q.wrapup_s, q.skills, 60, True)
    mv = machine.open_escalation(machine.Trigger("caller_request", "x", "normal"), machine.StepCtx(1000.0, True, True, snap))
    assert machine.Deadline("max_wait", 1180.0) in mv.effects and machine.SetMode("waiting") in mv.effects


# ---------------------------------------------------------------- D: recall failing

class Mem:
    def __init__(self, exc=None, entries=None):
        self.exc, self.entries, self.n = exc, entries, 0

    async def recall(self, q):
        self.n += 1
        if self.exc:
            raise self.exc
        return self.entries


class Counted:
    """A real memory client that notes each recall reaching it."""
    def __init__(self, inner):
        self.inner, self.n = inner, 0

    async def recall(self, q):
        self.n += 1
        return await self.inner.recall(q)


def recall(memory, guard_unsent=False):
    """The tool with a call-state client: without one, `client.guard_unsent` raised and the broad except hid it."""
    a = lost_card.LostCard.__new__(lost_card.LostCard)
    a._claim = None
    said = []
    deps = SimpleNamespace(memory=memory, call_id="c1", lines=lines, evidence=SimpleNamespace(tool=lambda *a: None),
                           client=SimpleNamespace(guard_unsent=guard_unsent))
    ctx = SimpleNamespace(userdata=deps, session=SimpleNamespace(say=said.append, userdata=deps),  # checking() reads session.userdata
                          with_filler=lambda *a, **k: contextlib.nullcontext())
    return asyncio.run(lost_card.LostCard.recall_memory._func(a, ctx, "last time")), said


def status_error(code, text=""):
    return httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://m/secret-host"),
                                 response=httpx.Response(code, text=text))


@pytest.mark.parametrize("exc", [httpx.ConnectError("secret-host:9"), httpx.ReadTimeout("secret-host"), status_error(500, "secret-trace"),
                                 status_error(403, "other"), ValueError("secret"), KeyError("entries")],
                         ids=["refused", "timeout", "500", "403-other", "garbage", "missing-key"])
def test_D_recall_failure_gives_the_model_one_plain_sentence_and_no_raw_error(exc):
    mem = Mem(exc)
    out, said = recall(mem)
    assert out == "Earlier calls are not available right now." and said == [] and mem.n == 1


def test_D_an_unverified_403_is_the_refusal_with_the_keypad_hint():
    mem = Mem(status_error(403, '{"detail":"caller not verified"}'))
    out, _ = recall(mem)
    assert out.startswith("Refused: caller unverified") and "keypad" in out and mem.n == 1


def test_D_a_flagged_turn_not_yet_recorded_refuses_before_memory_is_asked():
    mem = Mem(entries=[])
    out, _ = recall(mem, guard_unsent=True)
    assert out.startswith("Refused: call locked") and mem.n == 0


@pytest.mark.parametrize("body", ["not json", "[1]", '{"nope": 1}', '{"entries": [{"kind": "summary"}]}', '{"entries": "oops"}'],
                         ids=["not-json", "list", "no-entries", "entry-missing-ts", "entries-string"])
def test_D_a_garbage_memory_answer_through_the_real_client_is_caught(body):
    mem = Counted(MemoryClient("c1", "t", agent="lost_card", base_url="http://m", transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body))))
    out, _ = recall(mem)
    assert out == "Earlier calls are not available right now." and mem.n == 1


# passes by accident: len(None) in the tool's log line raises, and the broad except answers "not available"
def test_D_a_null_entries_answer_is_not_reported_as_no_earlier_calls():
    mem = Counted(MemoryClient("c1", "t", agent="lost_card", base_url="http://m",
                               transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"entries": None}))))
    out, _ = recall(mem)
    assert out == "Earlier calls are not available right now." and mem.n == 1


def test_D_front_door_has_no_recall_and_its_only_call_state_read_says_the_fixed_bank_down_line():
    assert not hasattr(front_door.FrontDoor, "recall_memory")
    a = front_door.FrontDoor.__new__(front_door.FrontDoor)
    deps, said = SimpleNamespace(client=Down(), lines=lines), []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(front_door.FrontDoor, "session", property(lambda self: SimpleNamespace(userdata=deps, say=said.append)))
        with pytest.raises(StopResponse):
            ctx = SimpleNamespace(session=SimpleNamespace(userdata=deps), with_filler=lambda *a, **k: contextlib.nullcontext())
            asyncio.run(front_door.FrontDoor.check_verification._func(a, ctx))
    assert said == [lines.BANK_DOWN]

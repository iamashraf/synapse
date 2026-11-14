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


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="DEFECT (should-fix): a second order for an ordered card returns 'Refused: already ordered. "
                   "Do not retry; explain to the caller.' to the MODEL, so the caller hears model-worded text; "
                   "request_freeze says FREEZE_ALREADY by code. Fix: in _order, on r['refused']=='already ordered' "
                   "say a fixed line and raise StopResponse.")
def test_A_the_second_order_is_answered_by_a_fixed_line_not_model_text(tmp_path):
    h = lost_card_harness(tmp_path, flows_root=committed_flows(tmp_path),
                          responses=[call("replace", "order_replacement_card", card="card-1"),
                                     call("again", "order_replacement_card", card="card-1")])
    h.run("replace")
    h.run("yes")
    n = len(h.says)
    h.run("again")
    assert "already ordered" not in h.tool_outputs()[-1] and len(h.says) > n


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


def test_B_a_bank_tool_with_call_state_down_returns_plain_text_to_the_model_and_leaks_nothing(tmp_path):
    h = lost_card_harness(tmp_path, responses=[call("cards", "list_cards"), call("balance", "check_balance"),
                                               call("txns", "list_transactions")], client=Down())
    for t in ("cards", "balance", "txns"):
        out = h.tool_output(t)
        assert out == "Cannot reach the bank right now. Tell the caller you cannot help at the moment."


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="DEFECT (should-fix): with call-state down, list_cards / check_balance / list_transactions / "
                   "request_freeze / order_replacement_card / check_verification return an instruction string to the model; the "
                   "caller hears whatever the MODEL says (not a fixed lines.py line, and it may promise). Fix: say a fixed "
                   "BANK_DOWN line by code and raise StopResponse in those excepts (as knowledge does with KNOWLEDGE_DOWN).")
def test_B_the_caller_hears_a_fixed_line_when_the_bank_is_down(tmp_path):
    h = lost_card_harness(tmp_path, responses=[call("cards", "list_cards")], client=Down())
    h.run("cards")
    assert any(s.text in lines.fixed_lines() for s in h.says if s.text != lines.GREETING)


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

        async def directives(self, after, wait):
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


def test_C_the_unavailable_line_is_worker_only_text_outside_the_pre_rendered_fixed_set():
    assert UNAVAILABLE not in lines.fixed_lines()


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


def test_C_a_timeout_after_the_server_queued_the_caller_says_unavailable_then_the_pump_corrects_the_mode():
    """Ambiguous timeout: call-state queued the caller but the answer was lost. The caller hears UNAVAILABLE ('I'll keep
    helping you myself'); the pump's next poll delivers the queued directive and mode=waiting, so the agent then goes quiet
    and the queued line follows. Pins the sequence (a contradiction, not a hang)."""
    async def go():
        async def esc(*a, **k):
            raise httpx.ReadTimeout("slow")
        ctx, deps, said = human_ctx(SimpleNamespace(escalate=esc))
        with pytest.raises(StopResponse):
            await make_request_human_tool()(ctx, reason="asked_for_person")

        class Poll:
            n = 0

            async def directives(self, after, wait):
                self.n += 1
                if self.n > 1:
                    raise asyncio.CancelledError
                return {"directives": [{"seq": 1, "key": "queued"}], "mode": "waiting"}

        async def speak(t):
            said.append(t)
        pump = DirectivePump(Poll(), speak, lambda m: setattr(deps, "mode", m), backoff=0)
        with pytest.raises(asyncio.CancelledError):
            await pump.run()
        return said, deps
    said, deps = asyncio.run(go())
    assert said[0] == UNAVAILABLE and escalation_line("queued") in said and deps.mode == "waiting"


# ---------------------------------------------------------------- D: recall failing

class Mem:
    def __init__(self, exc=None, entries=None):
        self.exc, self.entries = exc, entries

    async def recall(self, q):
        if self.exc:
            raise self.exc
        return self.entries


def recall(memory):
    a = lost_card.LostCard.__new__(lost_card.LostCard)
    a._claim = None
    said = []
    ctx = SimpleNamespace(userdata=SimpleNamespace(memory=memory, call_id="c1", evidence=SimpleNamespace(tool=lambda *a: None)),
                          session=SimpleNamespace(say=said.append), with_filler=lambda *a, **k: contextlib.nullcontext())
    return asyncio.run(lost_card.LostCard.recall_memory._func(a, ctx, "last time")), said


def status_error(code, text=""):
    return httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://m/secret-host"),
                                 response=httpx.Response(code, text=text))


@pytest.mark.parametrize("exc", [httpx.ConnectError("secret-host:9"), httpx.ReadTimeout("secret-host"), status_error(500, "secret-trace"),
                                 status_error(403, "other"), ValueError("secret"), KeyError("entries")],
                         ids=["refused", "timeout", "500", "403-other", "garbage", "missing-key"])
def test_D_recall_failure_gives_the_model_one_plain_sentence_and_no_raw_error(exc):
    out, said = recall(Mem(exc))
    assert out == "Earlier calls are not available right now." and said == []


def test_D_an_unverified_403_is_the_refusal_with_the_keypad_hint():
    out, _ = recall(Mem(status_error(403, '{"detail":"caller not verified"}')))
    assert out.startswith("Refused: caller unverified") and "keypad" in out


@pytest.mark.parametrize("body", ["not json", "[1]", '{"nope": 1}', '{"entries": [{"kind": "summary"}]}', '{"entries": "oops"}'],
                         ids=["not-json", "list", "no-entries", "entry-missing-ts", "entries-string"])
def test_D_a_garbage_memory_answer_through_the_real_client_is_caught(body):
    mem = MemoryClient("c1", "t", agent="lost_card", base_url="http://m", transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body)))
    out, _ = recall(mem)
    assert out == "Earlier calls are not available right now."


# passes by accident: len(None) in the tool's log line raises, and the broad except answers "not available"
def test_D_a_null_entries_answer_is_not_reported_as_no_earlier_calls():
    mem = MemoryClient("c1", "t", agent="lost_card", base_url="http://m",
                       transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"entries": None})))
    out, _ = recall(mem)
    assert out == "Earlier calls are not available right now."


def test_D_front_door_has_no_recall_and_its_only_call_state_read_degrades_to_plain_text():
    assert not hasattr(front_door.FrontDoor, "recall_memory")
    a = front_door.FrontDoor.__new__(front_door.FrontDoor)
    deps = SimpleNamespace(client=Down())
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(front_door.FrontDoor, "session", property(lambda self: SimpleNamespace(userdata=deps)))
        out = asyncio.run(front_door.FrontDoor.check_verification._func(a))
    assert out == "Cannot check right now."

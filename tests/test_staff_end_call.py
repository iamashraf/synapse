"""A person on the call ends it from the desk (owner decision 2026-12-03): only the person holding the live call, one end
reason (staff_end) and one chain call.end row, the room goes with the call so the caller's page shows the end, and nothing
pending runs after. And: an assistant that died while a person had the call makes way for a new one at the hand-back."""
import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from livekit.agents import CloseReason
from session_harness import fake_job_ctx, run_shutdown, with_agent
from synapse.callstate.app import create_app
from synapse.callstate.store import END_REASONS, WORKER_END_REASONS
from synapse.workers import agent, lines
from synapse.workers.escalation_lines import ESCALATION, escalation_line
from test_callstate_staff_wiring import ORIGIN, Clock, H, peer_client
from test_reviews import STAFF, act, at_replace


class Rooms:
    def __init__(self):
        self.deleted = []

    def dispatch(self, agent_name, room, metadata):
        pass

    def delete_room(self, room):
        self.deleted.append(room)

    def remove_participant(self, room, identity):
        pass


@pytest.fixture
def cs(tmp_path, monkeypatch):
    from test_callstate_policy import make_chain
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    f.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.delenv("REVIEW_RULES_FILE", raising=False)
    rooms, chain = Rooms(), make_chain(tmp_path)
    app = create_app(dispatcher=rooms, audit_path=str(tmp_path / "audit.jsonl"), clock=Clock(), audit_chain=chain)
    return SimpleNamespace(app=app, c=TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), rooms=rooms, chain=chain,
                           audit=tmp_path / "audit.jsonl")


def con(app, user="agent-0001", role="agent"):
    c = peer_client(app, "console")
    c.headers.update({**H, "X-Staff-Id": user, "X-Staff-Role": role})
    return c


def accepted(cs, user="agent-0001", live=True):
    """A caller on the line and `user` holding the call from the desk (accepted; live once the room saw their audio)."""
    call = at_replace(cs.app, cs.c)
    cid = call["call_id"]
    eng = cs.app.state.escalation
    assert con(cs.app, user).put("/staff/presence", json={"state": "ready", "display_name": user.title()}).status_code == 200
    eng.trigger(cid, "lost_card", "caller_request", "asked_for_person")
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    assert con(cs.app, user).post(f"/staff/escalations/{eid}/accept").status_code == 200
    if live:
        eng.track_seen(cid)
    return call, eid


def end_call(cs, eid, user="agent-0001", role="agent"):
    return con(cs.app, user, role).post(f"/staff/escalations/{eid}/end_call")


def wait_deleted(rooms):
    for _ in range(100):  # finish deletes the room on a thread
        if rooms.deleted:
            break
        time.sleep(0.01)
    return rooms.deleted


def chain_ends(chain):
    rows = [json.loads(x) for f in sorted(chain.log_dir.glob("audit-*.jsonl")) for x in f.read_text().splitlines()]
    return [r for r in rows if r["kind"] == "system" and r["action"] == "call.end"]


def test_staff_end_is_one_reason_a_person_owns_and_the_worker_cannot_claim():
    from synapse.audit.reasons import registered
    assert END_REASONS["staff_end"] == "person" and registered("staff_end") and "staff_end" not in WORKER_END_REASONS


def test_the_person_holding_the_call_ends_it(cs):
    call, eid = accepted(cs)
    cid = call["call_id"]
    r = end_call(cs, eid)
    assert r.status_code == 200, r.text
    assert r.json() == {"eid": eid, "state": "ended"}
    got = cs.app.state.calls[cid]
    assert (got["state"], got["ended_reason"]) == ("ended", "staff_end")
    assert wait_deleted(cs.rooms) == [got["room"]]  # the caller's page sees the end and its rating form
    eng = cs.app.state.escalation
    assert eng.store.get(eid).state == "closed" and eng.store.presence("agent-0001").state == "wrap_up"  # the desk goes to wrap-up
    assert [r["reason"] for r in chain_ends(cs.chain)] == ["staff_end"]  # one signed row for the end
    rows = [json.loads(x) for x in cs.audit.read_text().splitlines()]
    row = [x for x in rows if x.get("action") == "staff.escalation_end_call"][-1]
    assert (row["outcome"], row["reason"], row["call_id"]) == ("ok", "staff ended call", cid)


def test_nothing_pending_runs_after_the_staff_end(cs):
    call, eid = accepted(cs)
    cs.app.state.calls[call["call_id"]]["pending"] = {"action": "order_card", "card": "card-1", "confirmed_at": None}
    assert end_call(cs, eid).status_code == 200
    assert cs.app.state.calls[call["call_id"]]["pending"] is None
    assert act(cs.c, call, "order_card").status_code == 403
    assert cs.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 0


def test_a_supervisor_who_took_the_call_over_can_end_it(cs):
    call = at_replace(cs.app, cs.c)
    sue = con(cs.app, "sup-0001", "supervisor")
    eid = sue.post(f"/staff/calls/{call['call_id']}/take_over", json={"display_name": "Sue", "team": "Cards"}).json()["eid"]
    cs.app.state.escalation.media_ok(call["call_id"])
    assert end_call(cs, eid, "sup-0001", "supervisor").status_code == 200
    assert cs.app.state.calls[call["call_id"]]["ended_reason"] == "staff_end"


def _refused(cs, r, eid, cid):
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict"), r.text
    assert cs.app.state.calls[cid]["state"] != "ended" and not cs.rooms.deleted
    assert cs.app.state.escalation.store.get(eid).state in ("connecting", "live")
    assert chain_ends(cs.chain) == []


@pytest.mark.parametrize("who, role", [("agent-0002", "agent"), ("sup-0001", "supervisor")])  # another agent; a supervisor who only watches
def test_only_the_person_holding_the_call_can_end_it(cs, who, role):
    call, eid = accepted(cs)
    _refused(cs, end_call(cs, eid, who, role), eid, call["call_id"])


def test_an_accepted_call_not_yet_live_cannot_be_ended(cs):
    call, eid = accepted(cs, live=False)
    _refused(cs, end_call(cs, eid), eid, call["call_id"])


@pytest.mark.parametrize("eid", ["0" * 12, "not-an-id"])
def test_an_unknown_or_malformed_escalation_is_refused(cs, eid):
    call, _ = accepted(cs)
    r = end_call(cs, eid)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")
    assert cs.app.state.calls[call["call_id"]]["state"] != "ended"


def test_a_handed_back_call_cannot_be_ended_from_the_desk(cs):
    call, eid = accepted(cs)
    assert con(cs.app).post(f"/staff/escalations/{eid}/hand_back").status_code == 200
    r = end_call(cs, eid)
    assert (r.status_code, r.json()["error"]["code"]) == (409, "conflict")
    assert cs.app.state.calls[call["call_id"]]["state"] != "ended"


def test_a_call_the_caller_already_ended_keeps_its_reason(cs):
    call, eid = accepted(cs)
    cid = call["call_id"]
    assert cs.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    r = end_call(cs, eid)
    assert r.status_code == 409 and cs.app.state.calls[cid]["ended_reason"] == "hangup"


@pytest.mark.parametrize("headers", [{}, {"X-Staff-Token": "wrong" * 8, "X-Staff-Id": "agent-0001"}])
def test_without_the_staff_token_nothing_ends(cs, headers):
    call, eid = accepted(cs)
    c = peer_client(cs.app, "console")
    assert c.post(f"/staff/escalations/{eid}/end_call", headers=headers).status_code == 403
    assert cs.app.state.calls[call["call_id"]]["state"] != "ended"


def test_only_the_console_identity_reaches_the_route(cs):
    call, eid = accepted(cs)
    c = peer_client(cs.app, "agent")
    c.headers.update({**H, "X-Staff-Id": "agent-0001"})
    assert c.post(f"/staff/escalations/{eid}/end_call").status_code == 403
    assert cs.app.state.calls[call["call_id"]]["state"] != "ended"


# --- the assistant died while a person had the call: at the hand-back a new one comes, the call goes on

def _lost(monkeypatch, *, then):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **with_agent(monkeypatch))
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.pump.on_mode("passive")  # a person has the call
        ctx.session.handlers["close"](SimpleNamespace(reason=CloseReason.ERROR))  # the library gave up on a failing service
        await asyncio.sleep(0.01)
        ctx.lost_before = ctx.shutdown_reason
        then(deps)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    return ctx


def test_an_assistant_lost_while_a_person_has_the_call_makes_way_at_the_hand_back(monkeypatch):
    ctx = _lost(monkeypatch, then=lambda deps: deps.pump.on_mode("active"))
    assert ctx.lost_before is None  # the person kept the call
    # the job leaves the room without ending the call: no closed report, no room delete. The watcher sees no agent and
    # redispatches a resuming one (no new-call greeting), as for a lost worker
    assert ctx.shutdown_reason == "assistant lost" and "closed" not in ctx.events and "room deleted" not in ctx.events


def test_an_assistant_lost_while_a_person_has_the_call_stays_while_they_have_it(monkeypatch):
    ctx = _lost(monkeypatch, then=lambda deps: deps.pump.on_mode("passive"))
    assert ctx.shutdown_reason is None  # the job stays in the room: it still relays the person's audio events


# --- the library closed the session on a failing service: a person is reached first (owner rule: errors go to a person)

QUEUED = {"eid": "e1", "mode": "waiting", "directives": []}
NOBODY = {"eid": "e1", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]}


def _error_close(monkeypatch, answer, *, then=lambda deps: None, escalate_with=None, **kw):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, **{**with_agent(monkeypatch), **kw})
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])
    asked = []

    async def escalate(trigger, reason, attachment=None):
        asked.append((trigger, reason))
        return answer.pop(0) if isinstance(answer, list) else answer  # a list: one answer per escalation, in order

    async def settle():
        for _ in range(20):
            await asyncio.sleep(0)

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        ctx.client.escalate = escalate_with or escalate
        ctx.session.handlers["close"](SimpleNamespace(reason=CloseReason.ERROR))  # speech failed for good: no fault line said
        await settle()
        ctx.after_close = ctx.shutdown_reason
        then(deps)
        await settle()
        await run_shutdown(ctx)
    asyncio.run(go())
    return ctx, asked


def test_an_error_close_queues_a_person_and_the_job_stays_while_they_come(monkeypatch):
    ctx, asked = _error_close(monkeypatch, QUEUED)
    assert asked == [("ai_flag", "cannot_help")] and ctx.after_close is None  # in the room: the watcher sends nobody, ends nothing


def test_after_an_error_close_the_person_s_hand_back_makes_way_for_a_new_assistant(monkeypatch):
    def took_then_handed_back(deps):
        deps.pump.on_mode("passive")
        deps.pump.on_mode("active")
    ctx, _ = _error_close(monkeypatch, QUEUED, then=took_then_handed_back)
    assert ctx.after_close is None and ctx.shutdown_reason == "assistant lost" and "closed" not in ctx.events


def test_after_an_error_close_with_nobody_able_to_come_the_job_makes_way(monkeypatch):
    ctx, asked = _error_close(monkeypatch, NOBODY)  # a new assistant may come; if none can, the watcher's existing end applies
    assert asked == [("ai_flag", "cannot_help")] and ctx.shutdown_reason == "assistant lost"


def test_a_chat_whose_session_failed_goes_to_a_person_again_at_the_hand_back(monkeypatch):
    # a chat is never redispatched (no caller in the room for the watcher), so leaving would leave nobody serving it
    def took_then_handed_back(deps):
        deps.pump.on_mode("passive")
        deps.pump.on_mode("active")
    ctx, asked = _error_close(monkeypatch, QUEUED, then=took_then_handed_back,
                              metadata={"call_id": "c1", "worker_token": "t", "channel": "chat"})
    assert asked == [("ai_flag", "cannot_help")] * 2 and ctx.after_close is None and ctx.shutdown_reason is None


# --- a chat whose session failed and that no person can take: nobody joins a chat's room, so the watcher never sends a new
# assistant. Leaving would strand the caller until the idle reap: they get the honest line and the call ends (no_colleague)

CHAT = {"call_id": "c1", "worker_token": "t", "channel": "chat"}


def _ended_honestly(ctx, line):
    assert ctx.lines[-1] == ("agent", line, "chat")  # the chat page shows it: the session that would say it is closed
    assert ctx.closed_reason == "no_colleague"


def _agent_lines(ctx):
    return [text for who, text, _ in ctx.lines if who == "agent"]


def test_a_chat_whose_session_failed_sees_it_is_being_passed_to_a_person(monkeypatch):
    ctx, asked = _error_close(monkeypatch, QUEUED, metadata=CHAT)
    assert asked == [("ai_flag", "cannot_help")] and ctx.after_close is None
    assert _agent_lines(ctx) == [lines.CHAT.FAULT_HANDOFF]  # posted: the closed session cannot say it


def test_a_lost_chat_reads_the_escalation_s_lines_and_the_pump_s(monkeypatch):
    queued = {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}

    def directive(deps):  # a later directive the pump speaks (a colleague accepted)
        asyncio.get_running_loop().create_task(deps.pump.say(escalation_line("accepted", "Ann")))
    ctx, _ = _error_close(monkeypatch, queued, then=directive, metadata=CHAT)
    assert _agent_lines(ctx) == [lines.CHAT.FAULT_HANDOFF, ESCALATION["queued"], escalation_line("accepted", "Ann")]


def test_a_lost_chat_whose_escalation_failed_reads_the_retry_line(monkeypatch):
    import httpx

    async def down(*a, **kw):
        raise httpx.HTTPStatusError("x", request=httpx.Request("POST", "http://x"), response=httpx.Response(503))
    ctx, _ = _error_close(monkeypatch, None, metadata=CHAT, escalate_with=down)
    assert _agent_lines(ctx) == [lines.CHAT.FAULT_HANDOFF, lines.CHAT.FAULT_RETRY]


def test_a_voice_call_whose_session_failed_posts_no_line(monkeypatch):
    queued = {"eid": "e1", "mode": "waiting", "directives": [{"seq": 1, "key": "queued"}]}
    ctx, _ = _error_close(monkeypatch, queued)
    assert _agent_lines(ctx) == []


def test_a_chat_whose_session_failed_with_nobody_able_to_come_is_told_and_ended(monkeypatch):
    ctx, asked = _error_close(monkeypatch, NOBODY, metadata=CHAT)
    assert asked == [("ai_flag", "cannot_help")]
    assert _agent_lines(ctx) == [lines.CHAT.FAULT_HANDOFF, lines.CHAT.FAULT_GAVE_UP]
    _ended_honestly(ctx, lines.CHAT.FAULT_GAVE_UP)


def test_a_chat_whose_session_failed_is_told_and_ended_when_nobody_can_come_after_the_hand_back(monkeypatch):
    def took_then_handed_back(deps):
        deps.pump.on_mode("passive")
        deps.pump.on_mode("active")  # a person again (QUEUED was the first answer); this time nobody can come
    ctx, asked = _error_close(monkeypatch, [QUEUED, NOBODY], then=took_then_handed_back, metadata=CHAT)
    assert asked == [("ai_flag", "cannot_help")] * 2 and ctx.after_close is None
    assert _agent_lines(ctx) == [lines.CHAT.FAULT_HANDOFF] * 2 + [lines.CHAT.FAULT_GAVE_UP]
    _ended_honestly(ctx, lines.CHAT.FAULT_GAVE_UP)


def test_a_chat_the_assistant_ended_while_a_person_had_it_ends_with_its_reason_at_the_hand_back(monkeypatch):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    ctx = fake_job_ctx(monkeypatch, metadata=CHAT, **with_agent(monkeypatch))
    box, built = [], agent.build_session
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: (box.append(deps), built(vad, deps))[1])

    async def go():
        await agent.entrypoint(ctx)
        deps = box[0]
        deps.pump.on_mode("passive")  # a person has the chat
        deps.end_reason = "lapse"
        ctx.session.handlers["close"](SimpleNamespace(reason=CloseReason.ERROR))
        await asyncio.sleep(0.01)
        ctx.lost_before = ctx.shutdown_reason
        deps.pump.on_mode("active")  # the hand-back: no fault, so no fault line
        for _ in range(20):
            await asyncio.sleep(0)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.lost_before is None and ctx.closed_reason == "lapse"
    assert not any(text in (lines.CHAT.FAULT_GAVE_UP, lines.CHAT.FAULT_NO_TEAM) for _, text, _ in ctx.lines)


def test_a_chat_whose_session_failed_without_humans_is_told_and_ended(monkeypatch):
    monkeypatch.delenv("ESCALATION_HUMANS", raising=False)
    ctx = fake_job_ctx(monkeypatch, metadata=CHAT, **with_agent(monkeypatch))

    async def go():
        await agent.entrypoint(ctx)
        ctx.session.handlers["close"](SimpleNamespace(reason=CloseReason.ERROR))
        for _ in range(20):
            await asyncio.sleep(0)
        await run_shutdown(ctx)
    asyncio.run(go())
    _ended_honestly(ctx, lines.CHAT.FAULT_NO_TEAM)


def test_the_end_row_reaches_explain_naming_the_person(cs):
    from synapse.callstate.explain import read_call_explain
    call, eid = accepted(cs)
    assert end_call(cs, eid).status_code == 200
    items = read_call_explain(cs.audit, call["call_id"])["items"]
    assert [i["by"] for i in items if i["action"] == "staff.escalation_end_call"] == ["agent-0001"]


# ---- a supervisor ends a stale or stuck call (staff_end) -------------------------------------------------
def sup_end(cs, cid, user="sup-0001", role="supervisor"):
    return con(cs.app, user, role).post(f"/staff/calls/{cid}/end")


def test_staff_end_is_a_person_reason_the_worker_cannot_claim():
    from synapse.audit.reasons import registered
    assert END_REASONS["staff_end"] == "person" and registered("staff_end") and "staff_end" not in WORKER_END_REASONS


def test_a_supervisor_ends_a_call_nobody_holds_one_chain_row_names_them(cs):
    call = at_replace(cs.app, cs.c)
    cid = call["call_id"]
    r = sup_end(cs, cid)
    assert r.status_code == 200 and r.json() == {"call_id": cid, "state": "ended"}
    got = cs.app.state.calls[cid]
    assert (got["state"], got["ended_reason"]) == ("ended", "staff_end")
    assert wait_deleted(cs.rooms) == [got["room"]]
    ends = chain_ends(cs.chain)
    assert [x["reason"] for x in ends] == ["staff_end"]
    rows = [json.loads(x) for x in cs.audit.read_text().splitlines()]
    row = [x for x in rows if x.get("action") == "staff.call_end"][-1]  # the row Explain reads: a person, named by the vouched staff id
    assert (row["outcome"], row["reason"], row["call_id"]) == ("ok", "staff ended call", cid)
    from synapse.callstate.explain import actor_of
    assert actor_of({**row, "staff_id": "sup-0001"}) == ("sup-0001", "person")
    crows = [json.loads(x) for f in sorted(cs.chain.log_dir.glob("audit-*.jsonl")) for x in f.read_text().splitlines()]
    named = [x for x in crows if x["action"] == "staff.call_end" and x["kind"] == "outcome"]
    assert [(x["reason"], x["subject"]["user"], x["subject"]["role"]) for x in named] == [("staff ended call", "sup-0001", "supervisor")]  # the chain names them


def test_a_supervisor_ends_a_call_held_by_a_person_and_the_desk_goes_to_wrap_up(cs):
    call, eid = accepted(cs)
    assert sup_end(cs, call["call_id"]).status_code == 200
    eng = cs.app.state.escalation
    assert eng.store.get(eid).state == "closed" and eng.store.presence("agent-0001").state == "wrap_up"
    assert cs.app.state.calls[call["call_id"]]["ended_reason"] == "staff_end"


@pytest.mark.parametrize("role", ["agent", "", "admin"])
def test_only_a_supervisor_role_may_end_a_call_this_way(cs, role):
    call = at_replace(cs.app, cs.c)
    r = sup_end(cs, call["call_id"], "agent-0002", role)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "end_forbidden")
    assert cs.app.state.calls[call["call_id"]]["state"] != "ended" and chain_ends(cs.chain) == []


def test_a_call_that_has_ended_or_is_unknown_is_refused_and_keeps_its_reason(cs):
    call = at_replace(cs.app, cs.c)
    cid = call["call_id"]
    assert cs.c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    for target in (cid, "f" * 32, "not-an-id"):
        r = sup_end(cs, target)
        assert (r.status_code, r.json()["error"]["code"]) == (409, "end_refused")
    assert cs.app.state.calls[cid]["ended_reason"] == "hangup" and [x["reason"] for x in chain_ends(cs.chain)] == ["hangup"]


def test_the_end_runs_under_the_engine_lock_so_a_hand_back_cannot_land_between(cs):
    call, eid = accepted(cs)
    eng, calls, cid = cs.app.state.escalation, cs.app.state.calls, call["call_id"]
    orig, at_release = eng.lock, []

    class Probe:
        def __enter__(self):
            return orig.__enter__()

        def __exit__(self, *a):
            at_release.append(calls[cid]["state"])
            return orig.__exit__(*a)

    eng.lock = Probe()
    try:
        assert end_call(cs, eid).status_code == 200
    finally:
        eng.lock = orig
    assert at_release[0] == "ended"  # the call was ended before the lock was released

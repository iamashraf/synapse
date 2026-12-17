import asyncio
import json
from dataclasses import replace

import pytest
from fastapi import HTTPException

from synapse.callstate import chat_routes
from test_callstate_store import client, make_app
from test_staff_escalation import World
from synapse.callstate.app import new_events
from synapse.callstate.transcript import view
from synapse.console.calls_api import TranscriptEvent, TranscriptItem
from synapse.workers.escalation_lines import ESCALATION


def new_call(app, channel="chat"):
    call = client(app).post("/calls", json={"channel": channel}).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    return call


def say(app, call, seq, who, text, final=True, person=None):
    r = client(app).post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": seq, "final": final, "person": person},
                         headers={"Authorization": f"Bearer {call['worker_token']}"})
    assert r.status_code == 204, r.text


def stream(app, call, after=None, token=None):
    h = {"X-Keypad-Token": call["keypad_token"] if token is None else token}
    if after is not None:
        h["Last-Event-ID"] = after if isinstance(after, bytes) else str(after)
    return client(app).get(f"/calls/{call['call_id']}/chat/stream", headers=h)


def frames(text):
    out = []
    for block in text.split("\n\n"):
        f = {}
        for line in block.splitlines():
            k, _, v = line.partition(": ")
            f[k or "comment"] = v
        if f:
            out.append(f)
    return out


def end(app, call):
    client(app).post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})


def messages(text):
    return [(f["id"], json.loads(f["data"])) for f in frames(text) if f.get("event") == "message"]


def states(text):
    return [json.loads(f["data"]) for f in frames(text) if f.get("event") == "state"]


def run(coro):
    return asyncio.run(coro)


async def next_frame(gen, timeout=5):
    return frames(await asyncio.wait_for(gen.__anext__(), timeout))[0]


def test_replay_all_roles_ts_and_close_after_ended_state(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.ready("agent-0001")
    app = w.app
    call = new_call(app)
    say(app, call, 1, "caller", "hello")
    say(app, call, 2, "agent", "hi there")
    eng = app.state.escalation
    eng.trigger(call["call_id"], "front_door", "caller_request", "asked_for_person", kind="chat")
    eng.tick()
    assert w.c.post(f"/staff/escalations/{eng.store.open_escalation_of(call['call_id']).eid}/accept", headers=w.h()).status_code == 200
    say(app, call, 3, "person", "a human here", person="agent-0001")  # a person line needs a person who holds the call
    end(app, call)
    r = stream(app, call)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    m = messages(r.text)
    assert [(i, d["seq"], d["role"], d["text"]) for i, d in m] == [("1", 1, "caller", "hello"), ("2", 2, "assistant", "hi there"), ("3", 3, "person", "a human here")]
    assert all(set(d) == {"seq", "role", "text", "ts"} and d["ts"].endswith("Z") for _, d in m)
    assert states(r.text) == [{"state": "ended", "channel": "chat", "verification": "unverified", "reason": "hangup"}]  # reason: hangup|closed|expired
    assert "id" not in [f for f in frames(r.text) if f.get("event") == "state"][0]


def test_replay_after_last_event_id_and_non_final_lines_not_sent(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 1, "caller", "one")
    say(app, call, 2, "agent", "two")
    say(app, call, 3, "agent", "three", final=False)
    end(app, call)
    assert [d["seq"] for _, d in messages(stream(app, call, after=1).text)] == [2]
    assert [d["seq"] for _, d in messages(stream(app, call).text)] == [1, 2]


def test_auth_wrong_cross_call_unknown_and_voice(tmp_path):
    app = make_app(tmp_path)
    a, b, v = new_call(app), new_call(app), new_call(app, "voice")
    assert stream(app, a, token="nope").status_code == 403
    assert stream(app, a, token=b["keypad_token"]).status_code == 403
    assert stream(app, a, token="").status_code == 403
    assert client(app).get("/calls/nope/chat/stream", headers={"X-Keypad-Token": "x"}).status_code == 404
    end(app, v)
    assert stream(app, v).status_code == 200  # a voice call streams its own transcript too


def test_masking_card_number_never_leaves(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 1, "caller", f"my card is 4111 1111 1111 1111 and token {call['keypad_token']}")
    app.state.calls[call["call_id"]]["transcript"][0]["text"] = f"4111111111111111 {call['keypad_token']}"  # a row stored unmasked
    end(app, call)
    text = stream(app, call).text
    assert "4111" not in text and call["keypad_token"] not in text


def test_live_push_state_changes_voice_leg_person_state_and_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    monkeypatch.setattr(chat_routes, "JOIN_HOLD_S", 0.0)  # no worker here says the accepted line
    app = make_app(tmp_path)
    call = new_call(app)
    cid = call["call_id"]
    ctx = replace(app.state.ctx, person_state=lambda c: app.state.calls[c].get("fake_person"))

    async def body():
        gen = chat_routes.stream(ctx, cid, 0)
        assert json.loads((await next_frame(gen))["data"]) == {"state": "ai", "channel": "chat", "verification": "unverified"}  # replay empty, then the state once
        say(app, call, 1, "caller", "hi")
        f = await next_frame(gen)
        assert (f["event"], f["id"], json.loads(f["data"])["role"]) == ("message", "1", "caller")
        say(app, call, 2, "agent", "partial", final=False)
        with ctx.mutate(cid) as c:
            c["fake_person"] = "person_joined"
        assert json.loads((await next_frame(gen))["data"])["state"] == "person_joined"  # the non-final line was skipped
        with ctx.mutate(cid) as c:
            c["fake_person"] = "person_left"
        assert json.loads((await next_frame(gen))["data"])["state"] == "person_left"
        with ctx.mutate(cid) as c:
            c["fake_person"] = None
            c["channel"] = "chat+voice"
        assert json.loads((await next_frame(gen))["data"]) == {"state": "voice_leg", "channel": "chat+voice", "verification": "unverified"}
        end(app, call)
        assert json.loads((await next_frame(gen))["data"]) == {"state": "ended", "channel": "chat+voice", "verification": "unverified", "reason": "hangup"}
        with pytest.raises(StopAsyncIteration):
            await gen.__anext__()

    run(body())


def test_ping_comment_while_idle(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    monkeypatch.setattr(chat_routes, "PING_S", 0.05)
    app = make_app(tmp_path)
    call = new_call(app)

    async def body():
        gen = chat_routes.stream(app.state.ctx, call["call_id"], 0)
        await next_frame(gen)  # state ai
        assert (await asyncio.wait_for(gen.__anext__(), 5)) == ": ping\n\n"

    run(body())


@pytest.mark.parametrize("v", ["9" * 5000, "9" * 20, str(2**62 + 5)])
def test_huge_last_event_id_clamps_and_never_500s(tmp_path, v):
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 1, "caller", "one")
    end(app, call)
    r = stream(app, call, after=v)
    assert r.status_code == 200 and messages(r.text) == []


@pytest.mark.parametrize("v", ["-1", "1.5", "0x1", "\u0661".encode(), "abc", " "])
def test_invalid_last_event_id_replays_from_zero(tmp_path, v):
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 1, "caller", "one")
    end(app, call)
    assert [d["seq"] for _, d in messages(stream(app, call, after=v).text)] == [1]


@pytest.mark.parametrize("reason", ["hangup", "closed", "expired"])
def test_each_end_reason_is_emitted(tmp_path, reason):
    app = make_app(tmp_path)
    call = new_call(app)
    end(app, call)
    with app.state.ctx.mutate(call["call_id"]) as c:
        c["ended_reason"] = reason
    assert states(stream(app, call).text)[-1]["reason"] == reason


def test_a_null_or_unknown_stored_reason_reads_as_hangup(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    end(app, call)
    for bad in (None, "bogus"):
        app.state.calls[call["call_id"]]["ended_reason"] = bad
        assert states(stream(app, call).text)[-1]["reason"] == "hangup"


def test_a_row_with_an_unknown_who_is_skipped_not_fatal(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 1, "caller", "one")
    say(app, call, 2, "caller", "two")
    app.state.calls[call["call_id"]]["transcript"][0]["who"] = "system"
    end(app, call)
    assert [d["seq"] for _, d in messages(stream(app, call).text)] == [2]


def endpoint(app):
    """The stream route's own handler (its gate is the dependency default, not run), with a private open-stream count."""
    return next(r.endpoint for r in chat_routes.router(app.state.ctx).routes if r.path.endswith("/chat/stream"))


def test_per_call_stream_cap_429_a_closed_stream_frees_a_slot_and_other_calls_are_unaffected(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    app = make_app(tmp_path)
    call, other = new_call(app), new_call(app)
    open_ = endpoint(app)

    async def body():
        rs = [await open_(call["call_id"], "") for _ in range(chat_routes.MAX_STREAMS)]
        for r in rs:
            await r.body_iterator.__anext__()  # started: the first frame
        with pytest.raises(HTTPException) as e:
            await open_(call["call_id"], "")
        assert (e.value.status_code, e.value.detail) == (429, "too many open streams")
        await open_(other["call_id"], "")  # another call has its own count
        await rs[0].body_iterator.aclose()  # a disconnect closes the generator: the slot is freed
        r5 = await open_(call["call_id"], "")
        await r5.body_iterator.__anext__()
        with pytest.raises(HTTPException):
            await open_(call["call_id"], "")
        end(app, call)  # ending the call ends every stream, which frees all slots
        for r in [r5, *rs[1:]]:
            async for _ in r.body_iterator:
                pass
        for _ in range(chat_routes.MAX_STREAMS):
            await open_(call["call_id"], "")

    run(body())


def test_the_customer_stream_carries_no_citation_and_the_staff_transcript_does(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    g = {"status": "answered", "gate_score": 0.83, "sources": [{"passage_id": "kb-17#3", "document": "Fees", "heading_path": "Fees > SWIFT", "effective_date": "2026-01-01"}]}
    r = client(app).post(f"/calls/{call['call_id']}/transcript", json={"who": "agent", "text": "15 pounds", "seq": 1, "final": True, "grounding": g},
                         headers={"Authorization": f"Bearer {call['worker_token']}"})
    assert r.status_code == 204
    stored = app.state.ctx.fresh(call["call_id"])["transcript"]
    assert view(stored)[-1]["sources"] == [{"document": "Fees", "heading_path": "Fees > SWIFT", "effective_date": "2026-01-01"}]  # staff
    live = dict(new_events({"transcript": [], "state": "live"}, {"transcript": stored, "state": "live"}))["call.transcript"]  # staff feed
    assert [s["document"] for s in live["sources"]] == ["Fees"]
    for model in (TranscriptItem, TranscriptEvent):  # the console passes them to the browser, it does not drop them
        row = model.model_validate({"id": call["call_id"], "who": "agent", "text": "x", "sources": live["sources"]}, context={"call_id": call["call_id"]})
        assert [s.document for s in row.sources] == ["Fees"]
    end(app, call)
    text = stream(app, call).text
    (_, d), = messages(text)
    assert "grounding" not in d and "sources" not in d and "Fees" not in text and "kb-17" not in text


def test_the_state_frame_names_the_secret_the_worker_asked_for_and_clears_it(tmp_path, monkeypatch):
    """The page shows its secret form from `expect`; without it the form never opens on a chat call."""
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    app = make_app(tmp_path)
    call = new_call(app)
    h = {"Authorization": f"Bearer {call['worker_token']}"}
    client(app).post(f"/calls/{call['call_id']}/chat/expect", json={"kind": "id"}, headers=h)

    async def go():
        gen = chat_routes.stream(app.state.ctx, call["call_id"], 0)
        first = json.loads(frames(await asyncio.wait_for(gen.__anext__(), 5))[0]["data"])
        client(app).post(f"/calls/{call['call_id']}/chat/expect", json={"kind": "none"}, headers=h)
        second = json.loads(frames(await asyncio.wait_for(gen.__anext__(), 5))[0]["data"])
        await gen.aclose()
        return first, second
    first, second = run(go())
    assert first["expect"] == "id" and second["expect"] is None


def test_the_first_line_of_a_fresh_call_has_seq_zero_and_is_streamed(tmp_path):
    """The worker numbers lines from 0: no Last-Event-ID replays everything, and an id of 0 resumes after seq 0."""
    app = make_app(tmp_path)
    call = new_call(app)
    say(app, call, 0, "caller", "first typed line")
    say(app, call, 1, "agent", "reply")
    end(app, call)
    assert [d["seq"] for _, d in messages(stream(app, call).text)] == [0, 1]
    assert [d["seq"] for _, d in messages(stream(app, call, after=0).text)] == [1]


def _chat_escalation(w):
    cid = w.c.post("/calls", json={"channel": "chat"}).json()["call_id"]
    eng = w.app.state.escalation
    eng.trigger(cid, "front_door", "caller_request", "asked_for_person", kind="chat")
    return cid, eng


def test_a_real_escalation_streams_queued_then_person_joined_then_person_left(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    w = World(tmp_path, monkeypatch)
    w.ready("agent-0001")
    cid, eng = _chat_escalation(w)
    seen = []

    async def body():
        gen = chat_routes.stream(w.app.state.ctx, cid, 0)
        async def state():
            f = await next_frame(gen)
            seen.append(f["data"])
            return json.loads(f["data"])
        assert await state() == {"state": "queued", "channel": "chat", "verification": "unverified"}
        eng.tick()  # offered to ann: still queued for the customer, so no frame
        eid = eng.store.open_escalation_of(cid).eid
        assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
        say(w.app, {"call_id": cid, "worker_token": w.app.state.calls[cid]["worker_token"]}, 1, "agent", ESCALATION["accepted"])
        assert json.loads((await next_frame(gen))["data"])["text"] == ESCALATION["accepted"]
        assert await state() == {"state": "person_joined", "channel": "chat", "verification": "unverified"}  # no name: never the staff user
        assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
        assert await state() == {"state": "person_left", "channel": "chat", "verification": "unverified"}
        client(w.app).post(f"/calls/{cid}/end", headers={"X-Keypad-Token": w.app.state.calls[cid]["keypad_token"]})
        assert (await state())["state"] == "ended"

    run(body())
    assert not any(n in d for d in seen for n in ('"agent-0001"', '"Ann"'))  # neither the user id nor the display name


def test_a_person_joins_the_chat_only_after_the_accepted_line_and_never_waits_past_the_hold(tmp_path, monkeypatch):
    """Chat ca9a07fb: the person is live at accept, before the worker posts its accepted line, so the page said
    'A colleague has joined' before 'I'm putting you through to a colleague now'. The join now follows the line."""
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    monkeypatch.setattr(chat_routes, "JOIN_HOLD_S", 0.3)
    w = World(tmp_path, monkeypatch)
    w.ready("agent-0001")
    cid, eng = _chat_escalation(w)
    worker = {"call_id": cid, "worker_token": w.app.state.calls[cid]["worker_token"]}
    say(w.app, worker, 1, "agent", ESCALATION["accepted"])  # an earlier escalation's line does not release this join

    async def body():
        gen = chat_routes.stream(w.app.state.ctx, cid, 0)
        assert (await next_frame(gen))["event"] == "message"
        assert json.loads((await next_frame(gen))["data"])["state"] == "queued"
        eng.tick()
        eid = eng.store.open_escalation_of(cid).eid
        assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h()).status_code == 200
        assert eng.person_state(cid) == "person_joined"
        first = asyncio.create_task(next_frame(gen))
        await asyncio.sleep(0.15)
        assert not first.done()  # live, but its line is not in the transcript yet: no join frame
        say(w.app, worker, 2, "agent", ESCALATION["accepted"])
        got = [await first, await next_frame(gen)]
        assert [(f["event"], json.loads(f["data"]).get("text") or json.loads(f["data"]).get("state")) for f in got] == [
            ("message", ESCALATION["accepted"]), ("state", "person_joined")]
        assert w.c.post(f"/staff/escalations/{eid}/hand_back", headers=w.h()).status_code == 200
        assert json.loads((await next_frame(gen))["data"])["state"] == "person_left"
        w.ready("agent-0002")  # the first person is in wrap-up
        eng.trigger(cid, "front_door", "caller_request", "asked_for_person", kind="chat")
        assert json.loads((await next_frame(gen))["data"])["state"] == "queued"
        eng.tick()
        eid = eng.store.open_escalation_of(cid).eid
        assert w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h("agent-0002")).status_code == 200
        t = asyncio.get_running_loop().time()  # the worker never says the line: the join still shows, after the hold
        assert json.loads((await next_frame(gen))["data"])["state"] == "person_joined"
        assert asyncio.get_running_loop().time() - t >= 0.25

    run(body())


def test_a_queue_that_times_out_without_a_person_goes_back_to_ai_not_person_left(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.ready("agent-0001")
    w.c.put("/staff/presence", json={"state": "not_ready", "reason": "break"}, headers=w.h())  # signed in, so the call queues; never offered
    cid, eng = _chat_escalation(w)
    assert eng.person_state(cid) == "queued"
    w.t += 10_000
    eng.tick()  # max wait: returned, nobody was live
    assert eng.store.open_escalation_of(cid) is None and eng.person_state(cid) is None


def test_a_transfer_shows_queued_again_and_an_unknown_call_has_no_person_state(tmp_path, monkeypatch):
    from synapse.escalation.model import Queue
    w = World(tmp_path, monkeypatch)
    w.ready("agent-0001")
    cid, eng = _chat_escalation(w)
    eng.tick()
    eid = eng.store.open_escalation_of(cid).eid
    w.c.post(f"/staff/escalations/{eid}/accept", headers=w.h())
    assert eng.person_state(cid) == "person_joined"
    with eng.store.tx():
        eng.store.put_queues([*eng.store.queues(), Queue("spec", "Specialists", (), 0, 20, 180, 30, 120, "always", "UTC", "", 0.0)],
                             eng.store.queue_map())
    w.ready("agent-0002")
    w.t += 1
    eng.transfer("agent-0001", eid, "spec")
    assert eng.person_state(cid) == "queued"
    assert eng.person_state("f" * 32) is None


def test_a_chat_whose_caller_stream_stays_gone_ends_as_caller_left(tmp_path, monkeypatch):
    """D1: a browser closed without End chat kept its chat, and the agent job holding about 300 MB, live for CHAT_IDLE.
    A reconnect inside the grace keeps the chat; a chat that never opened a stream (an API client) is left to CHAT_IDLE."""
    from test_callstate_messages import Clock
    from synapse.callstate import app as cs_app
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    clk = Clock()
    app = make_app(tmp_path, clock=clk)
    gone, back, never = (new_call(app)["call_id"] for _ in range(3))
    open_ = endpoint(app)

    async def opened(cid):
        r = await open_(cid, "")
        await r.body_iterator.__anext__()
        return r

    async def body():
        g, b = [await opened(c) for c in (gone, back)]
        await g.body_iterator.aclose()  # the tab closed
        await b.body_iterator.aclose()  # a reload: back inside the grace
        clk.t += cs_app.CHAT_GONE - 1
        b = await opened(back)
        clk.t += 2
        app.state.ctx.fresh_all()  # the staff list reaps, as a new call does
        await b.body_iterator.aclose()

    run(body())
    calls = app.state.calls
    assert (calls[gone]["state"], calls[gone]["ended_reason"]) == ("ended", "caller_left")
    assert all(calls[c]["state"] != "ended" for c in (back, never))


def test_a_voice_call_continued_in_chat_outlives_the_caller_leaving_the_room_until_its_chat_page_is_gone(tmp_path, monkeypatch):
    """Continue in chat: the caller adds the chat leg and leaves the room for the chat page. The watcher keeps the call while
    the page's stream is open or closed less than CHAT_GONE ago, then ends it as caller_left. A voice-only call still ends
    once its caller left the room."""
    from test_callstate_messages import Clock
    from test_watcher import FakeLister
    from synapse.callstate import app as cs_app

    class Dispatcher:
        def dispatch(self, agent_name, room, metadata):
            pass

        def set_room_metadata(self, room, metadata):
            pass
    monkeypatch.setattr(chat_routes, "POLL_S", 0.01)
    clk, lister = Clock(), FakeLister()
    app = make_app(tmp_path, clock=clk, lister=lister, watch=False, dispatcher=Dispatcher())
    chat, plain = new_call(app, "voice"), new_call(app, "voice")
    cid, pid = chat["call_id"], plain["call_id"]
    open_ = endpoint(app)
    calls = app.state.calls

    async def tick(dt):
        clk.t += dt
        await app.state.watcher.tick()

    async def body():
        for c in (cid, pid):
            lister.set(c)  # caller and agent in the room
            app.state.limiter.mark_joined(c)  # a joined call is never lapsed by time: the watcher's sweep would end an unjoined one
        await tick(0)
        r = await open_(cid, "")  # the page follows the call's transcript
        await r.body_iterator.__anext__()
        h = {"X-Keypad-Token": chat["keypad_token"]}
        assert client(app).post(f"/calls/{cid}/chat-leg", headers=h).json() == {"channel": "chat+voice"}
        for c in (cid, pid):
            lister.set(c, caller=False)  # both callers left the room; one of them for the chat page
        await tick(1)
        await tick(20)
        assert calls[pid]["state"] == "ended" and calls[cid]["state"] != "ended"
        await tick(600)  # a chat stays as long as its page is open
        assert calls[cid]["state"] != "ended"
        await r.body_iterator.aclose()  # the tab closed
        await tick(cs_app.CHAT_GONE - 1)
        assert calls[cid]["state"] != "ended"
        await tick(2)
        await tick(20)

    run(body())
    assert (calls[cid]["state"], calls[cid]["ended_reason"]) == ("ended", "caller_left")

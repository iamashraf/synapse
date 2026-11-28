"""Chat worker against the real call-state chat routes (ASGI, in process): a chat call, inbound messages stored by
store.add_inbound_chat, the real ChatReader and CallStateClient, a text-mode session on a fake model. No fake route."""
import asyncio
import json
import logging
import re

import httpx
import pytest

from fake_llm import say
from session_harness import BASE, lost_card_harness
from synapse.workers.chat_inbound import ChatReader
from synapse.workers.common import CallStateClient

PLANTED = ["4821", "4539 1488 0343 6467", "sk_live_Zx81QpLm20Rt"]
SECRET_MSG = "my pin is 4821, card 4539 1488 0343 6467, token sk_live_Zx81QpLm20Rt"


class Chat:
    """What agent.entrypoint builds for a chat call: the call, the worker's client, the transcript queue and its poster,
    and the reader. start() can be called again for a restart (a new reader and client, the same call)."""

    def __init__(self, tmp_path, responses=(), bind_sid=True):
        self.bind_sid = bind_sid
        self.h = lost_card_harness(tmp_path, channel="chat", responses=list(responses))
        self.app, self.store = self.h.app, self.h.app.state.store
        self.call = self.h.runner.run(self.h.http.post("/calls", json={"channel": "chat"})).json()
        self.cid = self.call["call_id"]
        self.tasks, self.cs, self.reader = [], None, None
        self.listener = None

    def start(self, new_process=True):  # new_process=False: only the reader is replaced (client and queue kept)
        async def go():
            if not new_process:
                self.reader = ChatReader(self.cs, self.h.session, lambda w, t: self.queue.put_nowait((w, t)) or True,
                                         cursor=int((await self.cs.get_record()).get("chat_consumed") or 0))
                self.tasks = [asyncio.create_task(self.reader.run())]
                return
            cs = CallStateClient(self.cid, self.app.state.calls[self.cid]["worker_token"], agent="lost_card", base_url=BASE,
                                 transport=httpx.ASGITransport(app=self.app))
            if self.bind_sid:  # GAP workaround: record and transcript need a participant sid even on a chat call
                cs.caller_sid = "PA_chat"
                await cs.caller_joined("PA_chat")
            rec = await cs.get_record()
            cs.seed_seq(rec)  # as entrypoint seeds the line numbering
            consumed = int(rec.get("chat_consumed") or 0)  # as entrypoint seeds the reader
            queue = self.queue = asyncio.Queue(100)

            async def poster():
                while True:
                    who, text = await queue.get()
                    await cs.transcript(who, text)

            def on_item(e):  # as entrypoint's listener: every caller and agent message goes to the queue
                if e.item.type == "message" and (text := e.item.text_content):
                    queue.put_nowait(("caller" if e.item.role == "user" else "agent", text))
            self.h.session.on("conversation_item_added", on_item)
            self.listener = on_item
            self.cs = cs
            self.reader = ChatReader(cs, self.h.session, lambda w, t: queue.put_nowait((w, t)) or True, cursor=consumed)
            self.tasks = [asyncio.create_task(poster()), asyncio.create_task(self.reader.run())]
            self.poster = self.tasks[0]
        self.h.runner.run(go())

    def stop(self, new_process=True):
        async def go():
            tasks = self.tasks if new_process else [t for t in self.tasks if t is not self.poster]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if new_process:
                self.h.session.off("conversation_item_added", self.listener)
                await self.cs.aclose()
        self.h.runner.run(go())

    def _w(self):
        return {"Authorization": f"Bearer {self.app.state.calls[self.cid]['worker_token']}"}

    def send(self, *texts):
        return [self.store.add_inbound_chat(self.cid, t)["id"] for t in texts]

    def wait_acked(self, upto):
        async def go():
            for _ in range(400):
                if self.app.state.calls[self.cid]["chat_consumed"] >= upto:
                    await asyncio.sleep(0.5)  # the poster drains its queue
                    return
                await asyncio.sleep(0.05)
            raise AssertionError(f"not acked to {upto}")
        self.h.runner.run(go())

    def transcript(self):
        return [(l["who"], l["seq"], l["text"]) for l in self.app.state.calls[self.cid]["transcript"]]


@pytest.fixture
def chat(tmp_path):
    c = Chat(tmp_path, [say("hello there", "Hi, how can I help?"), say("what cards do I have", "You have a debit card."),
                        say("thanks bye", "Goodbye.")])
    c.start()
    yield c
    c.stop()


def test_three_messages_transcript_replies_acks_restart_and_duplicate(chat):
    ids = chat.send("hello there", "what cards do I have", "thanks bye")
    assert ids == [1, 2, 3]
    chat.wait_acked(3)
    rows = chat.transcript()
    assert [(w, t) for w, _, t in rows] == [("caller", "hello there"), ("agent", "Hi, how can I help?"),
                                            ("caller", "what cards do I have"), ("agent", "You have a debit card."),
                                            ("caller", "thanks bye"), ("agent", "Goodbye.")]
    assert [s for _, s, _ in rows] == [0, 1, 2, 3, 4, 5]  # the worker's own seq, one counter for both speakers
    assert chat.app.state.calls[chat.cid]["chat_consumed"] == 3 and chat.reader.cursor == 3

    chat.stop(new_process=False)  # a restart of the reader: cursor from the record's chat_consumed
    fed = len(chat.h.llm.requests)
    chat.start(new_process=False)
    assert chat.reader.cursor == 3
    chat.h.runner.run(asyncio.sleep(1))
    assert len(chat.h.llm.requests) == fed and len(chat.transcript()) == 6  # nothing re-fed, nothing re-recorded

    chat.send("one more")  # a new message after the restart is read from after the acked id
    chat.wait_acked(4)
    assert chat.transcript()[6][::2] == ("caller", "one more")

    # the same event id again (the poll answers it twice): ignored, not fed, not recorded, not acked past itself
    chat.h.runner.run(chat.reader.handle({"id": 4, "text": "one more", "ts": "t", "channel": "chat"}))
    assert len([r for r in chat.transcript() if r[2] == "one more"]) == 1
    assert chat.app.state.calls[chat.cid]["chat_consumed"] == 4


# A 4-digit fragment is a leak unless it sits inside a random id or number: a hex-char neighbour on either side
# (32-hex call ids, item_<12 hex> ids, digits of a longer number) or a preceding "." (fractional part of a float
# timestamp). "_", "x", a following "." and non-hex letters do NOT exclude, so "item_4821", "4821.0", "x4821" are caught.
def leaks_fragment(body, frag):
    return re.search(r"(?<![0-9a-f.])" + re.escape(frag) + r"(?![0-9a-f])", body) is not None


def leaks(body, secret):
    return leaks_fragment(body, secret) if len(secret) <= 4 else secret in body  # full secrets: plain substring


def assert_no_bare_fragments(body):
    """The short bare fragments and the unspaced PAN must not appear (see leaks_fragment for what is excluded)."""
    bad = [f for f in ("4539", "0343", "6467") if leaks_fragment(body, f)] + (["pan"] if "4539148803436467" in body else [])
    assert not bad, (bad, body[:200])


def test_bare_fragment_check_ignores_random_ids_but_not_plain_fragments():
    for ok in ("call 81ce7722c0343c3696059791da923497: started", "id='item_d2af4bdf0343' x", "id='item_0343d2af4bdf'",
               "created_at=1794671587.6467142"):
        assert_no_bare_fragments(ok)
        assert not leaks(ok, "4821") and not leaks(ok, "4539 1488 0343 6467")
    assert not leaks("id='item_d2af4bdf4821'", "4821") and not leaks("created_at=1794671587.4821", "4821")
    for bad in ("card ending 0343", "call 81ce7722c0343c3696059791da923497: 6467", "item_0343", "0343.0", "x0343",
                "pan 4539148803436467", "pan 4539 1488 0343 6467"):
        with pytest.raises(AssertionError):
            assert_no_bare_fragments(bad)
    for bad in ("pin 4821", "item_4821", "4821.0", "x4821", "pan 4539 1488 0343 6467"):
        assert leaks(bad, "4821") or leaks(bad, "4539 1488 0343 6467"), bad


def test_planted_secrets_appear_nowhere(chat, caplog):
    caplog.set_level(logging.DEBUG)
    chat.send(SECRET_MSG)
    chat.wait_acked(1)
    c = chat.h.http
    responses = [
        chat.h.runner.run(c.get(f"/calls/{chat.cid}/chat/inbound", headers=chat._w())).text,
        json.dumps(chat.store.inbound_after(chat.cid, 0)),
        json.dumps(chat.store.conn.execute("SELECT text FROM chat_inbound").fetchall()),
        json.dumps(chat.transcript()),
        json.dumps(chat.store.conn.execute("SELECT * FROM call_events").fetchall()),
        json.dumps([str(r) for r in chat.h.llm.requests[-1].items] if chat.h.llm.requests else []),
        "\n".join(r.getMessage() for r in caplog.records),
    ]
    assert chat.transcript()[0][0] == "caller" and "[number withheld]" in chat.transcript()[0][2]
    assert "[token]" in chat.transcript()[0][2]
    for body in responses:
        for secret in PLANTED:
            assert not leaks(body, secret), (secret, body[:200])
        assert_no_bare_fragments(body)


def test_chat_call_needs_no_participant_sid_for_record_or_transcript(tmp_path):
    c = Chat(tmp_path, bind_sid=False)
    try:
        c.h.runner.run(CallStateClient(c.cid, c.app.state.calls[c.cid]["worker_token"], agent="lost_card", base_url=BASE,
                                       transport=httpx.ASGITransport(app=c.app)).get_record())
        assert c.h.runner.run(CallStateClient(c.cid, c.app.state.calls[c.cid]["worker_token"], agent="lost_card", base_url=BASE,
                                              transport=httpx.ASGITransport(app=c.app)).transcript("caller", "hi")) == 0
    finally:
        pass


def test_transcript_seq_continues_after_a_worker_process_restart(chat):
    chat.send("hello there")
    chat.wait_acked(1)
    chat.stop()
    chat.start()
    chat.send("what cards do I have")
    chat.wait_acked(2)
    assert ("caller", "what cards do I have") in [(w, t) for w, _, t in chat.transcript()]


def test_after_the_switch_worker_requests_need_the_voice_callers_sid(tmp_path, monkeypatch):
    """Pins today's behaviour (c0 SHOULD): once a chat call is chat+voice, call-state's check_caller applies, but nobody
    has been reported yet (the voice leg's joiner is reported when it joins). Until then the reader's transcript posts
    and the worker's record read are refused 409, so those lines are lost while the reader's cursor still acks."""
    from session_harness import FakeDispatcher
    monkeypatch.setattr(FakeDispatcher, "set_room_metadata", lambda self, room, metadata: None, raising=False)
    c = Chat(tmp_path, bind_sid=False)
    cs = CallStateClient(c.cid, c.app.state.calls[c.cid]["worker_token"], agent="lost_card", base_url=BASE,
                         transport=httpx.ASGITransport(app=c.app))
    run = c.h.runner.run
    assert run(cs.transcript("caller", "typed before")) == 0  # a chat call needs no sid
    r = run(c.h.http.post(f"/calls/{c.cid}/voice-leg", headers={"X-Keypad-Token": c.call["keypad_token"]}))
    assert r.status_code == 200 and c.app.state.calls[c.cid]["channel"] == "chat+voice"
    assert run(cs.transcript("caller", "typed in the gap", origin="chat")) is None  # 409 caller not joined: the line is lost
    with pytest.raises(httpx.HTTPStatusError) as e:
        run(cs.get_record())
    assert e.value.response.status_code == 409
    cs.caller_sid = "PA_voice"  # what the worker's participant_connected report does
    run(cs.caller_joined("PA_voice"))
    assert run(cs.transcript("caller", "spoken after the join", origin="voice")) is not None and run(cs.get_record())
    assert [l["text"] for l in c.app.state.calls[c.cid]["transcript"]] == ["typed before", "spoken after the join"]
    run(cs.aclose())


def test_pure_chat_call_state_read_and_handoff_pass_without_a_sid(tmp_path):
    """A pure chat call has no participant sid: the state read and the handoff pass the caller check (voice keeps it)."""
    c = Chat(tmp_path, bind_sid=False)
    cs = CallStateClient(c.cid, c.app.state.calls[c.cid]["worker_token"], agent="lost_card", base_url=BASE,
                         transport=httpx.ASGITransport(app=c.app))
    assert c.h.runner.run(cs.get_state())
    assert c.h.runner.run(cs.request_handoff("front_door")) != {"refused": "caller not joined"}
    c.h.runner.run(cs.aclose())


def test_ending_the_chat_stops_the_real_reader_within_a_second(tmp_path):
    """The real client against the real route: the parked poll answers 409 when the caller ends the chat, and the
    reader hands over to on_ended (the entrypoint's job end) instead of polling on."""
    c = Chat(tmp_path)
    c.start()
    c.stop()  # the fixture's own reader: this test runs one with on_ended
    ended = asyncio.Event()

    async def on_ended():
        ended.set()

    async def go():
        cs = CallStateClient(c.cid, c.app.state.calls[c.cid]["worker_token"], agent="lost_card", base_url=BASE,
                             transport=httpx.ASGITransport(app=c.app))
        task = asyncio.create_task(ChatReader(cs, c.h.session, lambda w, t: True, on_ended=on_ended).run())
        await asyncio.sleep(0.5)  # parked in the long-poll
        assert not ended.is_set()
        t = asyncio.get_running_loop().time()
        r = await c.h.http.post(f"/calls/{c.cid}/end", headers={"X-Keypad-Token": c.call["keypad_token"]})
        assert r.status_code == 200
        await asyncio.wait_for(ended.wait(), 3)
        assert asyncio.get_running_loop().time() - t < 1.0
        await asyncio.wait_for(task, 1)  # the reader has returned
        await cs.aclose()
    c.h.runner.run(go())

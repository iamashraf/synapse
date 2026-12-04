"""chat-verify worker part against the real call-state (ASGI, flag on): the gate takes the caller's ID, date of birth and
code from the typed secret rows, so no model, history, transcript line, log or stored row ever holds them."""
import asyncio
import base64
import logging
import re
import time
from types import SimpleNamespace

import httpx
import pytest
from test_chat_expect import ORIGIN
from test_voice_callstate import Clock, make_env

from synapse.demo_secrets import DEMO_DOBS
from synapse.workers import chat_verify, lines
from synapse.workers.chat_inbound import ChatReader
from synapse.workers.chat_verify import ChatVerifyGate, chat_verify_gate
from synapse.workers.common import CallStateClient
from synapse.workers.verify import _NOT_VERIFIED, run_verification

V = lines.CHAT.VERIFY
DOB = DEMO_DOBS["C1001"]
DOB_TEXT = f"{DOB.day} {DOB.strftime('%B')} {DOB.year}"
NOT_VERIFIED = _NOT_VERIFIED


class FakeSTT:
    """The worker's speech-to-text: one recognize per clip. None raises, as Whisper down would."""

    def __init__(self, heard):
        self.heard, self.frames = heard, []

    async def recognize(self, frame):
        self.frames.append(frame)
        if self.heard is None:
            raise httpx.ConnectError("stt down")
        return SimpleNamespace(alternatives=[SimpleNamespace(text=self.heard)])


class NoSession:
    """The reader's session: any use at all is a model path a diverted turn must not take."""

    def __getattr__(self, name):
        raise AssertionError(f"a diverted turn touched the session: {name}")


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
        monkeypatch.setenv("OTP_SENDER", "demo_phone")
        self.tmp, self.mp = tmp_path, monkeypatch
        self.env = make_env(tmp_path, clock=Clock())
        self.app = self.env.app
        self.posts: list[tuple[str, str]] = []
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=ORIGIN, headers={"Origin": ORIGIN})
        self.call = None

    async def start(self):
        self.call = (await self.http.post("/calls", json={"channel": "chat"})).json()
        self.cid = self.call["call_id"]
        self.client = CallStateClient(self.cid, self.app.state.calls[self.cid]["worker_token"], agent="front_door", base_url=ORIGIN,
                                      transport=httpx.ASGITransport(app=self.app))
        self.gate = ChatVerifyGate(self.client, lambda who, text: self.posts.append((who, text)) or True)
        self.reader = ChatReader(self.client, NoSession(), lambda who, text: self.posts.append((who, text)) or True, gate=self.gate)
        self.deps = type("Deps", (), {"client": self.client, "chat_gate": self.gate})()
        self.task = asyncio.create_task(run_verification(self.deps, "strong"))
        await self.asked(V.ASK_ID)

    async def asked(self, line):
        for _ in range(400):
            if ("agent", line) in self.posts:
                return
            if self.task.done():
                break
            await asyncio.sleep(0.01)
        raise AssertionError(f"never asked {line!r}: {self.posts}")

    async def type(self, text):
        r = await self.http.post(f"/calls/{self.cid}/messages", json={"text": text}, headers={"X-Keypad-Token": self.call["keypad_token"]})
        for ev in await self.client.chat_inbound(self.reader.cursor, 1):
            await self.reader.handle(ev)
        return r

    async def speak(self, heard):
        """The caller presses Say it: one clip goes to call-state, and the gate's speech-to-text hears `heard`."""
        self.gate.stt = FakeSTT(heard)
        r = await self.http.post(f"/calls/{self.cid}/chat/voice", json={"audio": base64.b64encode(b"\x01\x00" * 16000).decode()},
                                 headers={"X-Keypad-Token": self.call["keypad_token"]})
        for ev in await self.client.chat_inbound(self.reader.cursor, 1):
            await self.reader.handle(ev)
        return r

    def code(self):
        return self.app.state.otp_outbox[self.cid]

    def tier(self):
        return self.app.state.calls[self.cid]["record"].tier

    def everywhere(self, state=True):
        """Every place text is kept. state=False leaves out the call dict and audit file: once verified they hold the customer id."""
        rows = repr(self.posts) + repr(self.app.state.store.inbound_after(self.cid, 0, limit=1000))
        if not state:
            return rows
        call = self.app.state.calls[self.cid]
        kept = repr(call).replace(call["keypad_hash"], "<hash>").replace(call["worker_hash"], "<hash>")
        kept = re.sub(r"\b1\d{9}(\.\d+)?\b", "<epoch>", kept)  # hashes of random tokens and clock readings can spell a year or the code
        return rows + kept + (self.tmp / "a.jsonl").read_text()


def rig_test(fn=None, *, lifetime=None, tick=None):
    if fn is None:
        return lambda f: rig_test(f, lifetime=lifetime, tick=tick)

    def wrapper(tmp_path, monkeypatch, caplog):
        caplog.set_level(logging.DEBUG)
        if lifetime:
            monkeypatch.setattr(chat_verify, "LIFETIME", lifetime)
        if tick:  # before the rig starts: the gate reads TICK for its first wait as soon as it has asked
            monkeypatch.setattr(chat_verify, "TICK", tick)

        async def go():
            r = Rig(tmp_path, monkeypatch)
            try:
                await r.start()
                await fn(r, caplog)
            finally:
                r.task.cancel()
                await asyncio.gather(r.task, return_exceptions=True)
                await r.http.aclose()
                await r.client.aclose()
        asyncio.run(go())
    wrapper.__name__ = fn.__name__
    return wrapper


@rig_test
async def test_id_dob_and_code_verify_and_no_secret_leaves_the_gate(r, caplog):
    await r.type("my id is C1001")
    await r.asked(V.ASK_DOB)
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    assert r.tier() == "unverified"  # the date alone never gives strong_verified
    code = r.code()
    await r.type(code)
    assert await r.task == "verified: strong_verified" and r.tier() == "strong_verified"
    assert [p for p in r.posts if p[0] == "caller"] == [("caller", V.HELD[k]) for k in ("id", "dob", "code")]
    for secret in ("C1001", "1001"):
        assert secret not in r.everywhere(state=False) + caplog.text, secret
    for secret in (DOB.isoformat(), DOB_TEXT, str(DOB.year), code):
        assert secret not in r.everywhere() + caplog.text, secret
    assert r.app.state.chat_raw == {} and "chat_expect" not in r.app.state.calls[r.cid]  # nothing kept, no ask left open
    assert (await r.type("my pin is 4821")).status_code == 422  # the gate is over: a number is refused again


@rig_test
async def test_a_wrong_code_is_asked_again_then_the_right_one_verifies(r, caplog):
    await r.type("C1001")
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    wrong = "000000" if r.code() != "000000" else "000001"
    await r.type(wrong)
    await r.asked(V.CODE_RETRY)
    await r.type(r.code())
    assert await r.task == "verified: strong_verified"


@rig_test
async def test_three_wrong_codes_is_refused_not_reissued(r, caplog):
    await r.type("C1001")
    await r.type(DOB_TEXT)
    wrong = "000000" if r.code() != "000000" else "000001"
    for _ in range(3):
        await r.type(wrong)
    assert await r.task == NOT_VERIFIED and ("agent", V.REFUSED) in r.posts and r.tier() == "unverified"
    assert ("agent", V.CODE_DEAD) not in r.posts


@rig_test(lifetime=0.5)
async def test_the_code_step_alone_never_verifies_and_the_gate_times_out(r, caplog):
    await r.type("C1001")
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    assert await r.task == NOT_VERIFIED and r.tier() == "unverified"
    assert "chat_expect" not in r.app.state.calls[r.cid]  # the ask is closed on the way out


@rig_test
async def test_three_wrong_dates_is_refused(r, caplog):
    await r.type("C1001")
    for _ in range(3):
        await r.type("1 January 1950")
    assert await r.task == NOT_VERIFIED and ("agent", V.REFUSED) in r.posts and r.tier() == "unverified"


@rig_test
async def test_three_unreadable_ids_is_refused_and_asks_again_between(r, caplog):
    for _ in range(3):
        await r.type("no idea")
    assert r.posts.count(("agent", V.ID_RETRY)) == 2 and await r.task == NOT_VERIFIED


@rig_test
async def test_a_message_with_no_raw_after_a_restart_is_a_miss(r, caplog):
    await r.http.post(f"/calls/{r.cid}/messages", json={"text": "C1001"}, headers={"X-Keypad-Token": r.call["keypad_token"]})
    r.app.state.chat_raw.clear()  # call-state restarted: the memory-only text is gone
    for ev in await r.client.chat_inbound(0, 1):
        await r.reader.handle(ev)
    await r.asked(V.ID_RETRY)
    assert r.gate.step == "id"


@rig_test
async def test_call_state_down_mid_verify_says_so_and_does_not_verify(r, caplog):
    async def down(*a, **kw):
        raise httpx.ConnectError("down")
    r.client.chat_verify_start = down
    await r.type("C1001")
    await r.type(DOB_TEXT)
    assert await r.task == NOT_VERIFIED and ("agent", V.DOWN) in r.posts
    assert "chat_expect" not in r.app.state.calls[r.cid]


@rig_test
async def test_an_expired_code_is_reissued_once_through_the_date(r, caplog):
    await r.type("C1001")
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    r.app.state.bank.execute("UPDATE otp SET expires_at=0 WHERE call_id=?", (r.cid,))
    await r.type("123456")
    await r.asked(V.CODE_DEAD)
    await r.type(DOB_TEXT)
    await r.type(r.code())
    assert await r.task == "verified: strong_verified"


def test_the_gate_exists_only_for_a_chat_call_with_the_flag(monkeypatch):
    args = (object(), lambda *a: True)
    monkeypatch.delenv("SYNAPSE_CHAT_VERIFY", raising=False)
    assert chat_verify_gate("chat", *args) is None
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    assert chat_verify_gate("voice", *args) is None and chat_verify_gate("chat+voice", *args) is None
    assert isinstance(chat_verify_gate("chat", *args), ChatVerifyGate)


def test_a_diverted_typed_secret_makes_no_model_call_and_no_history_item(tmp_path, monkeypatch):
    """The real session, model and reader: the secret row never reaches them; the next ordinary message still does."""
    from fake_llm import say
    from test_chat_e2e import Chat
    monkeypatch.setenv("SYNAPSE_CHAT_VERIFY", "1")
    monkeypatch.setenv("OTP_SENDER", "demo_phone")
    c = Chat(tmp_path, [say("hello there", "Hi, how can I help?")])
    c.start()
    try:
        c.tasks[1].cancel()  # the plain reader: replace it with one that has the gate
        posts = []
        gate = ChatVerifyGate(c.cs, lambda who, text: posts.append((who, text)) or True)
        c.reader = ChatReader(c.cs, c.h.session, lambda w, t: c.queue.put_nowait((w, t)) or True, gate=gate)
        run = c.h.runner.run

        async def go():
            reader_task = asyncio.create_task(c.reader.run())
            gate_task = asyncio.create_task(gate.run())
            while gate.step != "id":
                await asyncio.sleep(0.01)
            start_items = len(c.h.session.history.items)  # the agent's own opening lines
            r = await c.h.http.post(f"/calls/{c.cid}/messages", json={"text": "C1001"}, headers={"X-Keypad-Token": c.call["keypad_token"]})
            assert r.status_code == 200
            for _ in range(200):
                if c.app.state.calls[c.cid]["chat_consumed"] >= 1:
                    break
                await asyncio.sleep(0.02)
            n_before, items_before = len(c.h.llm.requests), len(c.h.session.history.items)
            c.store.add_inbound_chat(c.cid, "hello there")
            for _ in range(200):
                if c.app.state.calls[c.cid]["chat_consumed"] >= 2:
                    break
                await asyncio.sleep(0.02)
            reader_task.cancel()
            gate_task.cancel()
            await asyncio.gather(reader_task, gate_task, return_exceptions=True)
            return n_before, items_before - start_items
        n_before, items_before = run(go())
        assert n_before == 0 and items_before == 0  # the diverted turn: no model request, no history item
        assert len(c.h.llm.requests) == 1  # the ordinary message after it
        assert "C1001" not in repr([r.items for r in c.h.llm.requests]) + repr(c.h.session.history.items)
        assert ("caller", V.HELD["id"]) in posts
    finally:
        c.stop()



def page_verify(r, dob=DOB, cid="C1001"):
    """What the caller page's secret form does: the caller routes with the call's keypad token, no chat message at all."""
    async def post(path, body):
        return (await r.http.post(f"/calls/{r.cid}/caller/chat/verify/{path}", json=body, headers={"X-Keypad-Token": r.call["keypad_token"]})).json()
    return post


@rig_test
async def test_a_typed_id_reaches_the_gate_even_when_the_row_wakes_the_poll_before_its_raw_slot_exists(r, caplog):
    """The insert wakes the parked long-poll; the raw slot is written just after. A read in that gap returned the placeholder
    with no raw, so the gate saw an unreadable ID. Simulated by a message thread that is slow to finish after the insert."""
    store, real = r.app.state.store, r.app.state.store.add_inbound_chat

    def slow(*a, **k):
        row = real(*a, **k)
        time.sleep(0.3)  # the thread is descheduled right after the insert and its wake
        return row
    store.add_inbound_chat = slow
    reader = asyncio.create_task(r.reader.run())
    try:
        await asyncio.sleep(0.2)  # the poll is parked
        await r.http.post(f"/calls/{r.cid}/messages", json={"text": "C1001"}, headers={"X-Keypad-Token": r.call["keypad_token"]})
        await r.asked(V.ASK_DOB)
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


@rig_test(tick=0.05)
async def test_the_gate_ends_when_the_page_verifies_through_the_caller_routes(r, caplog):
    """Symptom A: the page's own verify calls complete the verification; the gate was waiting for an ID message."""
    post = page_verify(r)
    assert await post("start", {"customer_id": "C1001", "dob": DOB.isoformat()}) == {"sent": True}
    assert await post("code", {"code": r.code()}) == {"verified": True}
    assert await asyncio.wait_for(r.task, 5) == "verified: strong_verified"
    call = r.app.state.calls[r.cid]
    assert "chat_expect" not in call and r.gate.step is None


@rig_test(tick=60)  # the gate does not poll in this test: the call-state side alone must close the ask
async def test_a_page_verified_call_takes_the_next_message_as_plain_chat_not_as_an_id(r, caplog):
    """Right after the page's verify/code succeeds, before the gate has looked: the ask is already closed in call-state."""
    post = page_verify(r)
    await post("start", {"customer_id": "C1001", "dob": DOB.isoformat()})
    await post("code", {"code": r.code()})
    assert "chat_expect" not in r.app.state.calls[r.cid]
    assert (await r.http.post(f"/calls/{r.cid}/messages", json={"text": "my pin is 4821"}, headers={"X-Keypad-Token": r.call["keypad_token"]})).status_code == 422


@rig_test(lifetime=2)
async def test_a_code_that_could_not_be_sent_ends_with_the_down_line_and_asks_for_no_code(r, caplog):
    r.app.state.bank.execute("UPDATE customers SET contact='+44 20 7946 0000' WHERE id='C1001'")  # not a demo phone: never sent
    await r.type("C1001")
    await r.type(DOB_TEXT)
    assert await r.task == NOT_VERIFIED and ("agent", V.DOWN) in r.posts and ("agent", V.REFUSED) not in r.posts
    assert ("agent", V.ASK_CODE) not in r.posts and "chat_expect" not in r.app.state.calls[r.cid]
    assert "keypad" not in V.DOWN  # a chat call shows no keypad once the ask is closed (customer ChatPanel: only for expect "pin")


@rig_test
async def test_spoken_id_date_and_code_verify_and_no_secret_leaves_the_gate(r, caplog):
    assert (await r.speak("C one zero zero one.")).json() == {"state": "sent"}
    await r.asked(V.ASK_DOB)
    assert r.gate.stt.frames[0].sample_rate == 16000 and r.gate.stt.frames[0].samples_per_channel == 16000
    await r.speak(DOB_TEXT + ".")
    await r.asked(V.ASK_CODE)
    code = r.code()
    await r.speak(" ".join(code) + ".")  # Whisper writes spoken digits apart, with a full stop
    assert await r.task == "verified: strong_verified" and r.tier() == "strong_verified"
    assert [p for p in r.posts if p[0] == "caller"] == [("caller", V.HELD[k]) for k in ("id", "dob", "code")]
    for secret in ("C1001", "1001", "one zero zero one"):
        assert secret not in r.everywhere(state=False) + caplog.text, secret
    for secret in (DOB.isoformat(), DOB_TEXT, str(DOB.year), code, " ".join(code)):
        assert secret not in r.everywhere() + caplog.text, secret
    assert r.app.state.chat_raw == {}


@rig_test
async def test_spoken_code_words_are_read_as_digits(r, caplog):
    await r.type("C1001")
    await r.type(DOB_TEXT)
    await r.asked(V.ASK_CODE)
    words = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"]
    await r.speak(", ".join(words[int(d)] for d in r.code()))
    assert await r.task == "verified: strong_verified"


@rig_test
async def test_speech_to_text_down_is_one_miss_and_the_step_is_asked_again(r, caplog):
    await r.speak(None)
    await r.asked(V.ID_RETRY)
    assert r.gate.step == "id" and "ConnectError" in caplog.text
    await r.speak("C1001")
    await r.asked(V.ASK_DOB)


@rig_test
async def test_a_misheard_answer_counts_like_a_typo(r, caplog):
    for _ in range(3):
        await r.speak("see you later")
    assert r.posts.count(("agent", V.ID_RETRY)) == 2 and await r.task == NOT_VERIFIED

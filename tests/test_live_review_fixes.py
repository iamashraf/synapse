"""The independent review of the live transcript: one test per finding, each written to fail before its fix."""
import asyncio
import copy
import json
import re
import threading
from types import SimpleNamespace

import httpx

from synapse.guard import cue_state, mask_display, mask_partial
from synapse.workers import live_transcript
from synapse.workers.common import CallStateClient
from synapse.workers.live_transcript import CallerInterim, PartialPoster


def run(coro):
    return asyncio.run(coro)


# ---- 1: a new worker on an old call-state ------------------------------------------------------------------------

def _client(handler):
    return CallStateClient("c1", "tok-review-test-0123456789", agent="front_door", base_url="http://cs",
                           transport=httpx.MockTransport(handler))


def test_1_a_final_refused_by_an_old_call_state_is_sent_again_without_the_new_fields():
    sent = []

    def old_callstate(request):
        body = json.loads(request.content) if request.content else {}
        sent.append((request.url.path, body))
        if request.url.path.endswith("/transcript") and ({"seg", "truncated", "cue"} & set(body)):
            return httpx.Response(422, json={"detail": "extra fields not permitted"})
        return httpx.Response(204)

    async def go():
        c = _client(old_callstate)
        seq = await c.transcript("agent", "I can explain", seg="abc", truncated=True, cue=True)
        await c.aclose()
        return seq
    seq = run(go())
    assert seq is not None
    paths = [p for p, _ in sent]
    assert paths == ["/calls/c1/transcript", "/calls/c1/transcript", f"/calls/c1/transcript/{seq}/cut"]
    assert not {"seg", "truncated", "cue"} & set(sent[1][1])


def test_1_grounding_checks_refused_by_an_old_call_state_are_sent_again_without_them(caplog):
    sent = []
    grounding = {"status": "answered", "gate_score": 0.9, "sources": [], "checks": {"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"}}

    def old_callstate(request):
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(422 if "checks" in body.get("grounding", {}) else 204)

    async def go():
        c = _client(old_callstate)
        seq = await c.transcript("agent", "It is 15 pounds.", grounding=grounding)
        await c.aclose()
        return seq
    assert run(go()) is not None
    assert len(sent) == 2 and sent[1]["grounding"] == {k: v for k, v in grounding.items() if k != "checks"}
    assert "event=transcript_checks_dropped" in caplog.text and "It is 15" not in caplog.text


def test_1_partial_404_from_an_old_call_state_pauses_the_speaker(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    calls = []

    class Old:
        call_id = "c1"

        async def partial(self, *a):
            calls.append(a)
            return 404

    p = PartialPoster(Old())

    async def go():
        t = asyncio.create_task(p.run())
        p.put("agent", "aaa", "one ")
        await asyncio.sleep(0.05)
        p.put("agent", "aaa", "one two ")
        await asyncio.sleep(0.05)
        t.cancel()
    run(go())
    assert len(calls) == 1


# ---- 2: a secret joined by punctuation ---------------------------------------------------------------------------

SECRETS = ["my password: Summer!2024xyz is it", "password: abc.defghij ok", "api_key = ab/cdefghij ok", "Bearer ab.cdefghij ok",
           "token: ab.c/defghijk later", "secret=Pass.word99 done", "the password: Tr0ub4dor&3horse ok",
           "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghijklmnop ok", "my pin is 4821", "card ending four four one seven"]
MARKERS = {"number", "withheld", "token", "removed", "customer", "password", "api_key", "bearer", "secret"}  # markers and key names, never values


def _words(t):
    return [w.lower() for w in re.findall(r"\w+", t)]


def _finals(s):
    cue_state.end("t2")
    plain = mask_display(s)
    cue_state.step("t2", "please say your pin")
    strict = mask_display(s, "t2")
    cue_state.end("t2")
    return [_words(plain), _words(strict)]


def test_2_no_prefix_shows_a_word_the_final_withholds():
    """Differential on every word, not only number words: a partial never shows a word more often than both finals do."""
    for s in SECRETS:
        fs = _finals(s)
        for i in range(1, len(s) + 1):
            shown = _words(mask_partial(s[:i])[0])
            bad = [w for w in set(shown) if w not in MARKERS and any(shown.count(w) > f.count(w) for f in fs)]
            assert not bad, (s[:i], mask_partial(s[:i])[0], bad)


def test_2_the_first_piece_of_a_punctuated_secret_is_held():
    assert "summer" not in mask_partial("my password: Summer!")[0].lower()
    assert "abc" not in mask_partial("password: abc.")[0]


# ---- 3: live views have their own stream budget -------------------------------------------------------------------

def test_3_a_live_view_does_not_use_the_firehose_slots(tmp_path):
    from console_fixtures import CALL
    from test_console_live import frames, setup
    env = setup(tmp_path)
    env.app.state.hub.max_streams = 0  # every /api/events slot taken
    assert env.sup.get("/api/events").status_code == 429
    r, f = frames(env, env.sup)
    assert r.status_code == 200 and f[0]["event"] == "snapshot"
    assert CALL


# ---- 4: a partial takes no deep copy of the call ------------------------------------------------------------------

def test_4_a_partial_takes_no_deep_copy_under_the_lock(tmp_path, monkeypatch):
    from synapse.callstate import app as cs_app
    from tests.test_callstate_staff_wiring import build, new, w
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    copies = []
    real = copy.deepcopy
    monkeypatch.setattr(cs_app.copy, "deepcopy", lambda x, *a, **k: (copies.append(1), real(x, *a, **k))[1])
    r = c.post(f"/calls/{call['call_id']}/partial", json={"who": "agent", "seg": "aaa", "rev": 0, "text": "hello there ", "held": False}, headers=w(call))
    assert r.status_code == 204 and copies == []


# ---- 5: the stream's permission is checked again for everyone -----------------------------------------------------

def test_5_a_supervisor_who_loses_the_role_mid_stream_is_revoked(tmp_path, monkeypatch):
    from synapse.console import calls_api
    from test_console_live import frames, setup
    monkeypatch.setattr(calls_api, "LIVE_RECHECK", 0.2)
    env = setup(tmp_path)

    def demote():  # the stored roles change while the session lives on (set_roles would also end the session)
        import sqlite3
        with sqlite3.connect(env.app.state.ctx.users.path) as db:
            db.execute("UPDATE users SET roles='agent', role='agent' WHERE id=?", (env.sup.id,))

    threading.Timer(0.2, demote).start()
    r, f = frames(env, env.sup, after=3.0)
    assert f[-1]["event"] == "revoked"


# ---- 6: cut fillers, the observer, the memory offer ---------------------------------------------------------------

def test_6_a_cut_filler_is_still_a_filler(monkeypatch):
    from synapse.workers.common import TurnEvidence
    ev = TurnEvidence()
    item = SimpleNamespace(id="i1", type="message", role="assistant", text_content="Let me", interrupted=True)
    ev.fillers.add("i1")
    assert ev.answers(item) is False


def test_6_the_observer_skips_a_cut_agent_line():
    from synapse.control.service import jobs_from_events
    e = {"kind": "call.transcript", "id": "c" * 32, "data": {"who": "agent", "text": "Here is what", "seq": 3, "final": True, "truncated": True}}
    assert jobs_from_events([e]) == []
    e["data"]["truncated"] = False
    assert len(jobs_from_events([e])) == 1


def test_6_an_offer_the_caller_never_heard_is_not_armed():
    from synapse.workers import memory_offer

    class Handle:
        interrupted = True
        chat_items = [SimpleNamespace(role="assistant", text_content="Last time we were part way")]

        def add_done_callback(self, cb):
            cb(self)

    deps = SimpleNamespace(offer_open=None)
    memory_offer.arm_when_heard(deps, Handle(), "freeze debit card")
    assert deps.offer_open is None
    Handle.chat_items = [SimpleNamespace(role="assistant", text_content="... Are you calling about that, or something else?")]
    memory_offer.arm_when_heard(deps, Handle(), "freeze debit card")
    assert deps.offer_open == "freeze debit card"


# ---- 7: call-state's cue window after a reply cut before "PIN" ----------------------------------------------------

def test_7_a_cue_flag_opens_call_states_window_for_a_cut_reply(tmp_path, monkeypatch):
    from tests.test_callstate_staff_wiring import H, build, new, w
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    cid = call["call_id"]
    post = lambda body: c.post(f"/calls/{cid}/transcript", json=body, headers=w(call))  # noqa: E731
    assert post({"who": "agent", "text": "To check it's you, please say your", "seq": 0, "truncated": True, "seg": "qq", "cue": True}).status_code == 204
    post({"who": "caller", "text": "four eight", "seq": 1})
    post({"who": "caller", "text": "two one", "seq": 2})
    texts = [t["text"] for t in c.get(f"/staff/calls/{cid}", headers=H).json()["transcript"]]
    assert "four" not in " ".join(texts[1:]) and "two" not in " ".join(texts[1:])


# ---- 8: the caller's seg closes on the speech-to-text final -------------------------------------------------------

def test_8_the_caller_seg_closes_on_the_final():
    p = SimpleNamespace(put=lambda *a: None, finish=lambda *a: None)
    heard = CallerInterim(p, SimpleNamespace(expecting=""), "c8")
    heard.heard(SimpleNamespace(transcript="first words ", is_final=False))
    first = heard.seg
    heard.heard(SimpleNamespace(transcript="first words", is_final=True))
    heard.heard(SimpleNamespace(transcript="second ", is_final=False))  # the next turn starts before the first item lands
    assert heard.take_seg() == first  # the first item: the closed seg
    second = heard.take_seg()  # the second item: the seg the new words went under, never the first again
    assert second is not None and second != first


# ---- 9: a long reply keeps moving ---------------------------------------------------------------------------------

def test_9_a_long_reply_sends_its_last_2000_characters(monkeypatch):
    monkeypatch.setattr(live_transcript, "INTERVAL", 0.01)
    sent = []

    class C:
        call_id = "c9"

        async def partial(self, who, seg, rev, text, held):
            sent.append(text)
            return 204

    p = PartialPoster(C())
    long = "word " * 500

    async def go():
        t = asyncio.create_task(p.run())
        p.put("agent", "aaa", long)
        await asyncio.sleep(0.03)
        p.put("agent", "aaa", long + "and the very end ")
        await asyncio.sleep(0.03)
        t.cancel()
    run(go())
    assert len(sent) == 2 and sent[-1].endswith("and the very end") and all(len(s) <= 2000 for s in sent)


# ---- 6: a read-back cut by the caller still ends its wait -------------------------------------------------------

def test_6_a_cut_read_back_ends_the_entered_wait_without_posting(monkeypatch):
    from test_worker_flow_engine import clock, d, engine
    clock.__wrapped__(monkeypatch)

    async def go():
        e, c = engine(flow=d("freeze_confirm", seq=2, deadline_in=100.0))
        await e.start()
        e.entered_after("I'll freeze your debit card. Shall I go ahead?")
        cut = SimpleNamespace(item=SimpleNamespace(type="message", role="assistant", text_content="I'll freeze your", interrupted=True))
        for h in list(e.session.handlers["conversation_item_added"]):
            h(cut)
        for _ in range(5):
            await asyncio.sleep(0)
        assert ("entered", "freeze_confirm") not in c.calls and e.session.handlers["conversation_item_added"] == []
        await e.aclose()
    asyncio.run(go())


# ---- latency: wake on a new row instead of fixed polls ------------------------------------------------------------

def test_latency_the_staff_feed_long_poll_returns_as_soon_as_a_row_lands(tmp_path, monkeypatch):
    import time as _time
    from tests.test_callstate_staff_wiring import H, build, new, w
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    after = c.get("/staff/events", headers=H).json()["next"]

    def speak():
        _time.sleep(0.3)
        c.post(f"/calls/{call['call_id']}/partial", json={"who": "agent", "seg": "aaa", "rev": 0, "text": "hello there ", "held": False}, headers=w(call))

    threading.Thread(target=speak).start()
    t = _time.monotonic()
    body = c.get(f"/staff/events?after={after}&wait=5", headers=H).json()
    took = _time.monotonic() - t
    assert [e["kind"] for e in body["items"]] == ["call.transcript_partial"] and 0.2 < took < 2.0


def test_latency_the_hub_long_polls_when_asked():
    from synapse.console import events

    class Client:
        configured = True

        def __init__(self):
            self.kw = []

        async def events(self, after=None, limit=200, **kw):
            self.kw.append(kw)
            return {"items": [], "next": 5, "gap": False}

    cl = Client()
    hub = events.EventHub(cl, None, long_poll=10.0)
    run(hub.poll_once())
    run(hub.poll_once())
    assert cl.kw == [{}, {"wait": 10.0}]  # the first read fixes the cursor at once; the next waits for a row


def test_latency_the_customer_stream_wakes_on_a_row(tmp_path, monkeypatch):
    import time as _time
    from synapse.callstate import chat_routes
    from test_callstate_chat_stream import new_call, next_frame
    from test_callstate_live_stream import partial
    from test_callstate_store import make_app
    monkeypatch.setattr(chat_routes, "POLL_S", 5.0)
    app = make_app(tmp_path)
    call = new_call(app)

    async def body():
        gen = chat_routes.stream(app.state.ctx, call["call_id"], -1)
        assert (await next_frame(gen))["event"] == "state"
        nxt = asyncio.ensure_future(next_frame(gen, timeout=3))
        await asyncio.sleep(0.2)
        t = _time.monotonic()
        await asyncio.to_thread(partial, app, call)
        f = await nxt
        await gen.aclose()
        return f, _time.monotonic() - t
    f, took = run(body())
    assert f["event"] == "partial" and took < 1.0

"""The transcript cut marker: a worker marks the line the caller interrupted; staff and the feed show it."""
import asyncio
import json

import httpx

from synapse.callstate.transcript import add_line, mark_truncated, view
from synapse.workers.common import CallStateClient
from tests.test_callstate_staff_wiring import H, build, new, w


def line(c, call, who, text, seq):
    assert c.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": seq}, headers=w(call)).status_code == 204


def cut(c, call, seq, headers=None):
    return c.post(f"/calls/{call['call_id']}/transcript/{seq}/cut", headers=w(call) if headers is None else headers)


def feed(c):
    return c.get("/staff/events?after=0&limit=500", headers=H).json()["items"]


def two_lines(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    line(c, call, "agent", "your card ends 4111 and I can", 0)
    line(c, call, "caller", "stop", 1)
    return app, c, call


def test_pure_marker_and_view():
    lines = []
    add_line(lines, "agent", "hello", 0, "t")
    assert view(lines)[0] == {"seq": 0, "at": "t", "who": "agent", "text": "hello", "truncated": False, "final": True}
    assert mark_truncated(lines, 5) is None and mark_truncated(lines, 0) == "agent"
    assert mark_truncated(lines, 0) is None and view(lines)[0]["truncated"] is True


def test_cut_marks_that_line_only_and_keeps_the_text_masked(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    assert cut(c, call, 0).status_code == 204
    t = c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["transcript"]
    assert [x["truncated"] for x in t] == [True, False] and "4111" not in json.dumps(t)
    line(c, call, "agent", "later", 2)
    assert [x["truncated"] for x in c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["transcript"]] == [True, False, False]


def test_feed_orders_line_then_cut_and_a_second_cut_adds_no_event(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    assert cut(c, call, 0).status_code == 204 and cut(c, call, 0).status_code == 204
    items = [e for e in feed(c) if e["kind"].startswith("call.transcript")]
    assert [(e["kind"], e["data"].get("who")) for e in items] == [
        ("call.transcript", "agent"), ("call.transcript", "caller"), ("call.transcript_cut", "agent")]
    assert items[0]["data"]["seq"] == 0 and items[2]["data"] == {"who": "agent", "seq": 0, "channel": "voice"}
    assert items[0]["seq"] < items[1]["seq"] < items[2]["seq"]


def test_cut_event_carries_the_cut_lines_seq_not_the_latest_and_never_text(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    line(c, call, "agent", "a later agent line", 2)
    assert cut(c, call, 0).status_code == 204 and cut(c, call, 0).status_code == 204
    cuts = [e for e in feed(c) if e["kind"] == "call.transcript_cut"]
    assert [e["data"] for e in cuts] == [{"who": "agent", "seq": 0, "channel": "voice"}]  # earlier seq, once, no text


def test_refusals(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    n = len(feed(c))
    assert cut(c, call, 9).status_code == 404
    assert cut(c, call, 0, headers={"Authorization": "Bearer nope"}).status_code == 403
    assert cut(c, call, 0, headers={}).status_code == 403
    assert c.post(f"/calls/{call['call_id']}/transcript/-1/cut", headers=w(call)).status_code == 422
    assert len(feed(c)) == n
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    assert cut(c, call, 0).status_code == 409


def test_another_calls_token_cannot_cut_and_a_missing_call_is_404(tmp_path, monkeypatch):
    app, c, a = two_lines(tmp_path, monkeypatch)
    b = new(c, app)
    line(c, b, "agent", "hi", 0)
    n = len(feed(c))
    r = c.post(f"/calls/{b['call_id']}/transcript/0/cut", headers=w(a))
    assert r.status_code == 403
    assert app.state.calls[b["call_id"]]["transcript"][0].get("truncated", False) is False and len(feed(c)) == n
    # same as every worker route: an unknown call id is 404 before the token is looked at
    assert c.post(f"/calls/{'e' * 32}/transcript/0/cut", headers=w(a)).status_code == 404


def test_the_flag_survives_a_restart(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    cut(c, call, 0)
    app2, c2, _ = build(tmp_path, monkeypatch)
    t = c2.get(f"/staff/calls/{call['call_id']}", headers=H).json()["transcript"]
    assert [x["truncated"] for x in t] == [True, False]


def client(handler):
    return CallStateClient("c1", "tok", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(handler))


def test_client_cuts_the_last_line_it_sent_for_that_speaker():
    seen = []
    c = client(lambda r: (seen.append((r.method, r.url.path)), httpx.Response(204))[1])
    assert asyncio.run(c.transcript_cut("agent")) is False and seen == []  # nothing sent yet: no request
    asyncio.run(c.transcript("agent", "a"))
    asyncio.run(c.transcript("caller", "b"))
    asyncio.run(c.transcript("agent", "c"))
    assert asyncio.run(c.transcript_cut("agent")) is True
    assert seen[-1] == ("POST", "/calls/c1/transcript/2/cut")


def test_client_cut_never_raises():
    def boom(r):
        if r.url.path.endswith("/cut"):
            raise httpx.ConnectError("down")
        return httpx.Response(204)
    c = client(boom)
    asyncio.run(c.transcript("agent", "a"))
    assert asyncio.run(c.transcript_cut("agent")) is False
    c2 = client(lambda r: httpx.Response(404 if r.url.path.endswith("/cut") else 204))
    asyncio.run(c2.transcript("agent", "a"))
    assert asyncio.run(c2.transcript_cut("agent")) is False


def test_channel_is_voice_by_default_chat_when_set_and_a_closed_set(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    cid = call["call_id"]
    started = [e for e in feed(c) if e["kind"] == "call.started"][0]
    assert started["data"]["channel"] == "voice"
    assert c.get("/staff/calls", headers=H).json()["items"][0]["channel"] == "voice"
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["channel"] == "voice"
    app.state.calls[cid]["channel"] = "chat"
    assert c.get("/staff/calls", headers=H).json()["items"][0]["channel"] == "chat"
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["channel"] == "chat"
    app.state.calls[cid]["channel"] = "<script>"
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["channel"] == "voice"


def test_staff_item_carries_its_int_seq_and_a_cut_line_is_truncated_with_that_seq(tmp_path, monkeypatch):
    app, c, call = two_lines(tmp_path, monkeypatch)
    assert cut(c, call, 0).status_code == 204
    t = c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["transcript"]
    assert [(x["seq"], x["truncated"]) for x in t] == [(0, True), (1, False)]
    assert all(type(x["seq"]) is int for x in t) and "4111" not in json.dumps(t)  # seq added, masking unchanged


def test_the_worker_marks_an_interrupted_agent_line_cut_right_after_posting_it(monkeypatch):
    """The library adds an interrupted reply with `interrupted=True`; the poster marks that line cut, so staff see
    '… interrupted'. A line the item does not flag is never cut."""
    from types import SimpleNamespace

    from session_harness import fake_job_ctx
    from synapse.workers import agent

    async def go():
        ctx = fake_job_ctx(monkeypatch)
        ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "voice"})
        await agent.entrypoint(ctx)
        fire = ctx.session.handlers["conversation_item_added"]
        for n, (role, cut_off) in enumerate((("user", None), ("assistant", True), ("user", None), ("assistant", False))):
            item = SimpleNamespace(id=f"i{n}", type="message", role=role, text_content=f"words {n}", metrics={})
            if cut_off is not None:
                item.interrupted = cut_off
            fire(SimpleNamespace(item=item))
        await asyncio.sleep(0.05)
        return ctx
    ctx = asyncio.run(go())
    assert [w for w, *_ in ctx.lines] == ["caller", "agent", "caller", "agent"]
    assert ctx.cuts == [("agent", 1)]  # after its own line was posted, before the next one

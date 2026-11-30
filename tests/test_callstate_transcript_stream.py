"""Streaming transcripts (v1.6f): final flag, PATCH updates, speaking, replace-in-feed, rate limits, client."""
import asyncio
import json
import sqlite3

import httpx
import pytest

from synapse.callstate.store import Store
from synapse.workers.common import CallStateClient
from tests.test_callstate_staff_wiring import H, build, new, w


def post(c, call, who, text, seq, **extra):
    return c.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": seq, **extra}, headers=w(call))


def patch(c, call, seq, text, final=False, headers=None):
    return c.patch(f"/calls/{call['call_id']}/transcript/{seq}", json={"text": text, "final": final},
                   headers=w(call) if headers is None else headers)


def feed(c):
    return c.get("/staff/events?after=0&limit=500", headers=H).json()["items"]


def live(tmp_path, monkeypatch):
    app, c, clk = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert post(c, call, "caller", "my card is", 0, final=False).status_code == 204
    return app, c, clk, call


def raw_everything(app, c, call):
    """Every byte the call could have leaked into: the raw transcript column, S2, the feed rows."""
    db = sqlite3.connect(app.state.ctx.store.conn.execute("PRAGMA database_list").fetchone()[2])
    stored = db.execute("SELECT transcript FROM calls WHERE id=?", (call["call_id"],)).fetchone()[0]
    events = json.dumps(db.execute("SELECT kind, data FROM call_events").fetchall())
    s2 = c.get(f"/staff/calls/{call['call_id']}", headers=H).text
    return stored + events + s2 + json.dumps(feed(c))


def test_post_final_defaults_true_and_can_be_false(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    assert post(c, call, "agent", "done", 1).status_code == 204
    t = c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["transcript"]
    assert [x["final"] for x in t] == [False, True]
    ev = [e["data"] for e in feed(c) if e["kind"] == "call.transcript"]
    assert ev == [{"who": "caller", "text": "my card is", "seq": 0, "final": False, "channel": "voice"},
                  {"who": "agent", "text": "done", "seq": 1, "final": True, "channel": "voice"}]


def test_card_number_split_over_three_patches_is_never_unmasked(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    for text, final in (("my card is 4111", False), ("my card is 4111 1111 11", False),
                        ("my card is 4111 1111 1111 1111", True)):
        clk.t += 1
        assert patch(c, call, 0, text, final).status_code == 204
        everything = raw_everything(app, c, call)
        for bad in ("4111", "1111"):
            assert bad not in everything
    assert post(c, call, "caller", "pin", 1, final=False).status_code == 204
    for text in ("my pin is 48", "my pin is 4821"):
        clk.t += 1
        assert patch(c, call, 1, text).status_code == 204
        assert "4821" not in raw_everything(app, c, call)


def test_shorter_masked_update_ignored_unless_final(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    assert patch(c, call, 0, "my card is here now").status_code == 204
    n = len(feed(c))
    assert patch(c, call, 0, "my card").status_code == 204  # shorter: no write, no event
    assert len(feed(c)) == n and app.state.calls[call["call_id"]]["transcript"][0]["text"] == "my card is here now"
    assert patch(c, call, 0, "my card", final=True).status_code == 204  # final is accepted even if shorter
    assert app.state.calls[call["call_id"]]["transcript"][0]["text"] == "my card"
    assert app.state.calls[call["call_id"]]["transcript"][0]["final"] is True


def test_refusals(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    assert patch(c, call, 9, "x").status_code == 404
    assert patch(c, call, 0, "").status_code == 422 and patch(c, call, 0, "x" * 2001).status_code == 422
    assert patch(c, call, 0, "x", headers={"Authorization": "Bearer nope"}).status_code == 403
    assert patch(c, call, 0, "done", final=True).status_code == 204
    assert patch(c, call, 0, "again").status_code == 409  # already final
    other = post(c, call, "agent", "open", 1, final=False)
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    assert patch(c, call, 1, "open more").status_code == 409  # ended


def test_another_calls_token_is_403(tmp_path, monkeypatch):
    app, c, clk, a = live(tmp_path, monkeypatch)
    b = new(c, app)
    post(c, b, "agent", "hi", 0, final=False)
    n = len(feed(c))
    assert patch(c, b, 0, "hijack", headers=w(a)).status_code == 403
    assert len(feed(c)) == n and app.state.calls[b["call_id"]]["transcript"][0]["text"] == "hi"


def test_rate_limit_5_per_second_per_line_final_never_limited(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    for i in range(5):
        assert patch(c, call, 0, "a" * (i + 1)).status_code == 204
    n = len(feed(c))
    r = patch(c, call, 0, "a" * 9)
    assert r.status_code == 429 and r.headers["Retry-After"] == "1" and len(feed(c)) == n
    assert set(r.json()) == {"detail"}
    clk.t += 1.01
    assert patch(c, call, 0, "a" * 9).status_code == 204
    for _ in range(8):
        assert patch(c, call, 0, "a" * 9, final=True).status_code in (204, 409)  # never 429


def test_final_after_limit_still_goes_through(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    for i in range(6):
        patch(c, call, 0, "a" * (i + 1))
    assert patch(c, call, 0, "the end", final=True).status_code == 204


def test_updates_replace_each_other_but_not_the_first_event(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    post(c, call, "agent", "other", 1, final=False)
    for t in ("my card", "my card is", "my card is gone"):
        clk.t += 1
        patch(c, call, 0, t)
    patch(c, call, 1, "other line")
    items = feed(c)
    ups = [e for e in items if e["kind"] == "call.transcript_update"]
    assert [(e["data"]["seq"], e["data"]["text"]) for e in ups] == [(0, "my card is gone"), (1, "other line")]
    assert ups[0]["data"] == {"who": "caller", "seq": 0, "text": "my card is gone", "final": False, "channel": "voice"}
    assert len([e for e in items if e["kind"] == "call.transcript"]) == 2
    assert [e["seq"] for e in items] == sorted({e["seq"] for e in items})


def test_stale_cursor_after_supersede_skips_no_line(tmp_path):
    s = Store(str(tmp_path / "s.db"))
    row = lambda kind, data, **k: {"call_id": "c", "trace_id": None, "at": "t", "kind": kind, "data": data, **k}
    s.add_events([row("call.started", {})])
    s.add_events([row("call.transcript_update", {"who": "caller", "seq": 0, "text": "a", "final": False}, replaces="seq")])
    _, cursor, _ = s.events_after(0)  # consumer sits on the update row
    s.add_events([row("call.transcript_update", {"who": "caller", "seq": 0, "text": "ab", "final": False}, replaces="seq"),
                  row("call.transcript", {"who": "agent", "text": "x", "seq": 1, "final": True})])
    items, nxt, gap = s.events_after(cursor)  # the cursor's row is gone
    assert gap is False
    assert [(e["kind"], e["data"].get("text")) for e in items] == [("call.transcript_update", "ab"), ("call.transcript", "x")]
    assert s.events_after(nxt)[0] == []  # exactly once


def test_speaking_route_and_one_row_per_speaker(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    url = f"/calls/{call['call_id']}/speaking"
    before = app.state.calls[call["call_id"]]["transcript"]
    for who, on in (("caller", True), ("agent", True), ("caller", False)):
        assert c.post(url, json={"who": who, "on": on}, headers=w(call)).status_code == 204
    rows = [e for e in feed(c) if e["kind"] == "call.speaking"]
    assert [e["data"] for e in rows] == [{"who": "agent", "on": True}, {"who": "caller", "on": False}]
    assert app.state.calls[call["call_id"]]["transcript"] == before
    assert c.post(url, json={"who": "bot", "on": True}, headers=w(call)).status_code == 422
    assert c.post(url, json={"who": "agent", "on": True}, headers={"Authorization": "Bearer x"}).status_code == 403


def test_speaking_rate_limit_10_per_second_per_call(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    url = f"/calls/{call['call_id']}/speaking"
    codes = [c.post(url, json={"who": "agent", "on": i % 2 == 0}, headers=w(call)).status_code for i in range(11)]
    assert codes == [204] * 10 + [429]
    clk.t += 1.01
    assert c.post(url, json={"who": "agent", "on": True}, headers=w(call)).status_code == 204


def test_limiter_table_stays_bounded():
    from synapse.callstate.transcript_routes import Window
    w_ = Window(5, 1.0, max_tracked=50)
    for i in range(500):
        assert w_.admit(("c", i), now=i * 0.001) is True
    assert len(w_.hits) <= 50
    assert [w_.admit("k", 10.0) for _ in range(6)] == [True] * 5 + [False]
    assert w_.admit("k", 11.01) is True


def client(handler):
    return CallStateClient("c1", "tok", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(handler))


def test_client_transcript_returns_seq_including_zero_and_none_on_failure():
    seen = []

    def handler(r):
        seen.append((r.method, r.url.path, json.loads(r.content)))
        return httpx.Response(500 if len(seen) == 2 else 204)
    c = client(handler)
    got = [asyncio.run(c.transcript("caller", "a")), asyncio.run(c.transcript("caller", "b", final=False)),
           asyncio.run(c.transcript("caller", "c"))]
    assert got == [0, None, 2]
    assert seen[0][2] == {"who": "caller", "text": "a", "seq": 0, "final": True, "channel": "voice"}
    assert seen[1][2]["final"] is False
    c.origin = "chat"
    asyncio.run(c.transcript("caller", "d"))
    assert seen[-1][2]["channel"] == "chat"


def test_client_update_and_speaking_never_raise_and_do_not_retry():
    seen = []

    def handler(r):
        seen.append((r.method, r.url.path, json.loads(r.content)))
        if r.url.path.endswith("/speaking"):
            raise httpx.ConnectError("down")
        return httpx.Response(204 if len(seen) == 1 else 409)
    c = client(handler)
    assert asyncio.run(c.transcript_update(0, "hel")) is True
    assert seen[0] == ("PATCH", "/calls/c1/transcript/0", {"text": "hel", "final": False})
    assert asyncio.run(c.transcript_update(0, "hello", final=True)) is False and len(seen) == 2
    assert asyncio.run(c.speaking("agent", True)) is False and len(seen) == 3
    assert seen[2] == ("POST", "/calls/c1/speaking", {"who": "agent", "on": True})


@pytest.mark.slow  # 2,500 requests
def test_unauthenticated_flood_does_not_touch_a_real_calls_limits(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    url = f"/calls/{call['call_id']}/speaking"
    for i in range(3):
        assert patch(c, call, 0, "a" * (i + 1)).status_code == 204
    for i in range(5):
        assert c.post(url, json={"who": "agent", "on": True}, headers=w(call)).status_code == 204
    bad = {"Authorization": "Bearer nope"}
    for i in range(2500):  # more than the 2000-key Window bound, all unauthenticated
        assert c.patch(f"/calls/fake{i}/transcript/0", json={"text": "x", "final": False}, headers=bad).status_code in (403, 404)
        assert c.post(f"/calls/fake{i}/speaking", json={"who": "agent", "on": True}, headers=bad).status_code in (403, 404)
    assert [patch(c, call, 0, "a" * (4 + i)).status_code for i in range(3)] == [204, 204, 429]  # counters survived
    codes = [c.post(url, json={"who": "agent", "on": i % 2 == 0}, headers=w(call)).status_code for i in range(6)]
    assert codes == [204] * 5 + [429]


def test_a_pin_prefix_of_one_to_three_digits_is_never_stored_or_emitted_while_not_final(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    for i, text in enumerate(("my pin is 4", "my pin is 48", "my pin is 482", "my pin is four eight two")):
        assert post(c, call, "caller", text, 10 + i, final=False).status_code == 204  # the first row of a line is never superseded
        everything = raw_everything(app, c, call)
        for bad in ("is 4", "is 48", "482", "four eight"):
            assert bad not in everything
    assert post(c, call, "caller", "pin 4821", 20, final=False).status_code == 204
    assert patch(c, call, 20, "pin 482").status_code == 204
    assert "482" not in raw_everything(app, c, call)


def test_same_length_revisions_of_a_split_pin_cannot_be_joined(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    assert post(c, call, "caller", "my pin is 48", 1, final=False).status_code == 204
    clk.t += 1
    assert patch(c, call, 1, "my pin is 21").status_code == 204
    clk.t += 1
    assert patch(c, call, 1, "my pin is 21 thanks", final=True).status_code == 204
    everything = raw_everything(app, c, call)
    assert "is 48" not in everything and "4821" not in everything  # only the final text keeps digits (the house 4-digit rule)


def test_speaking_row_never_lands_after_the_call_ended(tmp_path, monkeypatch):
    app, c, clk, call = live(tmp_path, monkeypatch)
    ctx, real = app.state.ctx, app.state.ctx.worker_call

    def ends_right_after_auth(cid, auth):  # the race: the call ends between the auth read and the write
        got = real(cid, auth)
        c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
        return got
    object.__setattr__(ctx, "worker_call", ends_right_after_auth)  # Ctx is frozen
    r = c.post(f"/calls/{call['call_id']}/speaking", json={"who": "agent", "on": True}, headers=w(call))
    object.__setattr__(ctx, "worker_call", real)
    assert r.status_code == 409 and [e for e in feed(c) if e["kind"] == "call.speaking"] == []


def test_rotating_seq_is_limited_per_call_and_made_up_seqs_count(tmp_path, monkeypatch):  # mutation: keying by seq, or limiting after the 404, must fail
    app, c, clk, call = live(tmp_path, monkeypatch)
    assert [patch(c, call, 100 + i, "x").status_code for i in range(7)] == [404] * 5 + [429] * 2
    clk.t += 1.01
    codes = [patch(c, call, 200 + i, "x", final=True).status_code for i in range(25)]
    assert codes == [404] * 20 + [429] * 5  # final PATCHes to made-up seqs are bounded too

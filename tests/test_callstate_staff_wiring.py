"""The staff helpers wired into the real call-state app: call fields, events, Ctx, routes, policy (build group C)."""
import statedb
import json
import logging
import os
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app

ORIGIN = "http://127.0.0.1:8800"
STAFF = "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE"
TP_ID = "0af7651916cd43dd8448eb211c80319c"
TP = f"00-{TP_ID}-b7ad6b7169203331-01"


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def build(tmp_path, monkeypatch, staff=True, provider=None, **kw):
    if staff:
        f = tmp_path / "staff"
        f.write_text(STAFF + "\n")
        os.chmod(f, 0o600)
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    else:
        monkeypatch.delenv("STAFF_TOKEN_FILE", raising=False)
    clk = Clock()
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), clock=clk,
                     tracer_provider=provider, **kw)
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), clk


def new(c, app, **headers):
    call = c.post("/calls", headers=headers).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    assert c.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": "PA_first"}, headers=w(call)).status_code == 200
    return call


def w(call):
    return {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": "PA_first"}


# task 1: call fields

def test_a_new_call_has_the_staff_fields(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = app.state.calls[new(c, app)["call_id"]]
    assert call["transcript"] == [] and call["ended_reason"] is None and call["ended_at"] is None
    assert call["trace_id"] is None  # no tracer provider: no span


def test_trace_id_is_the_creation_requests_own_trace_whatever_traceparent_is_sent(tmp_path, monkeypatch, mem):
    provider, _ = mem
    app, c, _ = build(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=TP, Authorization="Bearer x")  # nothing authenticates a creation: the header is ignored
    got = app.state.calls[call["call_id"]]["trace_id"]
    assert len(got) == 32 and got != TP_ID
    stored = statedb.one("SELECT trace_id FROM calls", path=tmp_path / "state.db")[0]
    assert stored == got


@pytest.mark.parametrize("how,reason", [("keypad", "hangup"), ("worker_end", "closed"), ("closed", "closed")])
def test_each_ending_path_sets_ended_reason_and_time(tmp_path, monkeypatch, how, reason):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    cid = call["call_id"]
    if how == "keypad":
        assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    elif how == "worker_end":
        assert c.post(f"/calls/{cid}/end", headers=w(call)).status_code == 200
    else:
        assert c.post(f"/calls/{cid}/closed", headers=w(call)).status_code == 200
    got = app.state.calls[cid]
    assert got["state"] == "ended" and got["ended_reason"] == reason and got["ended_at"] > 0


def test_a_lapsed_call_ends_as_expired(tmp_path, monkeypatch):
    app, c, clk = build(tmp_path, monkeypatch)
    cid = new(c, app)["call_id"]
    clk.t += 100_000  # past the room token's life with nobody joined
    c.post("/calls")  # reap runs on the next call
    assert app.state.calls[cid]["ended_reason"] == "expired"


# task 2: events written inside mutate

def events(app):
    return app.state.store.events_after(0, 1000)[0]


def flow_app(tmp_path, monkeypatch, **kw):
    from flow_registry_fixtures import v002_flows
    return build(tmp_path, monkeypatch, flows_root=v002_flows(tmp_path), **kw)


def go_lost_card(c, call):
    # the specialist's tier gate wants a keypad-verified caller
    assert c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"},
                  headers={"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    assert c.post(f"/calls/{call['call_id']}/handoff", json={"to": "lost_card"}, headers=w(call)).status_code == 200
    assert c.post(f"/calls/{call['call_id']}/joined", json={"agent": "lost_card"}, headers=w(call)).status_code == 200


def test_events_for_start_a_move_and_the_end(tmp_path, monkeypatch, mem):
    provider, _ = mem
    app, c, _ = flow_app(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=TP, Authorization="Bearer x")
    tid = app.state.calls[call["call_id"]]["trace_id"]  # the creation request mints it: a header cannot choose it
    go_lost_card(c, call)
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    rows = events(app)
    assert [r["kind"] for r in rows] == ["call.started", "call.step", "call.ended"]
    assert rows[0]["data"].keys() == {"channel", "line", "flow", "version"}
    assert rows[1]["data"]["event"] == "handoff_lost_card" and rows[1]["data"]["step"]
    assert rows[2]["data"] == {"reason": "hangup", "channel": "voice"}
    assert {r["call_id"] for r in rows} == {call["call_id"]} and {r["trace_id"] for r in rows} == {tid}
    assert all(r["at"].endswith("Z") and len(r["at"]) == 20 for r in rows)  # RFC 3339 UTC, seconds


def test_a_rolled_back_mutate_writes_no_events(tmp_path, monkeypatch):
    app, c, _ = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    before = len(events(app))
    real = app.state.store.save_call

    def save_then_fail(call_, *a):
        real(call_, *a)
        raise sqlite3.OperationalError("disk")
    app.state.store.save_call = save_then_fail
    assert c.post(f"/calls/{call['call_id']}/closed", headers=w(call)).status_code == 503
    app.state.store.save_call = real
    assert len(events(app)) == before and app.state.calls[call["call_id"]]["state"] != "ended"


# task 3: the staff routes on the real Ctx

H = {"X-Staff-Token": STAFF}


def test_the_staff_routes_are_served_by_the_real_app(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    cid = new(c, app)["call_id"]
    r = c.get("/staff/calls", headers=H)
    assert r.status_code == 200 and [i["id"] for i in r.json()["items"]] == [cid]
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["state"] == "live"
    assert c.get("/staff/calls/" + "0" * 32, headers=H).status_code == 404
    assert c.get("/staff/events?after=0", headers=H).json()["items"][0]["kind"] == "call.started"


def test_bank_counts_are_integers_behind_the_staff_token(tmp_path, monkeypatch):
    app, _, _ = build(tmp_path, monkeypatch)
    c = peer_client(app, "e2e")  # stack.sh seed's identity
    r = c.get("/staff/bank/counts", headers=H)
    assert r.status_code == 200 and r.json() == {"customers": 2, "cards": 3}  # _insert_seed
    assert c.get("/staff/bank/counts").status_code == 403
    assert c.get("/staff/bank/counts", headers={"X-Staff-Token": "wrong"}).status_code == 403
    assert peer_client(app, "console").get("/staff/bank/counts", headers=H).status_code == 403  # the console has no use for it
    assert not any(x in r.text for x in ("C1001", "CARD-", "4821", "1111"))


def test_bank_counts_with_no_peer_is_served_to_seed_over_plain_http(tmp_path, monkeypatch):
    _, c, _ = build(tmp_path, monkeypatch)  # lenient guard, no certificate: what the compose stack runs today
    assert c.get("/staff/bank/counts", headers=H).json() == {"customers": 2, "cards": 3}
    assert c.get("/staff/bank/counts").status_code == 403


def test_bank_counts_without_a_staff_token_file_is_503(tmp_path, monkeypatch):
    app, _, _ = build(tmp_path, monkeypatch, staff=False)
    assert peer_client(app, "e2e").get("/staff/bank/counts", headers=H).status_code == 503


def test_the_transcript_route_is_served_and_its_lines_become_events(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    r = c.post(f"/calls/{call['call_id']}/transcript", json={"who": "caller", "text": "hello, I lost my card", "seq": 0},
               headers=w(call))
    assert r.status_code == 204
    kinds = [(e["kind"], e["data"]) for e in events(app)]
    assert kinds[-1] == ("call.transcript", {"who": "caller", "text": "hello, I lost my card", "seq": 0, "final": True, "channel": "voice"})


def test_staff_routes_without_a_token_file_are_503_and_the_rest_works(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch, staff=False)
    call = new(c, app)
    assert {c.get(p, headers=H).status_code for p in ("/staff/calls", "/staff/calls/x", "/staff/events")} == {503}
    assert c.post(f"/calls/{call['call_id']}/closed", headers=w(call)).status_code == 200


def test_a_file_made_after_the_app_is_built_changes_nothing(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch, staff=False)
    (tmp_path / "late").write_text(STAFF)
    os.chmod(tmp_path / "late", 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(tmp_path / "late"))
    assert c.get("/staff/calls", headers=H).status_code == 503


def test_a_hundred_wrong_tokens_are_403_and_fold_into_few_audit_rows(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    codes = {c.get("/staff/calls", headers={"X-Staff-Token": f"wrong-{i}"}).status_code for i in range(100)}
    assert codes == {403}
    rows = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    staff = [r for r in rows if r["action"] == "staff"]
    assert 1 <= len(staff) <= 3 and staff[0]["outcome"] == "refused" and staff[0]["reason"] == "forbidden"


def test_worker_and_keypad_tokens_are_refused_on_staff_routes(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    for tok in (call["worker_token"], call["keypad_token"], ""):
        assert c.get("/staff/calls", headers={"X-Staff-Token": tok}).status_code == 403
    assert c.get("/staff/calls", headers=w(call)).status_code == 403


def test_a_due_flow_expires_before_the_staff_detail_reads_it(tmp_path, monkeypatch):
    app, c, clk = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    go_lost_card(c, call)
    assert c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["step"] == "lost_card"
    clk.t += 10_000
    got = c.get(f"/staff/calls/{call['call_id']}", headers=H).json()
    assert got["step"] == "bye" and got["path"][-1]["event"] == "timeout"
    assert events(app)[-1]["kind"] == "call.step" and events(app)[-1]["data"]["event"] == "timeout"


def test_start_up_warns_once_when_staff_routes_run_without_tls(tmp_path, monkeypatch, caplog):
    for k in ("TLS_SERVER_DIR", "TLS_CLIENT_DIR"):
        monkeypatch.delenv(k, raising=False)
    with caplog.at_level(logging.WARNING):
        build(tmp_path, monkeypatch)
    warn = [r for r in caplog.records if "without TLS" in r.getMessage()]
    assert len(warn) == 1 and STAFF not in warn[0].getMessage()
    caplog.clear()
    monkeypatch.setenv("TLS_CLIENT_DIR", str(tmp_path))
    with caplog.at_level(logging.WARNING):
        build(tmp_path, monkeypatch)
    assert not [r for r in caplog.records if "without TLS" in r.getMessage()]


# task 4: the mTLS route policy on the real app

def peer_client(app, peer):
    """The real app behind the real PolicyMiddleware and the CALLSTATE table, as a connection from `peer` (None: no certificate)."""
    from synapse.tls.asgi import PolicyMiddleware
    from synapse.tls.policies import CALLSTATE
    guarded = PolicyMiddleware(app, CALLSTATE)

    async def asgi(scope, receive, send):
        if scope["type"] == "http":
            scope["state"] = {"peer": peer}
        await guarded(scope, receive, send)
    return TestClient(asgi, base_url=ORIGIN, headers={"Origin": ORIGIN})


@pytest.mark.parametrize("peer", ["agent", "ops", "memory", "knowledge", "browser", None])
def test_another_identity_is_refused_on_staff_routes_even_with_the_staff_token(tmp_path, monkeypatch, peer):
    app, _, _ = build(tmp_path, monkeypatch)
    pc = peer_client(app, peer)
    for path in ("/staff/calls", "/staff/calls/x", "/staff/events?after=0"):
        r = pc.get(path, headers=H)
        assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}


def test_the_console_identity_reaches_the_staff_routes_and_still_needs_the_token(tmp_path, monkeypatch):
    app, _, _ = build(tmp_path, monkeypatch)
    pc = peer_client(app, "console")
    assert pc.get("/staff/calls", headers=H).status_code == 200
    assert pc.get("/staff/calls").status_code == 403 and pc.get("/staff/calls").json() == {"detail": "forbidden"}
    assert peer_client(app, "console").post("/calls").status_code == 403  # the console is not a browser


def test_only_the_agent_posts_transcript_lines(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    body = {"who": "caller", "text": "hi", "seq": 0}
    assert peer_client(app, "console").post(f"/calls/{call['call_id']}/transcript", json=body, headers=w(call)).status_code == 403
    assert peer_client(app, "agent").post(f"/calls/{call['call_id']}/transcript", json=body, headers={**w(call), "X-Synapse-Agent": "front_door"}).status_code == 204


# task 5: the whole thing, real app and real Ctx

ORDINARY = "hello, I lost my card"
SPOKEN = [ORDINARY, "card 4111.1111.1111.1111", "4111  1111  1111  1111", "card4111111111111111", "1234567890123456789012",
          "pin is 4 8 2 1", "pin 48 21", "4821", "card ending 1111", "my pin is four eight two one"]


def test_a_call_from_start_to_hangup_through_the_staff_routes(tmp_path, monkeypatch, mem, caplog):
    provider, _ = mem
    app, c, _ = flow_app(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=TP, Authorization="Bearer x")
    tid = app.state.calls[call["call_id"]]["trace_id"]  # the creation request mints it: a header cannot choose it
    cid, worker, keypad = call["call_id"], call["worker_token"], call["keypad_token"]
    go_lost_card(c, call)
    with caplog.at_level(logging.DEBUG):
        lines = SPOKEN + [f"token {worker}", f"keypad {keypad}"]
        for seq, text in enumerate(lines):
            assert c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": text, "seq": seq}, headers=w(call)).status_code == 204
        live = c.get("/staff/calls?state=live", headers=H).json()["items"]
        assert [i["id"] for i in live] == [cid] and live[0]["trace_id"] == tid and live[0]["step"] == "lost_card"
        detail = c.get(f"/staff/calls/{cid}", headers=H).json()
        assert detail["trace_id"] == tid and detail["ended_reason"] is None
        assert len(detail["transcript"]) == len(lines) and detail["transcript"][0]["text"] == ORDINARY
        assert c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": keypad}).status_code == 200
        ended = c.get(f"/staff/calls/{cid}", headers=H).json()
        feed = c.get("/staff/events?after=0&limit=500", headers=H).json()
        assert c.get("/staff/calls?state=ended", headers=H).json()["items"][0]["trace_id"] == tid
    assert ended["state"] == "ended" and ended["ended_reason"] == "hangup" and ended["trace_id"] == tid
    kinds = [e["kind"] for e in feed["items"]]
    assert kinds == ["call.started", "call.step"] + ["call.transcript"] * len(lines) + ["call.ended"]
    assert {e["trace_id"] for e in feed["items"]} == {tid} and {e["id"] for e in feed["items"]} == {cid}
    assert feed["items"][-1]["data"] == {"reason": "hangup", "channel": "voice"} and feed["next"] == feed["items"][-1]["seq"]
    # every spoken line arrived masked in the detail and in the feed; ordinary text unchanged
    texts = [t["text"] for t in ended["transcript"]]
    assert [e["data"]["text"] for e in feed["items"] if e["kind"] == "call.transcript"] == texts
    assert texts[0] == ORDINARY and not any(ch.isdigit() for t in texts[1:] for ch in t), texts
    everything = json.dumps([ended, feed, live]) + (tmp_path / "audit.jsonl").read_text() + caplog.text
    text = re.sub(r"[0-9a-f]{16,}", "", everything)  # random call and trace ids may hold any digits (as short_secret_text)
    for planted in ("4821", "4111", "1111", "48 21", "4 8 2 1", "four eight two one", "123456789012"):
        assert planted not in text, planted
    for planted in (worker, keypad, STAFF):  # whole tokens: searched in the raw text
        assert planted not in everything, planted
    assert worker not in json.dumps(c.get("/staff/calls", headers=H).json())


def test_an_untraced_call_has_a_null_trace_id_everywhere(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    cid = new(c, app)["call_id"]
    assert c.get("/staff/calls", headers=H).json()["items"][0]["trace_id"] is None
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["trace_id"] is None
    assert c.get("/staff/events?after=0", headers=H).json()["items"][0]["trace_id"] is None


@pytest.mark.parametrize("how,reason", [("keypad", "hangup"), ("worker_end", "closed"), ("closed", "closed"), ("expired", "expired")])
def test_staff_detail_shows_each_ending_reason(tmp_path, monkeypatch, how, reason):
    app, c, clk = build(tmp_path, monkeypatch)
    call = new(c, app)
    cid = call["call_id"]
    if how == "keypad":
        c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    elif how == "worker_end":
        c.post(f"/calls/{cid}/end", headers=w(call))
    elif how == "closed":
        c.post(f"/calls/{cid}/closed", headers=w(call))
    else:
        clk.t += 100_000
        c.post("/calls")
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["ended_reason"] == reason
    assert events(app)[-1 if how != "expired" else -2]["data"] == {"reason": reason, "channel": "voice"}


# only safe values are stored where the staff routes return them unmasked

def test_finish_refuses_a_reason_outside_the_closed_enum(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    cid = new(c, app)["call_id"]
    for bad in ("PIN 4821", "", None, "Hangup"):
        with pytest.raises(ValueError):
            app.state.finish(app.state.calls[cid], "end", bad)
    got = app.state.calls[cid]
    assert got["state"] != "ended" and got["ended_reason"] is None


@pytest.mark.parametrize("hostile", ["PIN-4821-card-4111111111111111", "00-" + "G" * 32 + "-b7ad6b7169203331-01",
                                     "00-" + "0" * 32 + "-b7ad6b7169203331-01", TP + "<script>"])
def test_a_hostile_traceparent_never_reaches_the_staff_responses(tmp_path, monkeypatch, mem, hostile):
    import re
    provider, _ = mem
    app, c, _ = build(tmp_path, monkeypatch, provider=provider)
    call = new(c, app, traceparent=hostile, Authorization="Bearer x")
    cid = call["call_id"]
    tid = app.state.calls[cid]["trace_id"]
    assert tid is None or re.fullmatch(r"[0-9a-f]{32}", tid)
    seen = json.dumps([c.get("/staff/calls", headers=H).json(), c.get(f"/staff/calls/{cid}", headers=H).json(),
                       c.get("/staff/events?after=0", headers=H).json()])
    for bit in ("<script", "PIN-", "GGGG", "card-4111"):
        assert bit not in seen


# ended calls survive a restart on the staff surface

def roomy():
    from synapse.callstate.limits import InMemoryCallLimiter
    return InMemoryCallLimiter(10_000, 60.0, 10_000, 1800.0, 100, 10_000)


def test_the_ended_row_holds_the_reason_and_time(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    c.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    row = statedb.one("SELECT ended_reason, ended_at FROM calls", path=tmp_path / "state.db")
    assert row[0] == "hangup" and row[1] == app.state.calls[call["call_id"]]["ended_at"] > 0


def test_an_ended_call_is_still_on_the_staff_surface_after_a_restart(tmp_path, monkeypatch, mem):
    provider, _ = mem
    app, c, _ = flow_app(tmp_path, monkeypatch, provider=provider, limiter=roomy())
    call = new(c, app, traceparent=TP, Authorization="Bearer x")
    tid = app.state.calls[call["call_id"]]["trace_id"]  # the creation request mints it: a header cannot choose it
    cid, live = call["call_id"], new(c, app)
    c.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "my pin is 4821", "seq": 0}, headers=w(call))
    assert c.get(f"/staff/calls/{cid}", headers=H).json()["ended_at"] is None
    c.post(f"/calls/{cid}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    listed, detail = c.get("/staff/calls?state=ended", headers=H).json(), c.get(f"/staff/calls/{cid}", headers=H).json()
    assert detail["ended_at"] and detail["ended_reason"] == "hangup"

    app2, c2, _ = flow_app(tmp_path, monkeypatch, provider=provider, limiter=roomy())  # a restart on the same store file
    assert cid not in app2.state.calls
    assert c2.get("/staff/calls?state=ended", headers=H).json() == listed
    after = c2.get(f"/staff/calls/{cid}", headers=H).json()
    assert after == detail and after["trace_id"] == tid
    assert after["transcript"] and "4821" not in json.dumps(after)
    assert [i["id"] for i in c2.get("/staff/calls?state=live", headers=H).json()["items"]] == [live["call_id"]]
    assert c2.get(f"/staff/calls/{live['call_id']}", headers=H).json()["state"] == "live"
    # today's behaviour for a worker talking to an ended call after a restart: the call is not in the cache, so 404
    assert c2.post(f"/calls/{cid}/transcript", json={"who": "caller", "text": "hi", "seq": 1}, headers=w(call)).status_code == 404


def test_only_the_200_most_recent_ended_calls_are_listed_after_a_restart(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch, limiter=roomy())
    ids = []
    for i in range(201):
        call = new(c, app)
        ids.append(call["call_id"])
        app.state.finish(app.state.calls[call["call_id"]], "end", "hangup")
        app.state.calls[call["call_id"]]["ended_at"] = 1000.0 + i  # distinct, increasing
        with app.state.lock, app.state.store.tx():
            app.state.store.save_call(app.state.calls[call["call_id"]], app.state.vers[call["call_id"]])
    app2, _, _ = build(tmp_path, monkeypatch)
    got = {x["id"] for x in app2.state.ctx.fresh_all()}
    assert got == set(ids[1:])


# the feed masks on read, like the detail

def test_the_feed_masks_stored_transcript_text_on_read(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    row = lambda text, kind="call.transcript": {"call_id": "c1", "trace_id": None, "at": "2026-01-01T00:00:00Z",
                                                "kind": kind, "data": {"who": "caller", "text": text}}
    app.state.store.add_events([row("my pin is 4821 and card 4111111111111111"), row("hello there"),
                                row(f"token {STAFF} end")])
    items = c.get("/staff/events?after=0", headers=H).json()["items"]
    texts = [i["data"]["text"] for i in items]
    assert texts[1] == "hello there"
    assert not any(ch.isdigit() for ch in texts[0]) and STAFF not in texts[2]


def test_the_ended_reason_sets_are_the_one_vocabulary():
    from synapse.callstate import app as app_mod, store
    assert app_mod.ENDED_REASONS == set(store.END_REASONS) == {
        "hangup", "caller_left", "goodbye", "lapse", "turn_limit", "no_colleague", "flow_end", "agent_fault", "observer_end",
        "staff_end", "closed", "expired"}


def test_every_audit_row_of_a_call_carries_its_trace_id_and_an_untraced_call_has_null(tmp_path, monkeypatch, mem):
    provider, _ = mem
    out, tids = {}, {}
    for name, prov, hdrs in (("traced", provider, {"traceparent": TP, "Authorization": "Bearer x"}), ("plain", None, {})):
        d = tmp_path / name
        d.mkdir()
        app, c, _ = flow_app(d, monkeypatch, provider=prov)
        call = new(c, app, **hdrs)
        tids[name] = app.state.calls[call["call_id"]]["trace_id"]
        go_lost_card(c, call)
        assert c.post(f"/calls/{call['call_id']}/flow/hold", json={"reason": "hold_limit"}, headers=w(call)).status_code == 204
        rows = [json.loads(x) for x in (d / "audit.jsonl").read_text().splitlines() if call["call_id"] in x]
        out[name] = (c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["trace_id"], rows)
    detail, rows = out["traced"]
    assert detail == tids["traced"] != TP_ID and {r["trace_id"] for r in rows} == {detail}
    assert {r["action"] for r in rows} >= {"flow", "handoff", "joined"} and any(r["outcome"] == "hold" for r in rows)
    assert out["plain"][0] is None and {r["trace_id"] for r in out["plain"][1]} == {None}


def test_the_live_list_ends_an_idle_chat_on_a_quiet_stack(tmp_path, monkeypatch):
    """The idle end ran only on a write (a new call, a message): on a quiet stack a dead chat stayed on the live list, which
    the wall and the demos' 'no live call' preflight read. Reading the list ends it, like the lazy flow expiry."""
    app, c, clk = build(tmp_path, monkeypatch)
    cid = c.post("/calls", json={"channel": "chat"}).json()["call_id"]
    assert [i["id"] for i in c.get("/staff/calls", headers=H).json()["items"]] == [cid]
    clk.t += 601
    assert c.get("/staff/calls", headers=H).json()["items"] == []


def test_the_staff_record_shows_the_readback_playing_then_heard(tmp_path, monkeypatch):
    app, c, _ = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    cid = call["call_id"]
    go_lost_card(c, call)
    readback = lambda: c.get(f"/staff/calls/{cid}", headers=H).json()["readback"]  # noqa: E731
    assert readback() is None  # an agent step
    step = c.post(f"/calls/{cid}/action/request_freeze?flow=true", json={"card": "card-1"}, headers=w(call)).json()["flow"]["step"]
    assert readback() is None  # on the confirm step, the read-back not yet playing
    assert c.post(f"/calls/{cid}/flow/entered", json={"step": step, "started": True}, headers=w(call)).status_code == 200
    assert readback() == "playing" and c.get("/staff/calls", headers=H).json()["items"][0]["readback"] == "playing"
    assert c.post(f"/calls/{cid}/flow/entered", json={"step": step}, headers=w(call)).status_code == 200
    assert readback() == "heard"


@pytest.mark.parametrize("mode", ["waiting", "passive"])
def test_a_step_timeout_waits_while_a_person_is_queued_or_live_and_runs_fresh_after(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app, c, clk = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    go_lost_card(c, call)
    now = lambda: c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["step"]
    monkeypatch.setattr(app.state.escalation, "mode", lambda cid: mode)
    clk.t += 10_000
    assert now() == "lost_card"  # past the step's window, but a person has the call
    clk.t += 10_000
    assert now() == "lost_card"
    monkeypatch.setattr(app.state.escalation, "mode", lambda cid: "active")  # the escalation is over
    assert now() == "lost_card"  # the window began again on return
    clk.t += 10_000
    assert now() == "bye"


def test_the_hold_cap_lets_a_stuck_escalation_expire(tmp_path, monkeypatch):
    import synapse.callstate.app as cs
    monkeypatch.setattr(cs, "ESCALATION_HOLD_S", 0.0)
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    app, c, clk = flow_app(tmp_path, monkeypatch)
    call = new(c, app)
    go_lost_card(c, call)
    monkeypatch.setattr(app.state.escalation, "mode", lambda cid: "waiting")
    clk.t += 10_000
    assert c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["step"] == "bye"

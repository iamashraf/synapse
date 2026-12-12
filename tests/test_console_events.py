"""The event hub and GET /api/events (SSE): ring, resume, reset, queues, streams per session, role filter, acceptance."""
import asyncio
import json
import logging
import threading
import time
from contextlib import contextmanager
from unittest import mock

import pytest

from console_fixtures import CALL, PLANTED, TRACE, calls_env
from test_console_masking import SPOKEN, leaked
from synapse.console import calls_api, events
from synapse.console.errors import ApiError

NAME = "lost_card_line"


def poll(env):
    asyncio.run(env.app.state.hub.poll_once())


def kinds(env):
    return [e.kind for e in env.app.state.hub.ring]


def sse(env, c, path="/api/events", after=0.4, kill=None, **kw):
    """Read a whole stream. It stays open until the session ends, so end it `after` seconds in."""
    kill = kill or (lambda: env.app.state.ctx.sessions.destroy_user(c.id))
    t = threading.Timer(after, kill)
    t.start()
    try:
        return c.get(path, **kw)
    finally:
        t.cancel()
        t.join()


@contextmanager
def first_pass_done(passes=2):
    """Yields an Event set when a stream's loop starts its `passes`-th pass. The second pass starts after the first has
    drained and sent everything queued at the start (a stream rechecks the session before each pass), so ending it
    then loses no frame. Passes come one per tick when idle, so `passes` also bounds the time from below."""
    seen, done, real = [], threading.Event(), calls_api.signed_in

    def counted(*a):
        seen.append(1)
        if len(seen) >= passes:
            done.set()
        return real(*a)
    with mock.patch.object(calls_api, "signed_in", counted):
        yield done


def parse(text):
    out = []
    for block in text.split("\n\n"):
        f = dict(line.split(": ", 1) for line in block.split("\n") if ": " in line and not line.startswith(": "))
        if "event" in f:
            out.append({"id": int(f["id"]) if "id" in f else None, "event": f["event"], "data": json.loads(f["data"])})
    return out



def test_ids_increase_and_the_ring_evicts_the_oldest(tmp_path):
    env = calls_env(tmp_path, ring_size=3)
    hub = env.app.state.hub
    ids = [hub.publish("flow.published", {"flow": "f", "version": "v001", "sha256": "0" * 64}) for _ in range(5)]
    assert ids == [1, 2, 3, 4, 5] and [e.id for e in hub.ring] == [3, 4, 5]


def test_since_resumes_or_asks_for_a_reset(tmp_path):
    env = calls_env(tmp_path, ring_size=3)
    hub = env.app.state.hub
    assert hub.since(None) == ([], False)
    for _ in range(5):
        hub.publish("line.bound", {"line": "main", "flow": "f", "version": "v001"})
    assert [e.id for e in hub.since(3)[0]] == [4, 5] and hub.since(5) == ([], False)
    assert hub.since(2)[0] == [e for e in hub.ring] and hub.since(2)[1] is False
    assert hub.since(1) == ([], True)
    assert hub.since(99) == ([], True)


def test_polling_relays_call_state_in_order_with_exact_shapes(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.scenario(CALL)
    poll(env)
    hub = env.app.state.hub
    assert kinds(env) == ["call.started", "call.step", "call.step", "call.transcript", "call.ended"]
    assert [e.id for e in hub.ring] == [1, 2, 3, 4, 5]
    started, step, _, say, end = (e.data for e in hub.ring)
    assert started["id"] == CALL and started["step"] == "block" and started["trace_id"] == TRACE and "can" not in started
    assert step == {"id": CALL, "step": "verify", "event": "caller_ready", "at": step["at"]}
    assert set(say) == {"id", "at", "who", "text", "flag", "seq", "final", "channel", "seg", "truncated", "sources", "person"} and say["flag"] is None
    assert (say["seq"], say["final"], say["channel"]) == (None, None, None)
    assert end == {"id": CALL, "at": end["at"], "reason": "hangup"}


def test_call_started_is_still_emitted_when_the_detail_fetch_fails(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.fail_get = True
    poll(env)
    d = env.app.state.hub.ring[0].data
    assert d["id"] == CALL and d["line"] == "main" and d["flow"] == NAME and d["step"] is None and d["agent"] is None


def test_a_gap_appends_a_reset(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    poll(env)
    env.cs.gap_before = 10 ** 6
    poll(env)
    assert kinds(env) == ["call.started", "reset"]


def test_the_poller_survives_garbage_and_backs_off(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    hub = env.app.state.hub
    poll(env)
    env.cs.garbage = True
    for _ in range(12):
        poll(env)
    assert hub.backoff == 10.0 and kinds(env) == ["reset"] and hub.cause == "down"
    env.cs.garbage = False
    assert sum('"event": "poll_failed"' in r.message for r in caplog.records) >= 1
    env.cs.garbage = False
    env.cs.start(CALL)
    poll(env)
    assert hub.backoff == 0 and hub.cause is None and kinds(env) == ["reset", "reset", "call.started"]


def test_a_malformed_event_is_skipped_not_fatal(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.events_log.append({"seq": 99, "kind": "call.step", "id": "NOT HEX", "trace_id": None, "at": "x", "data": {}})
    env.cs.seq = 99
    poll(env)
    assert kinds(env) == ["call.started"]


def test_an_escalation_event_is_relayed_with_ids_and_enums_only(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.seq += 1
    env.cs.events_log.append({"seq": env.cs.seq, "kind": "escalation", "id": CALL, "trace_id": None, "at": "2026-11-16T19:47:49Z",
        "data": {"eid": "0123456789ab", "call_id": CALL, "qid": "cards", "state": "queued", "priority": "normal",
                 "trigger": "caller_request", "offered_to": "u-1", "owner": None, "queued_at": 1.0}})
    poll(env)
    assert kinds(env) == ["call.started", "escalation"]
    assert env.app.state.hub.ring[-1].data == {"id": CALL, "at": "2026-11-16T19:47:49Z", "qid": "cards",
                                               "state": "queued", "priority": "normal", "trigger": "caller_request"}


def test_flow_and_line_events_from_the_routes_feed_the_same_ring(tmp_path):
    env = calls_env(tmp_path, "candidate")
    sha = env.admin.get(f"/api/flows/{NAME}/versions/v001").json()["sha256"]
    assert env.admin.post(f"/api/flows/{NAME}/versions/v001/publish", json={"sha256": sha}, headers=env.admin.h).status_code == 200
    e = env.app.state.hub.ring[0]
    assert (e.kind, e.data) == ("flow.published", {"flow": NAME, "version": "v001", "sha256": sha})
    assert env.events and env.events[0][0] == "flow.published"


def test_poller_starts_and_stops_with_the_app_and_leaks_no_thread(tmp_path):
    from fastapi.testclient import TestClient
    env = calls_env(tmp_path)
    before = threading.active_count()
    with TestClient(env.app):
        env.cs.requests.clear()
        time.sleep(0.2)
        assert env.cs.requests
    n = len(env.cs.requests)
    time.sleep(0.15)
    assert len(env.cs.requests) == n and env.app.state.hub.task is None
    assert threading.active_count() <= before


def test_stream_accounting_allows_three_per_session(tmp_path):
    hub = calls_env(tmp_path).app.state.hub
    for _ in range(3):
        hub.acquire("s1")
    with pytest.raises(ApiError) as e:
        hub.acquire("s1")
    assert e.value.status == 429 and e.value.code == "too_many_streams"
    hub.acquire("s2")
    hub.release("s1")
    hub.acquire("s1")


def test_a_full_queue_becomes_a_reset_and_closes():
    s = events.Subscriber(size=2)
    for i in range(3):
        s.put(i, "call.step", {})
    assert s.closed and [f.kind for f in s.drain()] == ["reset"]


def test_the_role_filter_fails_closed():
    from synapse.console.users import User
    sup, agent = User(1, "s", "supervisor"), User(2, "a", "agent")
    step = {"id": CALL, "step": "x", "event": "y", "at": "t"}
    assert events.visible(sup, "call.step", step) and events.visible(sup, "flow.published", {}) and events.visible(agent, "reset", {})
    assert not events.visible(agent, "call.step", step)
    assert not events.visible(agent, "call.step", {**step, "owner_id": 3})
    assert events.visible(agent, "call.step", {**step, "owner_id": 2})
    assert not events.visible(agent, "flow.published", {}) and not events.visible(sup, "unknown.kind", {})


def test_a_cut_event_is_visible_to_a_supervisor_not_to_an_agent_without_an_owner():
    from synapse.console.users import User
    sup, agent = User(1, "s", "supervisor"), User(2, "a", "agent")
    cut = {"id": CALL, "at": "t", "who": "person", "seq": 1}
    assert events.visible(sup, "call.transcript_cut", cut)
    assert not events.visible(agent, "call.transcript_cut", cut)
    assert not events.visible(agent, "call.transcript_cut", {**cut, "owner_id": 3})
    assert events.visible(agent, "call.transcript_cut", {**cut, "owner_id": 2})


def test_a_cut_event_replays_to_a_supervisor_and_never_to_an_agent(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.emit("call.transcript_cut", CALL, who="person", seq=4)
    poll(env)
    assert kinds(env) == ["call.started", "call.transcript_cut"]
    assert [g["event"] for g in parse(sse(env, env.sup, "/api/events?last_event_id=0").text)] == ["call.started", "call.transcript_cut"]
    assert parse(sse(env, env.agent, "/api/events?last_event_id=0").text) == []



def test_acceptance_a_whole_call_over_one_stream_masked(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    poll(env)
    threading.Timer(0.15, env.cs.scenario).start()
    from fastapi.testclient import TestClient
    with TestClient(env.app):
        r = sse(env, env.sup, after=0.6)
    assert r.status_code == 200
    got = parse(r.text)
    assert [g["event"] for g in got] == ["call.started", "call.step", "call.step", "call.transcript", "call.ended"]
    ids = [g["id"] for g in got]
    assert ids == sorted(ids) and len(set(ids)) == 5
    assert got[0]["data"]["can"] == ["calls.watch"] and got[0]["data"]["id"] == CALL
    assert got[3]["data"]["text"].count("[number withheld]") >= 2 and got[4]["data"]["reason"] == "hangup"
    detail, listing = env.sup.get(f"/api/calls/{CALL}").text, env.sup.get("/api/calls?state=all").text
    for text in (r.text, detail, listing, caplog.text, json.dumps(env.audit.rows)):
        for bad in PLANTED:
            assert bad not in text, bad
    assert any(CALL in rec.message and "hub_emit" in rec.message for rec in caplog.records)


def test_headers_retry_first_and_pings(tmp_path):
    env = calls_env(tmp_path)
    with first_pass_done(passes=20) as done:  # 20 idle passes are at least 1 s: ten ping intervals
        r = sse(env, env.sup, after=0, kill=lambda: (done.wait(30), env.app.state.ctx.sessions.destroy_user(env.sup.id)))
    assert r.headers["content-type"].startswith("text/event-stream") and r.headers["cache-control"] == "no-store"
    assert r.headers["x-accel-buffering"] == "no" and r.text.startswith("retry: 2000\n\n")
    assert r.text.count(": ping") >= 2


def seeded(tmp_path, **kw):
    env = calls_env(tmp_path, **kw)
    poll(env)
    env.cs.scenario(CALL)
    poll(env)
    return env


def test_resume_by_header_and_by_query_and_nothing_replays_without_an_id(tmp_path):
    env = seeded(tmp_path)

    def read(c, *a, **kw):
        with first_pass_done() as done:
            return parse(sse(env, c, *a, after=0, kill=lambda: (done.wait(30), env.app.state.ctx.sessions.destroy_user(c.id)), **kw).text)
    by_header = read(env.session("sam"), headers={"Last-Event-ID": "3"})
    by_query = read(env.session("sam"), "/api/events?last_event_id=3")
    assert [g["id"] for g in by_header] == [g["id"] for g in by_query] == [4, 5]
    assert read(env.session("sam")) == []


@pytest.mark.parametrize("last", ["99", "abc", "-1"])
def test_an_id_ahead_or_unreadable_gets_one_reset(tmp_path, last):
    env = seeded(tmp_path)
    got = parse(sse(env, env.sup, f"/api/events?last_event_id={last}").text)
    assert [g["event"] for g in got] == ["reset"] and got[0]["data"] == {}


def test_an_id_older_than_the_ring_gets_one_reset(tmp_path):
    env = seeded(tmp_path, ring_size=2)
    got = parse(sse(env, env.sup, headers={"Last-Event-ID": "1"}).text)
    assert [g["event"] for g in got] == ["reset"]


def test_a_replay_larger_than_the_queue_resets_and_closes(tmp_path):
    env = seeded(tmp_path, queue_size=2)
    t0 = time.time()
    r = env.sup.get("/api/events?last_event_id=0")
    assert [g["event"] for g in parse(r.text)] == ["reset"] and time.time() - t0 < 1.5


def test_a_fourth_stream_is_429(tmp_path):
    env = calls_env(tmp_path)
    hub = env.app.state.hub
    sid = env.sup.cookies.get(env.app.state.ctx.cookie_name)
    for _ in range(3):
        hub.acquire(sid)
    r = env.sup.get("/api/events")
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_streams"
    hub.release(sid)
    assert sse(env, env.sup, after=0.2).status_code == 200


def test_the_stream_ends_within_a_second_of_logout_disable_or_expiry(tmp_path):
    env = calls_env(tmp_path)
    ctx = env.app.state.ctx
    for how in ("destroy", "disable", "expire"):
        name = "u_" + how
        ctx.users.add_user(name, "correct horse battery", "supervisor")
        c, hit = env.session(name), {}

        def kill(how=how, name=name, c=c):
            hit["t"] = time.time()
            if how == "destroy":
                ctx.sessions.destroy_user(c.id)
            elif how == "disable":
                ctx.users.disable(name)
            else:
                env.clock.t += 20 * 60
        sse(env, c, after=0.3, kill=kill)
        assert time.time() - hit["t"] < 1.0, how


def test_an_agent_stream_carries_nothing_but_the_reset_rule(tmp_path):
    env = seeded(tmp_path)
    assert parse(sse(env, env.agent, "/api/events?last_event_id=0").text) == []


def test_wall_visible_failure_then_recovery(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    poll(env)
    assert env.sup.get("/api/calls").status_code == 200
    env.cs.down = True
    for _ in range(2):
        poll(env)
    assert kinds(env) == [] and env.app.state.hub.cause is None
    poll(env)
    assert kinds(env) == ["reset"] and env.sup.get("/api/calls").json()["error"]["code"] == "dependency_down"
    poll(env)
    assert kinds(env) == ["reset"]
    env.cs.down = False
    poll(env)
    assert kinds(env) == ["reset", "reset"] and env.sup.get("/api/calls").status_code == 200


def test_a_rejected_token_flips_the_list_to_not_configured_after_three_polls(tmp_path):
    from console_fixtures import FakeCallState, staff_env, staff_file
    cs = FakeCallState()
    env = staff_env(tmp_path, cs, staff_file(tmp_path), status=401)
    for _ in range(3):
        poll(env)
    assert kinds(env) == ["reset"] and env.sup.get("/api/calls").json()["error"]["code"] == "not_configured"


def test_poll_once_tolerates_omitted_fields(tmp_path):
    env = calls_env(tmp_path)
    hub = env.app.state.hub

    async def bare(after=None, limit=200):
        return {"next": 5} if after is None else {}
    env.cs.events = bare
    poll(env)
    assert hub.cursor == 5
    poll(env)
    assert hub.cursor == 5 and hub.fails == 0 and kinds(env) == []


def test_spoken_forms_and_unsafe_fields_never_reach_the_stream(tmp_path):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.calls[CALL].update(agent=SPOKEN[0], step=SPOKEN[1], tier=SPOKEN[2], step_entered_at="PIN 4821")
    for t in SPOKEN:
        env.cs.say(CALL, "caller", t)
    env.cs.step(CALL, SPOKEN[0], SPOKEN[1])
    env.cs.end(CALL, reason=SPOKEN[0])
    for e in env.cs.events_log:
        e["at"] = "PIN 4821" if e["kind"] == "call.step" else e["at"]
    poll(env)
    text = sse(env, env.sup, "/api/events?last_event_id=0").text
    assert not leaked(text), text
    got = parse(text)
    assert [g["event"] for g in got].count("call.transcript") == len(SPOKEN)
    assert next(g for g in got if g["event"] == "call.step")["data"]["at"] is None


def test_a_lease_releases_once_even_when_the_stream_never_starts(tmp_path):
    hub = calls_env(tmp_path).app.state.hub
    lease = hub.lease("s1")
    lease.release()
    lease.release()
    hub.acquire("s1")
    lease.release()
    assert hub.streams == {"s1": 1}


def test_slots_are_free_after_a_stream_ends(tmp_path):
    env = calls_env(tmp_path)
    sse(env, env.sup, after=0.2)
    assert env.app.state.hub.streams == {}


def test_a_global_cap_on_streams(tmp_path):
    env = calls_env(tmp_path, max_total=2)
    hub = env.app.state.hub
    hub.acquire("a")
    hub.acquire("b")
    r = env.sup.get("/api/events")
    assert r.status_code == 429 and r.json()["error"]["code"] == "too_many_streams"


def test_an_agent_resuming_from_anyones_id_gets_no_call_events(tmp_path):
    env = seeded(tmp_path)
    assert parse(sse(env, env.agent, headers={"Last-Event-ID": "0"}).text) == []



TOK = "tok_live_9f8e7d6c5b4a3210"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJl"
KEYPAD = "0123456789abcdef0123456789abcdef"
SECRETS = (TOK, f"Bearer {JWT}", f"X-Keypad-Token={KEYPAD}", "cust_48213")
TOKEN_TEXT = " | ".join(SECRETS)
PARTS = (TOK[:12], JWT[:12], JWT.split(".")[1][:12], KEYPAD[:12], "cust_48213", "48213")


def _no_token(*texts):
    for t in texts:
        for bad in (*SECRETS, *PARTS):
            assert bad not in t, bad


def test_planted_tokens_never_appear_on_list_detail_stream_logs_or_audit(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.calls[CALL].update(agent=TOK, step=f"Bearer {JWT}")
    env.cs.say(CALL, "caller", TOKEN_TEXT)
    env.cs.calls[CALL]["path"].append({"step": TOK, "event": "cust_48213", "at": "2026-11-13T16:31:30Z"})
    poll(env)
    lst, detail = env.sup.get("/api/calls?state=all"), env.sup.get(f"/api/calls/{CALL}")
    stream = sse(env, env.sup, "/api/events?last_event_id=0").text
    _no_token(stream, lst.text, detail.text, caplog.text, json.dumps(env.audit.rows))
    d = detail.json()
    assert "[token]" in d["transcript"][0]["text"] and "[customer]" in d["transcript"][0]["text"]
    assert lst.json()["items"][0]["agent"] is None and lst.json()["items"][0]["step"] is None
    spoken = next(g for g in parse(stream) if g["event"] == "call.transcript")
    assert "[token]" in spoken["data"]["text"] and "[customer]" in spoken["data"]["text"]


def test_hub_emit_log_line_carries_ids_and_never_content(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.say(CALL, "caller", "my pin is 4821 and so on")
    poll(env)
    env.app.state.hub.publish("line.bound", {"line": "main", "flow": "f", "version": "v001"})
    rows = [json.loads(r.message) for r in caplog.records if r.message.startswith('{"event": "hub_emit"')]
    assert [(r["kind"], r["call_id"]) for r in rows] == [("call.started", CALL), ("call.transcript", CALL), ("line.bound", None)]
    assert all(set(r) == {"event", "kind", "call_id", "event_id"} for r in rows)
    assert "4821" not in caplog.text and "so on" not in caplog.text

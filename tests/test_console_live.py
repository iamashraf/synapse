"""GET /api/calls/{id}/live: one followed call's live transcript (SSE). Deny by default: a supervisor follows any call;
an agent only a call offered to them or held by them right now, and loses the stream when that stops; nobody else.
Partials and who is speaking go only here, never on the /api/events firehose."""
import asyncio
import threading
import time

from console_fixtures import CALL, CALL2, calls_env
from console_fixtures import first_pass_done
from test_console_events import parse, poll, sse

LIVE = f"/api/calls/{CALL}/live"


def setup(tmp_path, readers=()):
    env = calls_env(tmp_path)
    poll(env)
    env.cs.start(CALL)
    env.cs.calls[CALL]["live_readers"] = list(readers)
    env.cs.say(CALL, "agent", "your card ends 4417")
    env.cs.calls[CALL]["partials"] = [{"who": "agent", "seg": "abc", "rev": 2, "text": "and the fee for 4417 is ", "held": False}]
    env.cs.calls[CALL]["speaking"] = {"agent": True}
    poll(env)
    return env


def frames(env, c, after=None, kill=None):
    """Read the stream. Without `after` it ends once the stream is on its second pass (snapshot and audit row sent), not at a wall-clock time."""
    if after is not None or kill is not None:
        r = sse(env, c, LIVE, after=after or 0, kill=kill)
    else:
        with first_pass_done() as done:
            r = sse(env, c, LIVE, after=0, kill=lambda: (done.wait(30), env.app.state.ctx.sessions.destroy_user(c.id)))
    return r, parse(r.text)


def test_a_supervisor_gets_the_snapshot_first_masked_and_audited_once_per_session(tmp_path):
    env = setup(tmp_path)
    r, f = frames(env, env.sup)
    assert r.status_code == 200 and f[0]["event"] == "snapshot"
    snap = f[0]["data"]
    assert [t["who"] for t in snap["transcript"]] == ["agent"] and snap["speaking"] == {"agent": True}
    assert snap["partials"][0]["seg"] == "abc" and "4417" not in r.text
    rows = [x for x in env.audit.rows if x["call_id"] == CALL]
    assert [(x["action"], x["outcome"]) for x in rows] == [("calls.watch", "success")]
    frames(env, env.sup)
    assert len([x for x in env.audit.rows if x["call_id"] == CALL]) == 1


def test_an_agent_is_denied_unless_the_call_is_offered_to_or_held_by_them(tmp_path):
    env = setup(tmp_path)
    assert env.agent.get(LIVE).status_code == 404
    env.cs.calls[CALL]["live_readers"] = ["bob"]
    assert env.agent.get(LIVE).status_code == 404
    assert env.agent.get(f"/api/calls/{CALL2}/live").status_code == 404
    assert env.agent.get("/api/calls/nothex/live").status_code == 404
    assert not [x for x in env.audit.rows if x["action"] in ("calls.read", "calls.watch") and x["outcome"] == "success"]


def test_an_offered_agent_reads_from_the_offer_on_with_its_own_audit_row(tmp_path):
    env = setup(tmp_path, readers=["agent-0001"])
    r, f = frames(env, env.agent)
    assert r.status_code == 200 and f[0]["event"] == "snapshot"
    assert "live_readers" not in r.text and '"agent-0001"' not in r.text and "owner" not in r.text
    rows = [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows if x["call_id"] == CALL]
    assert rows == [("calls.read", "success", "live_view")]


def test_admins_and_signed_out_users_are_refused(tmp_path):
    env = setup(tmp_path)
    assert env.admin.get(LIVE).status_code == 403
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get(LIVE).status_code == 401


def test_the_route_is_in_the_route_table():
    from synapse.console.routes_table import ROUTES
    assert ("GET", "/api/calls/{call_id}/live", "calls.read") in ROUTES


def test_an_audit_that_cannot_be_written_sends_nothing(tmp_path):
    env = setup(tmp_path)
    env.audit.fail = True
    r = env.sup.get(LIVE)
    assert r.status_code == 503 and "snapshot" not in r.text and "4417" not in r.text


def test_partials_reach_the_followed_call_only_and_never_the_firehose(tmp_path):
    env = setup(tmp_path)
    hub = env.app.state.hub

    def emit():
        env.cs.emit("call.transcript_partial", CALL, who="agent", seg="abc", rev=3, text="and the fee for 4417 is waived ", held=False, channel="voice")
        env.cs.emit("call.speaking", CALL, who="caller", on=True)
        asyncio.run(hub.poll_once())
        env.cs.say(CALL, "agent", "and the fee is waived")
        asyncio.run(hub.poll_once())
        time.sleep(0.6)
        env.app.state.ctx.sessions.destroy_user(env.sup.id)

    threading.Timer(0.3, emit).start()
    r = env.sup.get(LIVE)
    kinds = [x["event"] for x in parse(r.text)]
    assert kinds[0] == "snapshot" and "call.transcript_partial" in kinds and "call.speaking" in kinds and "call.transcript" in kinds
    assert "4417" not in r.text
    assert not [e for e in hub.ring if e.kind in ("call.transcript_partial", "call.speaking")]
    sup2 = env.session("sam")
    poll(env)
    fire = parse(sse(env, sup2, "/api/events", after=0.3, headers={"Last-Event-ID": "0"}).text)
    assert not [x for x in fire if x["event"] in ("call.transcript_partial", "call.speaking")]


def test_an_agent_who_loses_the_call_gets_revoked_and_the_stream_ends(tmp_path):
    env = setup(tmp_path, readers=["agent-0001"])

    def lose():
        env.cs.calls[CALL]["live_readers"] = ["bob"]
        env.cs.emit("escalation", CALL, qid="cards", state="offered", priority="normal", trigger="caller_asked")
        asyncio.run(env.app.state.hub.poll_once())

    threading.Timer(0.2, lose).start()
    r, f = frames(env, env.agent, after=3.0)
    assert f[-1]["event"] == "revoked"


def test_the_stream_ends_with_the_call(tmp_path):
    env = setup(tmp_path)

    def end():
        env.cs.end(CALL)
        asyncio.run(env.app.state.hub.poll_once())

    threading.Timer(0.2, end).start()
    r, f = frames(env, env.sup, after=3.0)
    assert f[-1]["event"] == "call.ended"


def test_an_agent_stream_ends_when_call_state_cannot_confirm_access(tmp_path):
    """Never allowed by default: a failed re-check ends the stream with reset, so the reconnect is checked again."""
    env = setup(tmp_path, readers=["agent-0001"])

    def fail():
        env.cs.fail_get = True
        env.cs.emit("escalation", CALL, qid="cards", state="offered", priority="normal", trigger="caller_asked")
        env.cs.emit("call.transcript_partial", CALL, who="agent", seg="abc", rev=9, text="after the check ", held=False, channel="voice")
        asyncio.run(env.app.state.hub.poll_once())

    guard = threading.Timer(30, lambda: env.app.state.ctx.sessions.destroy_user(env.agent.id))
    guard.daemon = True
    with first_pass_done() as done:  # fail only once the stream is open and sent its snapshot
        def kill():
            done.wait(30)
            fail()  # the stream then ends itself with reset; the guard ends it if it does not
            guard.start()
        try:
            r, f = frames(env, env.agent, after=0, kill=kill)
        finally:
            guard.cancel()
    assert f[-1]["event"] == "reset" and "after the check" not in r.text


def test_readers_in_the_name_form_never_open_the_live_view_it_fails_closed(tmp_path):
    env = setup(tmp_path, readers=["ann", "AGENT-0001", "agent-1"])
    assert env.agent.get(LIVE).status_code in (403, 404)

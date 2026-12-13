"""Call-state client and the /api/calls routes: shape, role, ids, outage, masking, traceability."""
import asyncio
import json
import logging

import httpx
import pytest

from console_fixtures import PW, CALL, CALL2, PLANTED, TRACE, Env, calls_env
from test_console_masking import SPOKEN, leaked
from synapse.console.callstate_client import CallStateDown, HttpCallState

ITEM = {"id", "channel", "line", "flow", "version", "step", "step_type", "agent", "tier", "state", "started_at", "step_entered_at",
        "trace_id", "readback", "can"}
DETAIL = ITEM | {"trace_ref", "trace_url", "transcript", "path", "graph_ref", "ended_reason", "ended_at", "memory"}


# ---- the client ---------------------------------------------------------------------------------------------------

def client(handler):
    return HttpCallState("http://cs.test", staff_token="t" * 40, client=httpx.AsyncClient(base_url="http://cs.test", transport=httpx.MockTransport(handler)))


def test_client_calls_the_staff_routes_and_parses_json():
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, dict(req.url.params)))
        if req.url.path == "/staff/calls/" + CALL2:
            return httpx.Response(404, json={"error": {}})
        return httpx.Response(200, json={"items": [], "next": 7, "gap": False, "verified": True})
    cs = client(handler)
    assert asyncio.run(cs.list_calls("ended", 5)) == []
    assert asyncio.run(cs.get_call(CALL2)) is None
    assert asyncio.run(cs.events(3, 50))["next"] == 7
    asyncio.run(cs.reload_flows())
    asyncio.run(cs.adopted())
    assert seen == [("GET", "/staff/calls", {"state": "ended", "limit": "5"}), ("GET", "/staff/calls/" + CALL2, {}),
                    ("GET", "/staff/events", {"after": "3", "limit": "50"}), ("POST", "/staff/flows/reload", {}),
                    ("GET", "/staff/flows/adopted", {})]


@pytest.mark.parametrize("answer", [httpx.Response(500, text="boom pin 1234"), httpx.Response(403, json={}),
                                    httpx.Response(200, text="<html>not json"), httpx.Response(200, json=[1, 2])])
def test_client_maps_every_failure_to_callstate_down(answer):
    with pytest.raises(CallStateDown) as e:
        asyncio.run(client(lambda req: answer).list_calls("live"))
    assert "1234" not in str(e.value)


def test_client_maps_transport_errors_and_timeouts():
    def refuse(req):
        raise httpx.ConnectError("no route to pin 1234")
    with pytest.raises(CallStateDown) as e:
        asyncio.run(client(refuse).events(None))
    assert "1234" not in str(e.value)
    t = HttpCallState("http://cs.test", staff_token="t" * 40).client.timeout
    assert (t.connect, t.read) == (2.0, 5.0)


def test_client_forwards_the_current_trace(mem):
    provider, _ = mem
    seen = []
    cs = client(lambda req: seen.append(req.headers.get("traceparent")) or httpx.Response(200, json={"items": []}))
    with provider.get_tracer("t").start_as_current_span("s") as span:
        asyncio.run(cs.list_calls("live"))
    assert seen[0].split("-")[1] == format(span.get_span_context().trace_id, "032x")


# ---- routes -------------------------------------------------------------------------------------------------------

def test_list_shape_states_and_can(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    env.cs.start(CALL2)
    live, ended, both = (env.sup.get(f"/api/calls?state={s}").json() for s in ("live", "ended", "all"))
    assert live["next"] is None and [i["id"] for i in live["items"]] == [CALL2] and [i["id"] for i in ended["items"]] == [CALL]
    assert len(both["items"]) == 2 and set(live["items"][0]) == ITEM | {"ended_at", "overview"}
    assert env.sup.get("/api/calls").json() == live  # live is the default
    assert live["items"][0]["can"] == ["calls.watch"] and live["items"][0]["trace_id"] == TRACE
    assert env.agent.get("/api/calls?state=bogus").status_code == 422


def test_an_agent_reads_only_a_call_it_owns_and_the_owner_is_never_returned(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    assert env.agent.get("/api/calls").json() == {"items": [], "next": None}  # the list stays empty: call-state names no owner there
    assert env.agent.get(f"/api/calls/{CALL}").status_code == 404  # no owner yet: denied
    env.cs.calls[CALL]["owner"] = "bob"
    assert env.agent.get(f"/api/calls/{CALL}").status_code == 404  # another agent's call
    env.cs.calls[CALL]["owner"] = "agent-0001"
    r = env.agent.get(f"/api/calls/{CALL}")
    assert r.status_code == 200 and "owner" not in r.json() and '"agent-0001"' not in r.text
    env.cs.calls[CALL]["owner"] = "bob"
    env.cs.calls[CALL]["handled_by"] = ["bob", "zed"]  # internal to the separation of duties: never forwarded either
    r = env.sup.get(f"/api/calls/{CALL}")
    assert "owner" not in r.json() and "handled_by" not in r.text and '"zed"' not in r.text  # a supervisor reads any call


def test_detail_shape_and_trace_ref(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    env.cs.start(CALL2, trace_id=None)
    d = env.sup.get(f"/api/calls/{CALL}").json()
    assert set(d) == DETAIL and d["trace_ref"] == "trace:" + TRACE and d["trace_id"] == TRACE
    assert d["transcript"][0].keys() == {"at", "who", "text", "flag", "seq", "truncated", "seg", "sources", "person"} and d["transcript"][0]["flag"] is None
    assert d["path"][0] == {"step": "verify", "event": "caller_ready", "at": "2026-11-13T16:31:30Z"}
    assert d["graph_ref"] == {"flow": "lost_card_line", "version": "v001", "source": "flows"} and d["ended_reason"] == "hangup" and d["state"] == "ended"
    u = env.sup.get(f"/api/calls/{CALL2}").json()
    assert u["trace_id"] is None and u["trace_ref"] is None and u["ended_reason"] is None


def test_an_ended_call_carries_its_real_end_time_and_a_live_one_none(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)  # last step 16:31:30, ended 16:33:05: the length is the end, not the last step
    env.cs.start(CALL2)
    assert env.sup.get(f"/api/calls/{CALL}").json()["ended_at"] == "2026-11-13T16:33:05Z"
    assert env.sup.get(f"/api/calls/{CALL2}").json()["ended_at"] is None


def test_a_chat_call_keeps_its_channel_in_list_and_detail(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL, channel="chat")
    env.cs.start(CALL2)
    assert {r["id"]: r["channel"] for r in env.sup.get("/api/calls?state=all").json()["items"]} == {CALL: "chat", CALL2: "voice"}
    assert env.sup.get(f"/api/calls/{CALL}").json()["channel"] == "chat"


def test_unknown_call_is_the_same_404_as_any_other(tmp_path):
    env = calls_env(tmp_path)
    a, b = env.sup.get(f"/api/calls/{CALL}"), env.sup.get("/api/nothing")
    assert a.status_code == b.status_code == 404
    strip = lambda r: {k: v for k, v in r.json()["error"].items() if k != "ref"}
    assert strip(a) == strip(b)


@pytest.mark.parametrize("bad", ["../etc", "A" * 32, "g" * 32, "abc", "a" * 31, "a" * 33, "%2e%2e%2fx", CALL + "%0a", "a" * 32 + "/x"])
def test_a_bad_call_id_never_reaches_call_state(tmp_path, bad):
    env = calls_env(tmp_path)
    assert env.sup.get(f"/api/calls/{bad}").status_code == 404
    assert env.cs.requests == []


def test_outage_is_503_audited_and_never_cached_or_allowed(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    assert env.sup.get(f"/api/calls/{CALL}").status_code == 200
    env.cs.down = True
    for url in ("/api/calls", f"/api/calls/{CALL}"):
        r = env.sup.get(url)
        assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and "1234" not in r.text
    row = env.audit.rows[-1]
    assert (row["action"], row["reason"], row["call_id"], row["actor"]) == ("calls.read", "upstream_down", CALL, env.sup.staff_id)
    env.cs.down = False
    assert env.sup.get(f"/api/calls/{CALL}").status_code == 200


def test_garbage_from_call_state_is_a_503_not_a_500(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.calls[CALL]["id"] = "not-hex"
    r = env.sup.get("/api/calls?state=all")
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"


def test_one_unreadable_row_is_dropped_and_the_wall_still_loads(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.start(CALL2)
    env.cs.calls[CALL]["id"] = "not-hex"
    r = env.sup.get("/api/calls?state=all")
    assert r.status_code == 200 and [i["id"] for i in r.json()["items"]] == [CALL2]


def test_without_a_call_state_the_routes_answer_503_not_configured(tmp_path):
    env = Env(tmp_path)
    for url in ("/api/calls", f"/api/calls/{CALL}"):
        r = env.sup.get(url)
        assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"


def test_guard_on_every_calls_route(tmp_path):
    env = calls_env(tmp_path)
    anon = env.session("alice")
    anon.cookies.clear()
    for url in ("/api/calls", f"/api/calls/{CALL}", "/api/events"):
        assert anon.get(url).status_code == 401
    assert env.cs.requests == []


def test_planted_values_appear_nowhere(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    env.cs.calls[CALL].update(agent="x pin 1234", step="s 1234 4929 3847 5566 7788")
    texts = [env.sup.get("/api/calls?state=all").text, env.sup.get(f"/api/calls/{CALL}").text]
    env.cs.down = True
    texts += [env.sup.get("/api/calls").text, env.sup.get(f"/api/calls/{CALL}").text]
    texts += [caplog.text, json.dumps(env.audit.rows)]
    for t in texts:
        for bad in PLANTED:
            assert bad not in t, bad


def test_call_id_is_traceable_in_response_log_and_upstream_trace(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    tp = f"00-{TRACE}-00f067aa0ba902b7-01"
    r = env.sup.get(f"/api/calls/{CALL}", headers={"traceparent": tp})
    assert r.json()["id"] == CALL
    lines = [json.loads(rec.message) for rec in caplog.records if rec.message.startswith("{")]
    assert any(l.get("call_id") == CALL for l in lines)
    assert env.cs.traceparents[-1].split("-")[1] == TRACE


def test_audit_reason_set_knows_upstream_down():
    from synapse.console.audit import REASONS
    assert "upstream_down" in REASONS


def test_sessions_peek_reads_without_touching_last_seen(tmp_path):
    env = Env(tmp_path)
    ctx = env.app.state.ctx
    sid = env.sup.cookies.get(ctx.cookie_name)
    env.clock.t += 14 * 60
    assert ctx.sessions.peek(sid) is True
    env.clock.t += 2 * 60  # 16 min after login: a lookup in between would have kept it alive; peek must not
    assert ctx.sessions.peek(sid) is False and ctx.sessions.peek("nope") is False


def test_serve_builds_calls_from_the_environment(monkeypatch):
    from synapse.console import __main__ as m
    monkeypatch.delenv("CONSOLE_CALLSTATE_URL", raising=False)
    assert m.calls_config() is None
    monkeypatch.setenv("CONSOLE_CALLSTATE_URL", "http://127.0.0.1:8803")
    cfg = m.calls_config()
    assert isinstance(cfg.client, HttpCallState) and str(cfg.client.client.base_url).startswith("http://127.0.0.1:8803")


def test_the_route_table_lists_the_calls_routes():
    from synapse.console.routes_table import ROUTES
    assert {("GET", "/api/calls", "calls.read"), ("GET", "/api/calls/{call_id}", "calls.read"),
            ("GET", "/api/events", "calls.read")} <= set(ROUTES)


def test_a_malformed_trace_id_becomes_null_for_that_row_only(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.start(CALL2)
    env.cs.calls[CALL]["trace_id"] = "NOT-A-TRACE"
    items = {i["id"]: i for i in env.sup.get("/api/calls").json()["items"]}
    assert items[CALL]["trace_id"] is None and items[CALL2]["trace_id"] == TRACE
    d = env.sup.get(f"/api/calls/{CALL}").json()
    assert d["trace_id"] is None and d["trace_ref"] is None
    assert any("unsafe_field" in r.message and CALL in r.message for r in caplog.records)


def test_unsafe_safe_fields_come_back_null_never_verbatim(tmp_path, caplog):
    caplog.set_level(logging.INFO)
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    c = env.cs.calls[CALL]
    c.update(started_at="PIN 4821", step_entered_at="PIN 4821", ended_reason="PIN 4821")
    c["transcript"][0]["at"] = "PIN 4821"
    c["path"][0]["at"] = "PIN 4821"
    lst = env.sup.get("/api/calls?state=all").json()["items"][0]
    d = env.sup.get(f"/api/calls/{CALL}").json()
    assert lst["started_at"] is None and lst["step_entered_at"] is None and d["ended_reason"] is None
    assert d["transcript"][0]["at"] is None and d["path"][0]["at"] is None
    assert "4821" not in json.dumps([lst, d])
    assert any("unsafe_field" in r.message and CALL in r.message and "4821" not in r.message for r in caplog.records)


@pytest.mark.parametrize("source,shown", [("studio", "studio"), ("flows", "flows"), ("4821", None), (None, None)])
def test_detail_says_where_the_graph_comes_from_from_a_closed_set(tmp_path, source, shown):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.calls[CALL]["graph_ref"] = {"flow": "dr_one_flow", "version": "v001", "source": source}
    assert env.sup.get(f"/api/calls/{CALL}").json()["graph_ref"]["source"] == shown


@pytest.mark.parametrize("text", SPOKEN)
def test_spoken_forms_never_reach_list_or_detail(tmp_path, text):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.calls[CALL].update(agent=text, step=text, tier=text, step_type=text, line=text, flow=text, ended_reason=text,
                              graph_ref={"flow": text, "version": text})
    env.cs.say(CALL, "caller", text)
    env.cs.calls[CALL]["path"].append({"step": text, "event": text, "at": "2026-11-13T16:31:30Z"})
    out = env.sup.get("/api/calls?state=all").text + env.sup.get(f"/api/calls/{CALL}").text
    assert not leaked(out), out


@pytest.mark.parametrize("value,shown", [("playing", "playing"), ("heard", "heard"), (None, None), ("4821", None), (True, None)])
def test_detail_shows_the_readback_state_from_a_closed_set(tmp_path, value, shown):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.calls[CALL].update(step_type="confirm", readback=value)
    assert env.sup.get(f"/api/calls/{CALL}").json()["readback"] == shown


def test_expired_session_is_401_on_every_calls_route(tmp_path):
    env = calls_env(tmp_path)
    env.clock.t += 20 * 60
    for url in ("/api/calls", f"/api/calls/{CALL}", "/api/events"):
        assert env.sup.get(url).status_code == 401, url


def test_only_supervisor_and_agent_hold_the_calls_view_admins_get_403_everywhere(tmp_path):
    from synapse.console.routes_table import ROLE_PERMISSIONS
    assert {r for r, p in ROLE_PERMISSIONS.items() if "calls.read" in p or "calls.watch" in p} == {"supervisor", "agent"}
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    users = env.app.state.ctx.users
    for name, kw in (("root", dict(role="superuser")), ("onlyadm", dict(role="admin")),
                     ("duo", dict(role="admin", roles=("admin", "supervisor")))):
        users.add_user(name, PW, **kw)
    for name, want in (("root", 403), ("onlyadm", 403), ("duo", 200)):
        c = env.session(name)
        for url in ("/api/calls", f"/api/calls/{CALL}", "/api/events"):
            r = c.get(url) if want == 403 else c.get(url) if url != "/api/events" else None
            if r is not None:
                assert r.status_code == want, (name, url)
        assert [i["id"] for i in c.get("/api/me").json()["nav"] if i["id"] == "calls"] == (["calls"] if want == 200 else [])


def test_extra_upstream_fields_are_ignored(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.calls[CALL].update(deadline_in=5, ended_at="x")
    d = env.sup.get(f"/api/calls/{CALL}").json()
    assert set(d) == DETAIL and d["ended_at"] is None  # a malformed end time is format-checked to null


HOSTILE = ("4 8 2 1 " * 4000 + "tok_live_" + "a1b2c3d4" * 3000 + " Bearer " + "x9" * 5000 + " 4929 3847 5566 7788 " * 100)[:100_000]


def test_a_100k_hostile_transcript_line_is_masked_and_capped(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.say(CALL, "caller", HOSTILE)
    r = env.sup.get(f"/api/calls/{CALL}")
    assert r.status_code == 200, r.text[:200]
    text = r.json()["transcript"][0]["text"]
    assert len(text) <= 2000 and "tok_live" not in text and "7788" not in text and "4 8 2 1" not in text
    assert env.sup.get("/api/calls?state=all").status_code == 200


@pytest.mark.load_sensitive  # asserts a 2 s wall-clock bound: it runs alone in `run_tests.py load`
def test_a_100k_hostile_transcript_line_is_bounded_in_time_and_masked_or_capped(tmp_path):
    import time
    hostile = HOSTILE
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.say(CALL, "caller", hostile)
    t0 = time.time()
    r = env.sup.get(f"/api/calls/{CALL}")
    elapsed = time.time() - t0
    assert elapsed < 2.0, elapsed
    assert r.status_code == 200, r.text[:200]
    text = r.json()["transcript"][0]["text"]
    assert len(text) <= 2000 and "tok_live" not in text and "7788" not in text and "4 8 2 1" not in text
    assert env.sup.get("/api/calls?state=all").status_code == 200


def test_a_long_ordinary_line_is_capped_not_a_503(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.say(CALL, "caller", "I would like to report my card lost. " * 300)
    r = env.sup.get(f"/api/calls/{CALL}")
    assert r.status_code == 200 and len(r.json()["transcript"][0]["text"]) == 2000


def test_a_person_line_reaches_call_detail_and_the_live_event_masked(tmp_path):
    from console_fixtures import CARD
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())  # cursor "from now"
    env.cs.start(CALL)
    env.cs.say(CALL, "person", f"card is {CARD}")
    asyncio.run(env.app.state.hub.poll_once())
    d = env.sup.get(f"/api/calls/{CALL}")
    assert d.status_code == 200 and d.json()["transcript"][0]["who"] == "person"
    live = [e.data for e in env.app.state.hub.ring if e.kind == "call.transcript"]
    assert [x["who"] for x in live] == ["person"]
    assert CARD not in d.text and CARD.replace(" ", "") not in d.text and CARD not in json.dumps(live)


UNKNOWN_WHO = ("robot", "Person", "person\n", "caller|person")


def test_an_unknown_who_is_a_503_on_call_detail_with_no_transcript_text(tmp_path):
    for i, who in enumerate(UNKNOWN_WHO):
        env = calls_env(tmp_path / str(i))
        env.cs.start(CALL)
        env.cs.say(CALL, who, "secret words")
        r = env.sup.get(f"/api/calls/{CALL}")
        assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down", who
        assert "secret words" not in r.text and "transcript" not in r.text, who


def test_a_live_transcript_event_with_an_unknown_who_is_skipped_and_the_next_arrives(tmp_path):
    for i, who in enumerate(UNKNOWN_WHO):
        env = calls_env(tmp_path / str(i))
        asyncio.run(env.app.state.hub.poll_once())  # cursor "from now"
        env.cs.start(CALL)
        env.cs.say(CALL, who, "secret words")
        asyncio.run(env.app.state.hub.poll_once())
        env.cs.say(CALL, "caller", "hello")
        asyncio.run(env.app.state.hub.poll_once())
        live = [e.data for e in env.app.state.hub.ring if e.kind == "call.transcript"]
        assert [x["who"] for x in live] == ["caller"], who
        assert "secret words" not in json.dumps(live), who


def _live(env, kind):
    return [e.data for e in env.app.state.hub.ring if e.kind == kind]


def _emit(env, kind, **data):
    env.cs.emit(kind, CALL, **data)
    asyncio.run(env.app.state.hub.poll_once())


def test_a_live_transcript_event_carries_seq_final_and_channel(tmp_path):
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    _emit(env, "call.transcript", who="caller", text="hi", seq=2, final=False, channel="chat+voice")
    ev = _live(env, "call.transcript")[0]
    assert (ev["seq"], ev["final"], ev["channel"], ev["text"]) == (2, False, "chat+voice", "hi")


def test_a_bad_channel_is_omitted_and_a_card_in_the_text_is_still_masked(tmp_path):
    from console_fixtures import CARD
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for ch in ("Chat", "voice+", "a" * 17, "x y", 5):
        _emit(env, "call.transcript", who="caller", text=f"card {CARD}", seq=0, final=True, channel=ch)
    live = _live(env, "call.transcript")
    assert len(live) == 5 and all(x["channel"] is None for x in live) and CARD not in json.dumps(live)


def test_a_cut_event_carries_who_and_seq_and_no_text(tmp_path):
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    _emit(env, "call.transcript_cut", who="person", seq=4)
    (ev,) = _live(env, "call.transcript_cut")
    assert ev == {"id": CALL, "at": ev["at"], "who": "person", "seq": 4} and "text" not in ev


def test_a_bad_cut_event_is_skipped_and_the_next_arrives(tmp_path):
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for bad in ({"who": "caller", "seq": -1}, {"who": "caller", "seq": True}, {"who": "caller", "seq": "3"},
                {"who": "caller", "seq": None}, {"who": "caller"}, {"who": "robot", "seq": 1}, {"seq": 1}):
        _emit(env, "call.transcript_cut", **bad)
    assert _live(env, "call.transcript_cut") == []
    _emit(env, "call.transcript_cut", who="agent", seq=0)
    assert [x["seq"] for x in _live(env, "call.transcript_cut")] == [0]


def _detail_items(tmp_path, *extras):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    t = env.cs.calls[CALL]["transcript"]
    base = t[0]
    t[:] = [{**base, **e} for e in extras]
    r = env.sup.get(f"/api/calls/{CALL}")
    assert r.status_code == 200
    return r.json()["transcript"], r.text


def test_detail_transcript_items_carry_seq_and_truncated(tmp_path):
    items, _ = _detail_items(tmp_path, {"seq": 3, "truncated": True}, {"seq": 0, "truncated": False})
    assert [(i["seq"], i["truncated"]) for i in items] == [(3, True), (0, False)]


def test_detail_transcript_from_the_real_callstate_view_carries_its_int_seq(tmp_path):
    from synapse.callstate.transcript import add_line, view
    lines = []
    add_line(lines, "agent", "hello", 7, "t")
    real = view(lines)
    assert real[0]["seq"] == 7
    items, _ = _detail_items(tmp_path, *real)
    assert items[0]["seq"] == 7 and type(items[0]["seq"]) is int


def test_detail_items_without_seq_or_truncated_still_show_with_null(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    t = env.cs.calls[CALL]["transcript"]
    assert "seq" not in t[0] and "truncated" not in t[0]
    d = env.sup.get(f"/api/calls/{CALL}").json()["transcript"]
    assert len(d) == len(t) and d[0]["text"] and d[0]["seq"] is None and d[0]["truncated"] is None


def test_detail_bad_seq_and_truncated_become_null_keep_the_line_and_never_appear_raw(tmp_path):
    bad = [{"seq": True, "truncated": "yes"}, {"seq": -1, "truncated": 1}, {"seq": "3", "truncated": "PIN 4821"}, {"seq": 2.0, "truncated": None}]
    items, raw = _detail_items(tmp_path, *bad)
    assert len(items) == 4 and all(i["seq"] is None and i["truncated"] is None and i["text"] for i in items)
    assert '"yes"' not in raw and "4821" not in raw


def test_detail_card_number_in_text_is_still_masked_with_seq_present(tmp_path):
    from console_fixtures import CARD
    items, raw = _detail_items(tmp_path, {"seq": 1, "truncated": False, "text": f"card {CARD}"})
    assert CARD not in raw and items[0]["seq"] == 1


# ---- seq cap (2**31-1: no 12-to-19 digit PAN fits, and mask_value does not mask ints) and strict fields ----------

PAN_INT = 4111111111111111
OVER = (2 ** 31, 2 ** 53 - 1, 2 ** 53, 2 ** 63, 2 ** 200, PAN_INT)


def test_seq_at_the_cap_passes_everywhere():
    from synapse.console.calls_api import SEQ_MAX
    assert SEQ_MAX == 2 ** 31 - 1


def test_live_seq_over_the_cap_is_null_the_line_still_shows_and_the_number_never_appears(tmp_path):
    from synapse.console.calls_api import SEQ_MAX
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for s in (SEQ_MAX, *OVER):
        _emit(env, "call.transcript", who="caller", text="hi", seq=s, final=True)
    live = _live(env, "call.transcript")
    assert [x["seq"] for x in live] == [SEQ_MAX] + [None] * len(OVER)
    assert all(x["text"] == "hi" for x in live) and not any(str(s) in json.dumps(live[1:]) for s in OVER)


def test_cut_seq_over_the_cap_is_skipped(tmp_path):
    from synapse.console.calls_api import SEQ_MAX
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for s in OVER:
        _emit(env, "call.transcript_cut", who="caller", seq=s)
    assert _live(env, "call.transcript_cut") == []
    _emit(env, "call.transcript_cut", who="caller", seq=SEQ_MAX)
    assert [x["seq"] for x in _live(env, "call.transcript_cut")] == [SEQ_MAX]


def test_detail_seq_over_the_cap_is_null_the_line_still_shows(tmp_path):
    from synapse.console.calls_api import SEQ_MAX
    items, raw = _detail_items(tmp_path, {"seq": SEQ_MAX}, *({"seq": s} for s in OVER))
    assert [i["seq"] for i in items] == [SEQ_MAX] + [None] * len(OVER) and all(i["text"] for i in items)
    assert not any(f'"seq": {s}' in raw or f'"seq":{s}' in raw for s in OVER)


def test_live_bad_seq_true_or_negative_is_null_and_the_line_still_shows(tmp_path):
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for s in (True, -1):
        _emit(env, "call.transcript", who="caller", text="hi", seq=s, final=True)
    live = _live(env, "call.transcript")
    assert len(live) == 2 and all(x["seq"] is None and x["text"] == "hi" for x in live)


def test_live_non_bool_final_is_null_and_the_line_still_shows(tmp_path):
    env = calls_env(tmp_path)
    asyncio.run(env.app.state.hub.poll_once())
    env.cs.start(CALL)
    for f in ("yes", 1, 0):
        _emit(env, "call.transcript", who="caller", text="hi", seq=1, final=f)
    live = _live(env, "call.transcript")
    assert len(live) == 3 and all(x["final"] is None and x["text"] == "hi" and x["seq"] == 1 for x in live)


def test_an_owner_in_the_name_form_never_opens_the_call_it_fails_closed(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    for form in ("ann", "Ann", "AGENT-0001", "agent-1"):
        env.cs.calls[CALL]["owner"] = form
        assert env.agent.get(f"/api/calls/{CALL}").status_code == 404, form


def test_a_person_line_names_the_staff_id_only_for_a_viewer_who_may_see_them(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    users = env.app.state.ctx.users
    ann = next(u for u, _s, _a in users.all() if u.name == "ann")
    env.cs.calls[CALL]["transcript"] = [{"id": "a" * 32, "who": "person", "text": "hello", "person": ann.staff_id}]
    line = lambda c: c.get(f"/api/calls/{CALL}").json()["transcript"][0]["person"]  # noqa: E731
    assert line(env.sup) == ann.staff_id  # not on a team with ann: the id
    users.assign_team(env.sup.id, users.create_team("t", env.sup.id))
    users.assign_team(ann.id, users.team_of(env.sup.id)[0])
    assert line(env.sup) == "ann"

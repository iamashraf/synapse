"""Demo 1 contract: the real gateway and the real call-state, in process, against slice-api-contract v1.3 and call-live routes v1.

A test marked xfail(strict) names a route or field that is not on this branch yet. When it lands the test XPASSes, which
fails the run: remove the marker then. Extra fields in a payload are printed as notes, never failures.
"""
import json
import re

import pytest

from contract_world import (GW_ORIGIN, CALL_DETAIL, CALL_ITEM, CARD, ERROR, ME, PLANTED, PLANTED_TEXT, PIN, SID, SSE_DATA, TOKEN, must, sse)
from synapse.tls.policies import CALLSTATE

GATEWAY = "gateway synapse-42: no GET /api/calls, /api/calls/{id}, /api/events and no call-state client in synapse/console"
needs_gateway = pytest.mark.xfail(strict=True, reason=GATEWAY)
needs_staff = needs_gateway
needs_transcript = needs_gateway


@pytest.fixture(autouse=True)
def show_notes(world):
    yield
    for n in world.notes:
        print("NOTE", n)


def live(gw, world):
    r = gw.get("/api/calls?state=live")
    assert r.status_code == 200, r.text
    must(r.json(), {"items": [CALL_ITEM], "next": (str, type(None))}, world.notes)
    return r.json()["items"]


# 1. admin, login, /api/me ----------------------------------------------------------------------------------------------

def test_admin_logs_in_and_me_has_the_v13_shape(world):
    gw = world.session("alice")
    me = gw.get("/api/me").json()
    must(me, {**ME, "user": {**ME["user"], "id": (int, str)}}, world.notes)  # the id is a string only from v1.4: see the v1.4 test
    assert me["user"]["role"] == "admin"
    assert not {"calls.read", "calls.watch"} & set(me["permissions"])  # admin is set-up only
    assert {"flows.publish", "users.manage"} <= set(me["permissions"])
    assert me["live_updates"] is True and me["csrf"]


def test_admin_is_refused_the_calls_routes_and_a_supervisor_gets_them(world):
    assert world.session("alice").get("/api/calls").status_code == 403
    assert world.session().get("/api/calls").status_code == 200


# 2. a call on line main appears on the wall --------------------------------------------------------------------------

def test_call_starts_on_main_with_its_flow_pinned(world):
    call = world.start_call()
    assert re.fullmatch(r"[0-9a-f]{32}", call["call_id"])
    pinned = world.cs.state.calls[call["call_id"]]["flow"]
    assert (pinned["line"], pinned["name"], pinned["version"], pinned["pos"]["step"]) == ("main", "lost_card_line", "v001", "front")


def test_started_call_is_listed_live_with_every_field(world):
    gw = world.session()
    call = world.start_call()
    items = live(gw, world)
    item = next(i for i in items if i["id"] == call["call_id"])
    assert (item["line"], item["flow"], item["version"], item["step"], item["state"]) == ("main", "lost_card_line", "v001", "front", "live")
    assert item["step_type"] == "agent" and isinstance(item["tier"], str) and item["tier"]  # the contract lists "unverified"|"verified"|...: call-state also says strong_verified


# 3. the flow position moves through the worker routes -----------------------------------------------------------------

def test_worker_handoff_moves_the_position_in_call_state(world):
    call = world.start_call()
    world.move_to_lost_card(call)
    flow = world.worker.get(f"/calls/{call['call_id']}/flow", headers={"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": SID}).json()
    assert flow["step"] == "lost_card"
    assert flow["path"][-1]["event"] == "handoff_lost_card"


def test_detail_shows_step_path_graph_ref_and_no_end_reason(world):
    gw = world.session()
    call = world.start_call()
    before = gw.get(f"/api/calls/{call['call_id']}").json()
    must(before, CALL_DETAIL, world.notes)
    world.move_to_lost_card(call)
    after = gw.get(f"/api/calls/{call['call_id']}").json()
    must(after, CALL_DETAIL, world.notes)
    assert (before["step"], after["step"]) == ("front", "lost_card")
    assert after["path"][-1]["event"] == "handoff_lost_card" and len(after["path"]) > len(before["path"])
    assert after["graph_ref"] == {"flow": "lost_card_line", "version": "v001"}
    assert after["ended_reason"] is None and isinstance(after["transcript"], list)
    assert all(set(p) == {"step", "event", "at"} for p in after["path"])


# 4. masking ----------------------------------------------------------------------------------------------------------

def scan(world):
    hits = [(p.pattern, b[:200]) for b in world.bodies for p in PLANTED if p.search(b)]
    assert not hits, f"a planted secret reached a response or frame: {hits}"


def test_transcript_is_masked_and_no_planted_secret_appears_anywhere(world):
    gw = world.session()
    call = world.start_call()
    world.poll()
    world.move_to_lost_card(call)
    assert world.transcript(call, "caller", PLANTED_TEXT).status_code == 204
    assert world.transcript(call, "agent", "Thank you, I have noted that.").status_code == 204
    world.poll()
    detail = gw.get(f"/api/calls/{call['call_id']}").json()
    must(detail, CALL_DETAIL, world.notes)
    first = detail["transcript"][0]
    assert first["who"] == "caller" and "my pin is" in first["text"]
    assert PIN not in first["text"] and TOKEN not in first["text"] and CARD not in first["text"]
    live(gw, world)
    sse(world, world.session(), headers=REPLAY)
    world.end(call)
    world.poll()
    gw.get(f"/api/calls/{call['call_id']}")
    gw.get("/api/calls?state=live")
    scan(world)


# 5. SSE --------------------------------------------------------------------------------------------------------------

REPLAY = {"Last-Event-ID": "0"}  # a stream with no resume id only carries what happens after it opens


def run_call(world):
    call = world.start_call()
    world.poll()
    world.move_to_lost_card(call)
    world.poll()
    world.transcript(call, "caller", "I lost my card")
    world.poll()
    world.end(call)
    world.poll()
    return call


def test_sse_events_have_v13_shapes_and_increasing_integer_ids(world):
    call = run_call(world)
    frames = sse(world, world.session(), headers=REPLAY)
    assert frames[0] == {"retry": "2000"}
    events = [f for f in frames if "event" in f]
    assert [e["event"] for e in events][:4] == ["call.started", "call.step", "call.transcript", "call.ended"]
    ids = [int(e["id"]) for e in events]
    assert ids == sorted(set(ids))
    for e in events:
        must(e["data"], SSE_DATA[e["event"]], world.notes, e["event"])
        assert e["data"]["id"] == call["call_id"]
    assert events[3]["data"]["reason"] in ("hangup", "closed", "expired")


@pytest.mark.parametrize("how", ["header", "query"])
def test_sse_resumes_after_the_last_event_id(world, how):
    run_call(world)
    events = [f for f in sse(world, world.session(), headers=REPLAY) if "event" in f]
    seen = int(events[1]["id"])
    gw = world.session()
    got = [f for f in (sse(world, gw, headers={"Last-Event-ID": str(seen)}) if how == "header"
                       else sse(world, gw, path=f"/api/events?last_event_id={seen}")) if "event" in f]
    assert [int(f["id"]) for f in got] == [int(e["id"]) for e in events[2:]]


def test_sse_stale_resume_id_gets_reset(world):
    frames = [f for f in sse(world, world.session(), headers={"Last-Event-ID": "1000000000"}) if "event" in f]
    assert frames[0]["event"] == "reset"
    assert frames[0]["data"] in ({}, None)


# 6. the call ends ----------------------------------------------------------------------------------------------------

def test_ended_call_has_state_reason_and_leaves_the_live_list(world):
    gw = world.session()
    call = world.start_call()
    assert world.end(call).status_code == 200
    d = gw.get(f"/api/calls/{call['call_id']}").json()
    must(d, CALL_DETAIL, world.notes)
    assert d["state"] == "ended" and d["ended_reason"] == "hangup"  # the test caller pressed hang up
    assert call["call_id"] not in [i["id"] for i in live(gw, world)]


# 7. who may call what ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/staff/calls", "/staff/calls/{id}", "/staff/events"])
@pytest.mark.parametrize("peer", [None, "browser", "agent", "memory", "knowledge"])
def test_callstate_staff_routes_refuse_everyone_but_console(world, peer, path):
    path = path.format(id=world.start_call()["call_id"])
    c = world.cs_as(peer)
    c.headers["X-Staff-Token"] = world.staff_secret  # a valid token does not help the wrong identity
    assert c.get(path).status_code == 403
    assert world.console.get(path).status_code == 200


def test_the_policy_table_gives_console_no_worker_or_browser_route():
    for key, who in CALLSTATE.items():
        if key == "GET /demo/simulator":  # demo-flag-only: public simulator proxy, 404 unless demo posture
            continue
        # the console's /admin rights, each a named exception: erasure (superuser privacy page, P33) and the supervisor's two unlocks (P34)
        if key in {f"POST /admin/customers/{{customer_id}}/{a}" for a in ("forget", "dob_unlock", "pin_unlock")}:
            assert who == {"retention", "console"}, key
            continue
        assert "console" not in who or "/staff" in key, key


def test_calls_routes_need_a_session(world):
    anon = world._client(world.gw, "http://127.0.0.1:8900")
    for path in ("/api/calls?state=live", "/api/calls/" + "0" * 32, "/api/events"):
        r = anon.get(path)
        assert r.status_code == 401, path
        must(r.json(), ERROR, world.notes)


@pytest.mark.parametrize("path", ["/api/logout", "/api/lines/main/bind"])
def test_non_get_without_csrf_is_403_with_the_error_body(world, path):
    gw = world.session()
    r = gw.post(path, json={})
    assert r.status_code == 403
    must(r.json(), ERROR, world.notes)


def test_no_session_is_401_with_the_error_body(world):
    r = world._client(world.gw, "http://127.0.0.1:8900").get("/api/lines")
    assert r.status_code == 401
    must(r.json(), ERROR, world.notes)


# 8. the checker itself -----------------------------------------------------------------------------------------------

def test_checker_fails_missing_and_mistyped_and_only_notes_extra():
    notes = []
    assert check_item({**GOOD, "extra_one": 1}, notes) == []
    assert any("extra_one" in n for n in notes)
    assert check_item({k: v for k, v in GOOD.items() if k != "step"}, []) == ["$.step: missing"]
    assert "$.version" in check_item({**GOOD, "version": 1}, [])[0]
    assert "snake_case" in check_item({**GOOD, "stepType": "x"}, [])[0]


GOOD = {"id": "a" * 32, "line": "main", "flow": "f", "version": "v001", "step": "front", "step_type": "agent", "agent": None,
        "tier": "unverified", "state": "live", "started_at": "2026-11-13T16:31:05Z", "step_entered_at": "2026-11-13T16:31:05Z",
        "trace_id": None, "can": []}


def check_item(p, notes):
    from contract_world import check
    return check(p, CALL_ITEM, notes)


# 9. the staff token (X-Staff-Token, STAFF_TOKEN_FILE) ---------------------------------------------------------------------

from contract_world import DEFAULT_STAFF_SECRET, build_world  # noqa: E402

STAFF_PATHS = ["/staff/calls", "/staff/calls/" + "0" * 32, "/staff/events"]
FIXED_503 = {"detail": "staff access unavailable"}


def staff_refused(rows):
    return [r for r in rows if r.get("action") == "staff"]


@pytest.mark.parametrize("path", STAFF_PATHS)
@pytest.mark.parametrize("header", [None, "", "wrong-token", DEFAULT_STAFF_SECRET[:-1]])
def test_staff_routes_refuse_a_missing_or_wrong_token_and_audit_it(world, path, header):
    c = world.cs_as("console")  # the right peer, but no (or a wrong) staff token
    r = c.get(path, headers={} if header is None else {"X-Staff-Token": header})
    assert r.status_code == 403
    rows = staff_refused(world.audit_rows())
    assert rows and rows[-1]["outcome"] == "refused" and rows[-1]["reason"] == "forbidden"
    assert DEFAULT_STAFF_SECRET not in json.dumps(world.audit_rows()) + r.text


def test_console_request_with_the_staff_token_gets_200(world):
    call = world.start_call()
    assert world.console.get("/staff/calls").status_code == 200
    assert world.console.get(f"/staff/calls/{call['call_id']}").status_code == 200
    assert world.console.get("/staff/events").status_code == 200


def test_a_wrong_staff_secret_in_the_gateway_client_is_refused(tmp_path, monkeypatch):
    w = build_world(tmp_path / "w2", staff_secret="x" * 40, monkeypatch=monkeypatch)
    assert w.console.get("/staff/calls").status_code == 403


@pytest.mark.parametrize("content", [None, "short-token"])
def test_missing_or_short_token_file_gives_503_with_the_fixed_body(tmp_path, monkeypatch, content):
    w = build_world(tmp_path / "w2", staff_token_file=content, monkeypatch=monkeypatch)
    for path in STAFF_PATHS:
        r = w.console.get(path)
        assert r.status_code == 503 and r.json() == FIXED_503
        assert "short-token" not in r.text


def test_the_staff_token_is_in_no_body_frame_log_or_audit_row(world, caplog):
    caplog.set_level(0)
    call = world.start_call()
    for path in ("/staff/calls", f"/staff/calls/{call['call_id']}", "/staff/events"):
        assert world.console.get(path).status_code == 200
    assert world.cs_as("console").get("/staff/calls").status_code == 403  # also the refusal path
    seen = "\n".join(world.bodies) + json.dumps(world.audit_rows()) + "\n".join(r.getMessage() for r in caplog.records)
    assert DEFAULT_STAFF_SECRET not in seen


# 10. contract v1.4 ----------------------------------------------------------------------------------------------------

def test_v14_every_id_on_the_wire_is_a_json_string(world):
    gw = world.session()
    call = world.start_call()
    ids = [("me.user.id", gw.me["user"]["id"])]
    ids += [(f"calls[{i}].{k}", v) for i, c in enumerate(gw.get("/api/calls?state=live").json()["items"]) for k, v in c.items() if k == "id"]
    ids += [("detail.id", gw.get(f"/api/calls/{call['call_id']}").json()["id"])]
    ids += [(f"lines[{i}].id", l["id"]) for i, l in enumerate(gw.get("/api/lines").json()["items"])]
    assert len(ids) > 3
    assert [k for k, v in ids if not isinstance(v, str)] == []


def test_v14_me_nav_calls_path_is_wall(world):
    nav = world.session().me["nav"]
    assert next(n for n in nav if n["id"] == "calls")["path"] == "/wall"


# agreed shape: dev_banner is true exactly in the plain-HTTP loopback posture (this world's), false in the HTTPS posture
def test_v14_health_has_ok_and_dev_banner_without_a_session(world, tmp_path):
    r = world._client(world.gw, GW_ORIGIN).get("/api/health")
    assert r.status_code == 200
    must(r.json(), {"ok": bool, "dev_banner": bool}, world.notes)
    assert r.json()["dev_banner"] is True
    from fastapi.testclient import TestClient
    from synapse.console.app import create_app
    https = TestClient(create_app(data_dir=tmp_path / "https"), base_url="https://console.localhost:8900")
    assert https.get("/api/health").json() == {"ok": True, "dev_banner": False}

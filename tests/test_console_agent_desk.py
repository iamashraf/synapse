"""/api/agent/*: the agent desk proxy to call-state's /staff escalation routes (presence, offers, accept, decline, wrap-up)."""
import json
import logging

import httpx
import pytest

from console_fixtures import CARD, PW, SECRET, URL, Env
from synapse.console.calls_api import CallsConfig
from synapse.console.callstate_client import HttpCallState

EID = "a1b2c3d4e5f6"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJhZ2VudC1odW1hbi1hbm4ifQ.c2lnbmF0dXJlXzEyMzQ1Njc4OTA"
PAGE = "0123456789abcdef" * 2
HEARTBEAT = {"ok": True, "presence": "not_ready", "reason": "missed_offer"}
ACCEPTED = {"eid": EID, "state": "connecting", "token": JWT, "room": "call-" + "c" * 32, "identity": "agent-human-ann"}
ROUTES = [("PUT", "/api/agent/presence", {"state": "ready"}, "PUT", "/staff/presence"),
          ("POST", "/api/agent/heartbeat", {"page": PAGE}, "POST", "/staff/heartbeat"),
          ("POST", "/api/agent/leaving", {"page": PAGE}, "POST", "/staff/leaving"),
          ("GET", "/api/agent/escalations/offers", None, "GET", "/staff/escalations/offers"),
          ("GET", "/api/agent/escalations/mine", None, "GET", "/staff/escalations/mine"),
          ("POST", f"/api/agent/escalations/{EID}/accept", None, "POST", f"/staff/escalations/{EID}/accept"),
          ("POST", f"/api/agent/escalations/{EID}/decline", None, "POST", f"/staff/escalations/{EID}/decline"),
          ("POST", "/api/agent/wrapup", {"disposition": "resolved"}, "POST", "/staff/wrapup"),
          ("POST", f"/api/agent/escalations/{EID}/say", {"text": "Hello, how can I help?"}, "POST", f"/staff/escalations/{EID}/say"),
          ("POST", f"/api/agent/escalations/{EID}/end", None, "POST", f"/staff/escalations/{EID}/hand_back"),
          ("POST", f"/api/agent/escalations/{EID}/end-call", None, "POST", f"/staff/escalations/{EID}/end_call")]
AUDITED = {"/staff/presence": "agent.presence", f"/staff/escalations/{EID}/accept": "agent.accept",
           f"/staff/escalations/{EID}/decline": "agent.decline", "/staff/wrapup": "agent.wrapup", f"/staff/escalations/{EID}/say": "agent.say",
           f"/staff/escalations/{EID}/hand_back": "agent.end", f"/staff/escalations/{EID}/end_call": "agent.end_call",
           "/staff/escalations/mine": "agent.restore", "/staff/leaving": "agent.leaving"}


def desk_rows(env):
    return [x for x in env.audit.rows if x["action"].startswith("agent.")]


class Desk:
    """call-state's HTTP face for the /staff escalation routes; `answer` overrides the reply."""

    def __init__(self):
        self.seen, self.answer = [], None

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.seen.append((req.method, req.url.path, dict(req.headers), req.content))
        if self.answer:
            return self.answer(req)
        p = req.url.path
        if p.endswith("/accept"):
            return httpx.Response(200, json=ACCEPTED)
        if p.endswith("/decline"):
            return httpx.Response(200, json={"eid": EID, "state": "queued"})
        if p.endswith("/offers"):
            return httpx.Response(200, json={"offers": [{"eid": EID, "call_id": "c" * 32, "priority": "normal", "trigger": "caller_request",
                                                         "reason": "asked_for_person", "offer_expires": 1.0,
                                                         "summary": f"card {CARD} lost", "verification": f"verified: {CARD}"}]})
        if p.endswith("/wrapup"):
            return httpx.Response(200, json={"state": "ready", "disposition": "resolved"})
        if p.endswith("/presence"):
            return httpx.Response(200, json={"state": "ready"})
        if p.endswith("/heartbeat"):
            return httpx.Response(200, json=HEARTBEAT)
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def desk(tmp_path):
    d = Desk()
    http = httpx.AsyncClient(base_url=URL, transport=httpx.MockTransport(d.handler))
    d.env = Env(tmp_path, calls=CallsConfig(client=HttpCallState(URL, http, staff_token=SECRET)))
    return d


def send(c, m, p, body, headers=None):
    return c.request(m, p, json=body, headers={**c.h, **(headers or {})})


@pytest.mark.parametrize("m,p,body,um,up", ROUTES)
def test_proxies_with_the_gateway_token_and_the_session_user_never_the_browser_one(desk, m, p, body, um, up):
    r = send(desk.env.agent, m, p, body, {"X-Staff-Id": "agent-0099", "X-Staff-Token": "x" * 40})
    assert r.status_code == 200, r.text
    (sm, sp, h, content), = desk.seen
    assert (sm, sp) == (um, up)
    assert h["x-staff-token"] == SECRET and h["x-staff-id"] == "agent-0001"
    assert (json.loads(content) if content else None) == body


def test_accept_returns_the_token_untouched_and_never_records_it(desk, caplog):
    caplog.set_level(logging.DEBUG)
    r = send(desk.env.agent, "POST", f"/api/agent/escalations/{EID}/accept", None)
    assert r.json() == ACCEPTED
    rows = desk_rows(desk.env)
    assert [(x["action"], x["outcome"]) for x in rows] == [("agent.accept", "attempt"), ("agent.accept", "success")]
    assert JWT not in json.dumps(rows) and JWT not in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("m,p,body,um,up", ROUTES)
def test_audit_rows_only_for_the_state_changes(desk, m, p, body, um, up):
    send(desk.env.agent, m, p, body)
    rows = desk_rows(desk.env)
    want = AUDITED.get(up)
    assert [x["action"] for x in rows] == ([want, want] if want else [])
    assert all(x["actor"] == desk.env.agent.staff_id and x["resource"] == p for x in rows)


def test_heartbeat_forwards_the_state_and_reason_and_nothing_else(desk):
    assert send(desk.env.agent, "POST", "/api/agent/heartbeat", None).json() == HEARTBEAT
    desk.answer = lambda req: httpx.Response(200, json={**HEARTBEAT, "token": "t" * 40, "user": "ann"})
    assert send(desk.env.agent, "POST", "/api/agent/heartbeat", None).json() == HEARTBEAT


@pytest.mark.parametrize("path", ["/api/agent/heartbeat", "/api/agent/leaving"])
def test_the_page_id_is_optional_and_a_bad_one_never_reaches_call_state(desk, path):
    c = desk.env.agent
    for body in ({"page": "x"}, {"page": PAGE.upper()}, {"page": PAGE, "user": "bob"}, {"page": 5}):
        assert send(c, "POST", path, body).status_code == 422
    assert desk.seen == []
    assert send(c, "POST", path, None).status_code == 200
    assert desk.seen[0][3] in (b"", b"null")


def test_leaving_answers_ok_and_nothing_else(desk):
    desk.answer = lambda req: httpx.Response(200, json={"ok": True, "token": "t" * 40, "user": "ann"})
    assert send(desk.env.agent, "POST", "/api/agent/leaving", None).json() == {"ok": True}


def test_the_heartbeat_reply_has_a_response_model():
    from synapse.console.agent_api import HeartbeatOut
    assert set(HeartbeatOut.model_fields) == {"ok", "presence", "reason"}


def test_a_keypad_class_reaches_the_desk_unchanged(desk):
    desk.answer = lambda req: httpx.Response(200, json={"offers": [{"eid": EID, "call_id": "c" * 32, "priority": "normal", "trigger": "account_locked",
                                                                     "reason": "account_locked", "offer_expires": 1.0, "summary": "",
                                                                     "verification": "Keypad misses: account locked"}]})
    o, = send(desk.env.agent, "GET", "/api/agent/escalations/offers", None).json()["offers"]
    assert o["verification"] == "Keypad misses: account locked"


def test_offers_summary_is_masked_again(desk):
    r = send(desk.env.agent, "GET", "/api/agent/escalations/offers", None)
    o, = r.json()["offers"]
    assert CARD not in r.text and o["verification"].startswith("verified:") and o["eid"] == EID and o["call_id"] == "c" * 32


@pytest.mark.parametrize("who", ["admin"])
@pytest.mark.parametrize("m,p,body,um,up", ROUTES)
def test_other_roles_are_refused_before_call_state(desk, who, m, p, body, um, up):
    r = send(getattr(desk.env, who), m, p, body)
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert desk.seen == []


@pytest.mark.parametrize("m,p,body,um,up", [r for r in ROUTES if r[0] != "GET"])
def test_csrf_is_enforced(desk, m, p, body, um, up):
    c = desk.env.agent
    r = c.request(m, p, json=body, headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_invalid"
    assert desk.seen == []


def test_bad_eid_and_bad_bodies_never_reach_call_state(desk):
    c = desk.env.agent
    assert send(c, "POST", "/api/agent/escalations/..%2Fx/accept", None).status_code == 404
    assert send(c, "POST", "/api/agent/escalations/ABCDEF123456/decline", None).status_code == 404
    assert send(c, "POST", "/api/agent/wrapup", {"disposition": "lost"}).status_code == 422
    assert send(c, "PUT", "/api/agent/presence", {"state": "ready", "x": 1}).status_code == 422
    assert desk.seen == []


@pytest.mark.parametrize("extra", [{"display_name": "Your bank manager"}, {"team": "Root"}, {"skills": ["cards"]}])
def test_the_desk_sets_its_state_only_never_its_name_team_or_skills(desk, extra):
    assert send(desk.env.agent, "PUT", "/api/agent/presence", {"state": "ready", **extra}).status_code == 422
    assert desk.seen == []


def test_call_state_refusal_passes_through_once_in_the_house_shape(desk):
    desk.answer = lambda req: httpx.Response(403, json={"error": {"code": "not_offered_to_you",
                                                                  "message": "This call is not offered to you.", "ref": "abc"}})
    r = send(desk.env.agent, "POST", f"/api/agent/escalations/{EID}/accept", None)
    e = r.json()["error"]
    assert r.status_code == 403 and e["code"] == "not_offered_to_you" and e["message"] == "This call is not offered to you."
    assert e["ref"] and len(desk.seen) == 1
    assert [x["outcome"] for x in desk_rows(desk.env)] == ["attempt", "refused"]


@pytest.mark.parametrize("answer,code", [
    (httpx.Response(409, json={"error": {"code": "made_up", "message": "pin 1234", "ref": "x"}}), "dependency_down"),
    (httpx.Response(422, json={"detail": "invalid request"}), "dependency_down"),
    (httpx.Response(404, json={"detail": "Not Found"}), "dependency_down"),
    (httpx.Response(403, json={"detail": "forbidden"}), "not_configured"),
])
def test_anything_else_maps_like_the_staff_reads(desk, answer, code):
    desk.answer = lambda req: answer
    r = send(desk.env.agent, "POST", f"/api/agent/escalations/{EID}/decline", None)
    assert r.status_code == 503 and r.json()["error"]["code"] == code and "1234" not in r.text


def test_timeouts_and_no_call_state(desk, tmp_path):
    def slow(req):
        raise httpx.ReadTimeout("slow")
    desk.answer = slow
    r = send(desk.env.agent, "GET", "/api/agent/escalations/offers", None)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    bare = Env(tmp_path / "bare")
    r = send(bare.agent, "POST", "/api/agent/heartbeat", None)
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"


def test_a_write_lost_after_it_was_sent_is_outcome_unknown_not_down(desk):
    def slow(req):
        raise httpx.ReadTimeout("slow")
    desk.answer = slow
    r = send(desk.env.agent, "PUT", "/api/agent/presence", {"state": "available"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown"


SAY = f"/api/agent/escalations/{EID}/say"


def test_say_strips_control_characters_before_call_state(desk):
    r = send(desk.env.agent, "POST", SAY, {"text": "  hi\x00 there\x07\x1b[31m\u200b ok\x7f  "})
    assert r.status_code == 200
    assert json.loads(desk.seen[0][3]) == {"text": "hi there[31m ok"}


@pytest.mark.parametrize("body", [{"text": ""}, {"text": " \x00\x07 "}, {"text": "x" * 1001}, {"text": 5}, {"text": "a", "x": 1}, {}])
def test_say_bad_bodies_are_422_without_echo(desk, body):
    r = send(desk.env.agent, "POST", SAY, body)
    assert r.status_code == 422 and desk.seen == []
    assert "xxxx" not in r.text and "\x00" not in r.text


def test_say_a_card_number_is_not_echoed_in_errors_or_logs_or_audit(desk, caplog):
    caplog.set_level(logging.DEBUG)
    desk.answer = lambda req: httpx.Response(409, json={"error": {"code": "conflict", "message": "The request conflicts with the current state.", "ref": "x"}})
    r = send(desk.env.agent, "POST", SAY, {"text": f"my card is {CARD}"})
    assert CARD not in r.text and CARD not in caplog.text and CARD not in json.dumps(desk_rows(desk.env))


def test_say_for_an_escalation_the_agent_does_not_own_is_call_states_refusal(desk):
    desk.answer = lambda req: httpx.Response(409, json={"error": {"code": "conflict", "message": "The request conflicts with the current state.", "ref": "x"}})
    r = send(desk.env.agent, "POST", SAY, {"text": "hello"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert [x["outcome"] for x in desk_rows(desk.env)] == ["attempt", "refused"]
    assert all(x["action"] == "agent.say" for x in desk_rows(desk.env))


def test_say_audit_rows_carry_no_text(desk):
    send(desk.env.agent, "POST", SAY, {"text": "secret words"})
    assert "secret words" not in json.dumps(desk_rows(desk.env))


def test_say_bad_eid_is_404(desk):
    assert send(desk.env.agent, "POST", "/api/agent/escalations/..%2Fx/say", {"text": "hi"}).status_code == 404
    assert desk.seen == []


END = f"/api/agent/escalations/{EID}/end"


def test_end_forwards_to_hand_back_and_writes_attempt_then_ok_rows(desk):
    desk.answer = lambda req: httpx.Response(200, json={"eid": EID, "state": "returned"})
    r = send(desk.env.agent, "POST", END, None)
    assert r.status_code == 200 and r.json() == {"eid": EID, "state": "returned"}
    assert [x["outcome"] for x in desk_rows(desk.env)] == ["attempt", "success"]
    assert all(x["action"] == "agent.end" for x in desk_rows(desk.env))


def test_end_for_an_escalation_the_agent_does_not_own_is_call_states_refusal(desk):
    desk.answer = lambda req: httpx.Response(409, json={"error": {"code": "conflict", "message": "The request conflicts with the current state.", "ref": "x"}})
    r = send(desk.env.agent, "POST", END, None)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"
    assert [x["outcome"] for x in desk_rows(desk.env)] == ["attempt", "refused"]


def test_end_bad_eid_is_404(desk):
    assert send(desk.env.agent, "POST", "/api/agent/escalations/..%2Fx/end", None).status_code == 404
    assert desk.seen == []


@pytest.mark.parametrize("action", ["say", "end", "accept"])
@pytest.mark.parametrize("eid", ["media%3F", "x%23", "..%2Fx"])
def test_eids_that_would_change_the_upstream_path_are_404_and_forward_nothing(desk, action, eid):
    body = {"text": "hi"} if action == "say" else None
    r = send(desk.env.agent, "POST", f"/api/agent/escalations/{eid}/{action}", body)
    assert r.status_code == 404 and desk.seen == []


MINE = "/api/agent/escalations/mine"
OPEN = {"open": {"eid": EID, "call_id": "c" * 32, "state": "live", "token": JWT, "ws_url": "ws://call.localhost:9980"}, "presence": "on_call"}


def test_mine_returns_the_restore_body_untouched_and_never_records_the_token(desk, caplog):
    caplog.set_level(logging.DEBUG)
    desk.answer = lambda req: httpx.Response(200, json=OPEN)
    r = send(desk.env.agent, "GET", MINE, None)
    assert r.status_code == 200 and r.json() == OPEN
    rows = desk_rows(desk.env)
    assert [(x["action"], x["outcome"]) for x in rows] == [("agent.restore", "attempt"), ("agent.restore", "success")]
    assert JWT not in json.dumps(rows) and JWT not in caplog.text and SECRET not in caplog.text


def test_mine_none_open_is_200_open_null(desk):
    desk.answer = lambda req: httpx.Response(200, json={"open": None, "presence": None})
    r = send(desk.env.agent, "GET", MINE, None)
    assert r.status_code == 200 and r.json() == {"open": None, "presence": None}


def test_mine_without_a_session_is_401_and_forwards_nothing(desk):
    from fastapi.testclient import TestClient
    r = TestClient(desk.env.app, base_url=desk.env.agent.base_url).get(MINE)
    assert r.status_code == 401 and desk.seen == []


TARGETS = f"/api/agent/escalations/{EID}/transfer-targets"
XFER = f"/api/agent/escalations/{EID}/transfer"
QUEUES = {"queues": [{"qid": "specialists", "name": "Specialists", "open": True, "staffed": True},
                     {"qid": "billing", "name": "Billing", "open": False, "staffed": False}]}
MOVED = {"eid": "f" * 12, "state": "queued", "qid": "specialists", "name": "Specialists"}


def xfer_rows(env):
    return [x for x in env.audit.rows if x["action"] == "agent.transfer"]


def refuse(code, status=409, message="pin 1234"):
    return lambda req: httpx.Response(status, json={"error": {"code": code, "message": message, "ref": "r1"}})


def test_transfer_targets_proxy_the_queue_list_unaudited(desk):
    desk.answer = lambda req: httpx.Response(200, json={**QUEUES, "extra": "x"})
    r = send(desk.env.agent, "GET", TARGETS, None, {"X-Staff-Id": "agent-0099"})
    assert r.status_code == 200 and r.json() == QUEUES
    (m, p, h, _), = desk.seen
    assert (m, p, h["x-staff-id"]) == ("GET", f"/staff/escalations/{EID}/transfer_targets", "agent-0001")
    assert xfer_rows(desk.env) == []


@pytest.mark.parametrize("body", [
    {"queues": [{"qid": "BAD qid", "name": "x", "open": True, "staffed": True}]},
    {"queues": [{"qid": "q", "name": "x" * 65, "open": True, "staffed": True}]},
    {"queues": [{"qid": "q", "name": "x", "open": "yes", "staffed": True}]},
    {"queues": [{"qid": f"q{i}", "name": "x", "open": True, "staffed": True} for i in range(21)]},
    {"nothing": []},
])
def test_transfer_targets_a_bad_shape_is_503(desk, body):
    desk.answer = lambda req: httpx.Response(200, json=body)
    r = send(desk.env.agent, "GET", TARGETS, None)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"


def test_transfer_moves_the_call_audited_by_escalation(desk, caplog):
    caplog.set_level(logging.DEBUG)
    desk.answer = lambda req: httpx.Response(200, json=MOVED)
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"}, {"X-Staff-Id": "agent-0099"})
    assert r.status_code == 200 and r.json() == MOVED
    (m, p, h, content), = desk.seen
    assert (m, p, h["x-staff-id"], json.loads(content)) == ("POST", f"/staff/escalations/{EID}/transfer", "agent-0001", {"qid": "specialists"})
    rows = xfer_rows(desk.env)
    assert [(x["outcome"], x["reason"]) for x in rows] == [("attempt", "ok"), ("success", "transferred")]
    assert all(x["resource"] == f"esc:{EID}" and x["actor"] == desk.env.agent.staff_id for x in rows)
    assert "Specialists" not in json.dumps(rows) and "specialists" not in json.dumps(rows)


@pytest.mark.parametrize("body", [{"qid": "specialists", "x": 1}, {"qid": "Bad Queue"}, {"qid": "q" * 33}, {"qid": 5}, {}])
def test_transfer_a_bad_body_is_422_and_reaches_nothing(desk, body):
    r = send(desk.env.agent, "POST", XFER, body)
    assert r.status_code == 422 and desk.seen == [] and xfer_rows(desk.env) == []


@pytest.mark.parametrize("path", [TARGETS, XFER])
@pytest.mark.parametrize("eid", ["ABCDEF123456", "..%2Fx", "x%23"])
def test_transfer_a_bad_eid_is_404_and_reaches_nothing(desk, path, eid):
    m = "GET" if path == TARGETS else "POST"
    r = send(desk.env.agent, m, path.replace(EID, eid), {"qid": "specialists"} if m == "POST" else None)
    assert r.status_code == 404 and desk.seen == []


@pytest.mark.parametrize("code,status,text", [
    ("bad_target", 422, "That queue cannot take a transfer."),
    ("target_unavailable", 409, "That queue cannot take the call right now."),
    ("transfer_limit", 409, "This call cannot be transferred again."),
    ("transfer_rate_limited", 429, "Too many transfers. Try again in a minute."),
])
def test_transfer_refusals_carry_the_code_and_the_consoles_own_text(desk, code, status, text):
    desk.answer = refuse(code, status=400)
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    e = r.json()["error"]
    assert (r.status_code, e["code"], e["message"]) == (status, code, text) and "1234" not in r.text
    assert [(x["outcome"], x["reason"]) for x in xfer_rows(desk.env)] == [("attempt", "ok"), ("refused", "denied")]


def test_transfer_targets_refusal_passes_the_code_through(desk):
    desk.answer = refuse("conflict")
    r = send(desk.env.agent, "GET", TARGETS, None)
    assert r.status_code == 409 and r.json()["error"]["code"] == "conflict" and "1234" not in r.text


def test_transfer_down_writes_a_failure_row_on_the_escalation(desk):
    desk.answer = lambda req: httpx.Response(500, json={"detail": "pin 1234"})
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and "1234" not in r.text
    assert [(x["outcome"], x["reason"], x["resource"]) for x in xfer_rows(desk.env)] == [
        ("attempt", "ok", f"esc:{EID}"), ("failure", "upstream_down", f"esc:{EID}")]


def test_transfer_without_call_state_is_503_not_configured(tmp_path):
    bare = Env(tmp_path / "bare")
    r = send(bare.agent, "POST", XFER, {"qid": "specialists"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"


def test_transfer_rate_limit_is_the_consoles_own_and_below_call_states(desk):
    desk.answer = lambda req: httpx.Response(200, json=MOVED)
    codes = [send(desk.env.agent, "POST", XFER, {"qid": "specialists"}).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429] and len(desk.seen) == 5
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    e = r.json()["error"]
    assert (e["code"], e["message"]) == ("transfer_rate_limited", "Too many transfers. Try again in a minute.")
    assert r.headers["retry-after"] == "60"
    assert xfer_rows(desk.env)[-1]["outcome"] == "denied" and xfer_rows(desk.env)[-1]["reason"] == "rate_limit"


REPEAT = {"eid": EID, "state": "transferred", "qid": "specialists", "name": "Specialists"}


def test_a_repeat_after_the_new_row_ended_is_call_states_transferred_answer(desk):
    desk.answer = lambda req: httpx.Response(200, json=REPEAT)
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    assert r.status_code == 200 and r.json() == REPEAT
    assert [(x["outcome"], x["reason"]) for x in xfer_rows(desk.env)] == [("attempt", "ok"), ("success", "transferred")]


def test_a_conflict_is_a_conflict_with_no_second_read(desk):
    desk.answer = refuse("conflict")
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    e = r.json()["error"]
    assert (r.status_code, e["code"], e["message"]) == (409, "conflict", "This call cannot be transferred right now.")
    assert len(desk.seen) == 1 and "1234" not in r.text
    assert [(x["outcome"], x["reason"]) for x in xfer_rows(desk.env)] == [("attempt", "ok"), ("refused", "denied")]


@pytest.mark.parametrize("answer", [
    lambda req: httpx.Response(200, json={"eid": "nope", "state": "queued", "qid": "specialists", "name": "x"}),
    lambda req: httpx.Response(200, json={**MOVED, "state": "live"}),
    lambda req: httpx.Response(200, text="not json"),
    lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow")),
])
def test_an_answer_lost_after_call_state_may_have_acted_is_outcome_unknown(desk, answer):
    desk.answer = answer
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    e = r.json()["error"]
    assert (r.status_code, e["code"]) == (503, "outcome_unknown") and "safe" in e["message"]
    assert [(x["outcome"], x["reason"]) for x in xfer_rows(desk.env)] == [("attempt", "ok"), ("failure", "outcome unknown")]


def test_call_states_own_transfer_rate_limit_carries_retry_after(desk):
    desk.answer = refuse("transfer_rate_limited", status=429)
    r = send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    assert r.status_code == 429 and r.headers["retry-after"] == "60"


def test_transfer_rate_limit_is_per_session(desk):
    desk.answer = lambda req: httpx.Response(200, json=MOVED)
    for _ in range(5):
        send(desk.env.agent, "POST", XFER, {"qid": "specialists"})
    other = desk.env.session("ann")
    assert send(other, "POST", XFER, {"qid": "specialists"}).status_code == 200


def test_transfer_targets_down_rows_name_desk_transfer(desk):
    desk.answer = lambda req: httpx.Response(500)
    assert send(desk.env.agent, "GET", TARGETS, None).status_code == 503
    assert [x["action"] for x in desk.env.audit.rows if x["outcome"] == "failure"] == ["desk.transfer"]


@pytest.mark.parametrize("who", ["sup", "admin", "su"])
@pytest.mark.parametrize("m,path", [("GET", TARGETS), ("POST", XFER)])
def test_transfer_other_roles_are_refused_before_call_state(desk, who, m, path):
    if who == "su":
        desk.env.app.state.ctx.users.add_user("su", PW, "superuser")
    c = desk.env.session("su") if who == "su" else getattr(desk.env, who)
    r = send(c, m, path, {"qid": "specialists"} if m == "POST" else None)
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert desk.seen == []


def test_only_the_agent_role_holds_desk_transfer():
    from synapse.console.routes_table import ROLE_PERMISSIONS
    assert [r for r, p in ROLE_PERMISSIONS.items() if "desk.transfer" in p] == ["agent"]


def test_transfer_csrf_is_enforced(desk):
    r = desk.env.agent.request("POST", XFER, json={"qid": "specialists"}, headers={"X-CSRF-Token": "wrong"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_invalid" and desk.seen == []


def test_offers_keep_transferred_from_masked(desk):
    desk.answer = lambda req: httpx.Response(200, json={"offers": [{"eid": EID, "call_id": "c" * 32, "priority": "normal", "trigger": "transfer",
                                                                     "reason": "asked_for_person", "offer_expires": 1.0, "summary": "", "verification": "",
                                                                     "kind": "chat", "transferred_from": f"General {CARD}"}]})
    o, = send(desk.env.agent, "GET", "/api/agent/escalations/offers", None).json()["offers"]
    assert o["trigger"] == "transfer" and o["transferred_from"].startswith("General") and CARD not in o["transferred_from"]


DONE = {"eid": EID, "call_id": "c" * 32, "state": "wrap_up", "kind": "voice", "token": None, "transferred": True}


def test_mine_keeps_the_transfer_keys(desk):
    desk.answer = lambda req: httpx.Response(200, json={"open": {**DONE, "transferred_to": "Specialists"}, "presence": "wrap_up"})
    o = send(desk.env.agent, "GET", MINE, None).json()["open"]
    assert (o["transferred"], o["transferred_to"]) == (True, "Specialists")


TABS = "Too many console tabs are open for this sign-in. Close some and try again."


def test_eight_tabs_of_beats_and_leavings_spend_none_of_the_shared_budget(desk):
    """8 tabs beat every 15 s: 32 beats a minute, and all 8 may close at once."""
    a = desk.env.agent
    assert [send(a, "POST", "/api/agent/heartbeat", {"page": PAGE}).status_code for _ in range(32)] == [200] * 32
    assert [send(a, "POST", "/api/agent/leaving", {"page": PAGE}).status_code for _ in range(8)] == [200] * 8
    assert [send(a, "PUT", "/api/agent/presence", {"state": "ready"}).status_code for _ in range(30)] == [200] * 30


def test_a_post_burst_does_not_block_the_beats(desk):
    a = desk.env.agent
    assert [send(a, "PUT", "/api/agent/presence", {"state": "ready"}).status_code for _ in range(31)][-1] == 429
    assert send(a, "POST", "/api/agent/heartbeat", {"page": PAGE}).status_code == 200
    assert send(a, "POST", "/api/agent/leaving", {"page": PAGE}).status_code == 200


@pytest.mark.parametrize("path,limit", [("/api/agent/heartbeat", 40), ("/api/agent/leaving", 10)])
def test_beats_and_leavings_have_their_own_bound(desk, path, limit):
    a = desk.env.agent
    codes = [send(a, "POST", path, {"page": PAGE}).status_code for _ in range(limit + 1)]
    assert codes == [200] * limit + [429] and len(desk.seen) == limit
    r = send(a, "POST", path, {"page": PAGE})
    assert (r.json()["error"]["code"], r.json()["error"]["message"], r.headers["retry-after"]) == ("rate_limited", TABS, "60")
    assert (desk.env.audit.rows[-1]["outcome"], desk.env.audit.rows[-1]["reason"]) == ("denied", "rate_limit")

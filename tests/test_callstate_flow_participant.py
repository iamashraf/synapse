"""The participant check on the flow routes and the transcript route: the same rule as /record (reads) and /handoff (writes)."""
import pytest

from test_callstate_flow_routes import env, new, to_lost_card, url, w  # noqa: F401

READS = [("GET", "/flow", None), ("GET", "/flow/graph", None)]
WRITES = [("POST", "/flow/event", {"event": "yes", "from_step": "x", "seq": 0}), ("POST", "/flow/turn", None),
          ("POST", "/flow/entered", {"step": "x"}), ("POST", "/flow/spoken", {"step": "x", "interrupted": False, "chars": 1}),
          ("POST", "/flow/hold", {"reason": "hold_limit"}),
          ("POST", "/transcript", {"who": "caller", "text": "hi", "seq": 0})]


def send(c, call, m, tail, body, headers):
    return c.request(m, url(call, tail), json=body, headers=headers)


def hdrs(call, sid):
    h = w(call)
    h.pop("X-Caller-Sid")
    return {**h, **({"X-Caller-Sid": sid} if sid is not None else {})}


@pytest.mark.parametrize("m,tail,body", READS + WRITES)
@pytest.mark.parametrize("sid", [None, "PA_other"])
def test_wrong_or_absent_sid_is_refused_like_the_other_routes(env, m, tail, body, sid):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    ref_m, ref_tail = ("GET", "/record") if m == "GET" else ("POST", "/handoff")
    ref_body = None if m == "GET" else {"to": "lost_card"}
    # the reference is a second call in the same state, so a rebind on the first does not matter
    ref = new(c)
    to_lost_card(c, ref)
    want = send(c, ref, ref_m, ref_tail, ref_body, hdrs(ref, sid))
    got = send(c, call, m, tail, body, hdrs(call, sid))
    assert want.status_code in (403, 409)
    assert (got.status_code, got.json()) == (want.status_code, want.json())


@pytest.mark.parametrize("m,tail,body", READS + WRITES)
def test_right_sid_passes_the_check(env, m, tail, body):
    _, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    r = send(c, call, m, tail, body, hdrs(call, "PA_first"))
    assert r.status_code not in (403, 409) or r.json().get("detail") not in (
        "caller sid required", "caller sid mismatch", "reverify", "caller not joined")


def test_a_wrong_sid_write_drops_verification_and_a_read_does_not(env):
    app, c, _, _ = env
    call = new(c)
    to_lost_card(c, call)
    assert send(c, call, "GET", "/flow", None, hdrs(call, "PA_other")).status_code == 403
    assert app.state.calls[call["call_id"]]["state"] == "verified"
    assert send(c, call, "POST", "/flow/turn", None, hdrs(call, "PA_other")).status_code == 409
    assert app.state.calls[call["call_id"]]["state"] == "unverified"


def test_not_joined_is_refused_409(env):
    app, c, _, _ = env
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    for m, tail, body in READS + WRITES:
        r = send(c, call, m, tail, body, hdrs(call, "PA_first"))
        assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"}), tail


def chat_call(c, app):
    call = c.post("/calls", json={"channel": "chat"}).json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    return call


@pytest.mark.parametrize("m,tail,body", [("GET", "/state", None), ("GET", "/flow", None), ("POST", "/handoff", {"to": "lost_card"})])
def test_chat_call_without_a_sid_passes_the_caller_check(env, m, tail, body):
    app, c, _, _ = env
    call = chat_call(c, app)
    r = send(c, call, m, tail, body, hdrs(call, None))
    assert r.status_code not in (403, 409) or r.json().get("detail") not in ("caller not joined", "caller sid required")


@pytest.mark.parametrize("m,tail,body", [("GET", "/state", None), ("GET", "/flow", None), ("POST", "/handoff", {"to": "lost_card"})])
def test_voice_call_without_a_sid_is_still_refused(env, m, tail, body):
    app, c, _, _ = env
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    r = send(c, call, m, tail, body, hdrs(call, None))
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"})


CHAT_ROUTES = [("POST", "/joined", {"agent": "front_door"}), ("POST", "/action/list_cards", {"card": "card-1"}),
               ("POST", "/action/connector_call", {"tool": "lookup_crm", "req": "0" * 32})]


@pytest.mark.parametrize("m,tail,body", CHAT_ROUTES)
def test_chat_call_without_a_sid_passes_joined_action_and_connector(env, m, tail, body):
    app, c, _, _ = env
    call = chat_call(c, app)
    r = send(c, call, m, tail, body, hdrs(call, None))
    assert r.status_code not in (403, 409) or r.json().get("detail") not in ("caller not joined", "caller sid required")


@pytest.mark.parametrize("channel", ["voice", "chat+voice"])
@pytest.mark.parametrize("m,tail,body", CHAT_ROUTES)
def test_voice_and_chat_voice_without_a_sid_are_refused_on_joined_action_and_connector(env, channel, m, tail, body):
    app, c, _, _ = env
    call = c.post("/calls").json()
    call["worker_token"] = app.state.calls[call["call_id"]]["worker_token"]
    app.state.calls[call["call_id"]]["channel"] = channel
    r = send(c, call, m, tail, body, hdrs(call, None))
    assert (r.status_code, r.json()) == (409, {"detail": "caller not joined"})

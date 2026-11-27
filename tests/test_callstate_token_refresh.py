"""POST /calls/{id}/token: a fresh room token for the caller of a live voice call (ADR 0096)."""
import base64
import json

from synapse.callstate.limits import InMemoryCallLimiter
from test_callstate_chat_channel import LK
from test_callstate_store import client, make_app


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def claims(token):
    c = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))
    return {k: v for k, v in c.items() if k not in ("exp", "nbf", "iat", "jti")}


def fresh(app, call, token=None):
    return client(app).post(f"/calls/{call['call_id']}/token", headers={"X-Keypad-Token": call["keypad_token"] if token is None else token})


def test_a_live_voice_call_gets_a_token_with_the_same_identity_and_grants(tmp_path):
    app = make_app(tmp_path)
    call = client(app).post("/calls").json()
    r = fresh(app, call)
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"token", "livekit"} and claims(body["token"]) == claims(call["token"])
    assert claims(body["token"])["sub"] == f"caller-{call['call_id']}"


def test_a_chat_voice_call_gets_one_and_a_chat_call_gets_the_unknown_answer(tmp_path):
    app = make_app(tmp_path, dispatcher=LK())
    chat = client(app).post("/calls", json={"channel": "chat"}).json()
    unknown = client(app).post("/calls/" + "0" * 32 + "/token", headers={"X-Keypad-Token": "x"})
    r = fresh(app, chat)
    assert (r.status_code, r.json()) == (unknown.status_code, unknown.json()) == (404, {"detail": "Not Found"})
    client(app).post(f"/calls/{chat['call_id']}/voice-leg", headers={"X-Keypad-Token": chat["keypad_token"]})
    assert fresh(app, chat).status_code == 200


def test_an_ended_call_answers_like_an_unknown_one_and_is_never_rate_limited(tmp_path):
    app = make_app(tmp_path)
    call = client(app).post("/calls").json()
    client(app).post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    unknown = client(app).post("/calls/" + "0" * 32 + "/token", headers={"X-Keypad-Token": "x"})
    answers = {(r.status_code, r.text) for r in (fresh(app, call) for _ in range(8))}
    assert answers == {(unknown.status_code, unknown.text)}


def test_a_wrong_or_missing_keypad_token_is_refused(tmp_path):
    app = make_app(tmp_path)
    call = client(app).post("/calls").json()
    other = client(app).post("/calls").json()
    assert fresh(app, call, other["keypad_token"]).status_code == 403
    assert fresh(app, call, "").status_code == 403


def test_refreshes_are_rate_limited_per_call(tmp_path):
    app = make_app(tmp_path)
    call, other = client(app).post("/calls").json(), client(app).post("/calls").json()
    codes = [fresh(app, call).status_code for _ in range(6)]
    assert codes == [200] * 5 + [429] and fresh(app, call).headers["Retry-After"]
    assert fresh(app, other).status_code == 200  # another call has its own budget


def test_a_refresh_never_counts_as_a_new_live_call_and_never_extends_an_unjoined_one(tmp_path):
    clock = Clock()
    lim = InMemoryCallLimiter(100, 60.0, 100, 1800.0, 100, 2, token_ttl=60)
    app = make_app(tmp_path, limiter=lim, clock=clock)
    call = client(app).post("/calls").json()
    client(app).post("/calls")  # the client's second and last live call
    for _ in range(5):
        assert fresh(app, call).status_code == 200
    assert len(lim._live) == 2
    clock.t += 59
    assert fresh(app, call).status_code == 429  # the budget, not the limiter
    clock.t += 2  # the unjoined call's token life from its creation has passed
    assert fresh(app, call).status_code == 404 and app.state.calls[call["call_id"]]["state"] == "ended"


def test_no_token_reaches_the_audit_file(tmp_path):
    app = make_app(tmp_path)
    call = client(app).post("/calls").json()
    token = fresh(app, call).json()["token"]
    text = (tmp_path / "audit.jsonl").read_text()
    assert token not in text and call["keypad_token"] not in text  # the decision row is the policy chain's (P3r)


def test_a_refresh_writes_an_attempt_and_an_outcome_row_and_a_refusal_closes_its_attempt(tmp_path):
    """A refresh mints a token, so it is state-changing like staff.escalation_mine: every attempt has its outcome."""
    from test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    app = make_app(tmp_path, audit_chain=chain)
    call = client(app).post("/calls").json()
    assert [fresh(app, call).status_code for _ in range(6)] == [200] * 5 + [429]
    client(app).post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})
    assert fresh(app, call).status_code == 404
    rows = [(r["kind"], r["decision"]) for r in chain_rows(chain, action="call.token_refresh")]
    assert rows == [("attempt", "allow"), ("outcome", "ok")] * 5 + [("attempt", "allow"), ("outcome", "error")] * 2


def test_every_state_changing_caller_route_closes_its_attempt(tmp_path):
    """The outcome row is the caller gate's, so chat-leg and voice forget (already state-changing) close theirs too."""
    from test_callstate_policy import chain_rows, make_chain
    chain = make_chain(tmp_path)
    app = make_app(tmp_path, audit_chain=chain, dispatcher=LK())
    call = client(app).post("/calls").json()
    h = {"X-Keypad-Token": call["keypad_token"]}
    assert client(app).post(f"/calls/{call['call_id']}/chat-leg", headers=h).status_code == 200
    assert client(app).post(f"/calls/{call['call_id']}/voice/forget", headers=h).status_code == 409  # not verified
    for action, last in (("call.chat_leg", "ok"), ("call.voice_forget", "error")):
        assert [(r["kind"], r["decision"]) for r in chain_rows(chain, action=action)] == [("attempt", "allow"), ("outcome", last)]

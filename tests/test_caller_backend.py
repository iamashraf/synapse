"""The caller page's call-state routes (B2 export, B3 voice forget, B5 chat-leg, B9 tier in the state frame, B10 feedback),
driven through the real customer gateway into a real call-state app. Each test names its mutant (CM#) in the docstring."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse.callstate.app import create_app as create_callstate
from synapse.customer.app import create_app as create_gateway

ORIGIN = "http://help.localhost:8901"
H = {"Origin": ORIGIN, "X-Synapse-Customer": "1", "Content-Type": "application/json"}
CARD, PIN = "4111111111111111", "4821"


class Dispatcher:
    def __init__(self):
        self.meta = []

    def dispatch(self, agent_name, room, metadata):
        pass

    def set_room_metadata(self, room, metadata):
        self.meta.append(metadata)


class Env:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CALL_ALLOWED_ORIGINS", f"{ORIGIN},http://127.0.0.1:8800")
        self.disp = Dispatcher()
        self.cs = create_callstate(dispatcher=self.disp, audit_path=str(tmp_path / "audit.jsonl"), state_db=str(tmp_path / "s.db"))
        self.up = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.cs), base_url="http://127.0.0.1:8800")
        self.gw = create_gateway(upstream=self.up, origin=ORIGIN, feedback_file=tmp_path / "fb.jsonl", insecure_loopback_cookies=True)
        self.c = TestClient(self.gw, base_url=ORIGIN, raise_server_exceptions=False)
        self.audit = tmp_path / "audit.jsonl"

    def start(self, channel="chat", client=None):
        r = (client or self.c).post("/customer/session", json={"line": "main", "channel": channel}, headers=H)
        assert r.status_code == 200, r.text
        return next(iter(self.cs.state.calls))

    def call(self, cid=None):
        return self.cs.state.calls[cid or next(iter(self.cs.state.calls))]

    def rows(self):
        return [json.loads(l) for l in self.audit.read_text().splitlines()] if self.audit.exists() else []


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def direct(env, method, path, token="", **kw):
    """A call straight at call-state with a chosen keypad token (what a hostile peer on the network could try)."""
    return TestClient(env.cs, base_url="http://127.0.0.1:8800", headers={"Origin": ORIGIN}).request(
        method, path, headers={"X-Keypad-Token": token} if token else {}, **kw)


ROUTES = (("GET", "/transcript/export", None), ("POST", "/chat-leg", {}),
          ("POST", "/feedback", {"rating": 5}))


@pytest.mark.parametrize("method,suffix,body", ROUTES)
def test_no_token_or_a_wrong_token_is_refused(env, method, suffix, body):
    """CM1: a route accepts a request without the call's keypad token (gate removed)."""
    cid = env.start()
    env.call(cid)["transcript"] = [{"seq": 0, "at": "t", "who": "caller", "text": "hello", "final": True}]
    second = TestClient(env.gw, base_url=ORIGIN, raise_server_exceptions=False)  # a second call: its token must not open the first
    assert second.post("/customer/session", json={"line": "main", "channel": "chat"}, headers=H).status_code == 200
    other = env.call(next(c for c in env.cs.state.calls if c != cid))["keypad_token"]
    for tok in ("", "KPT-wrong", "x" * 300):
        r = direct(env, method, f"/calls/{cid}{suffix}", tok, **({"json": body} if body is not None else {}))
        assert r.status_code == 403 and "hello" not in r.text, (tok[:6], r.status_code)
    assert direct(env, method, f"/calls/nope{suffix}", "KPT-wrong", **({"json": body} if body is not None else {})).status_code == 404
    r = direct(env, method, f"/calls/{cid}{suffix}", other, **({"json": body} if body is not None else {}))
    assert r.status_code == 403 and "hello" not in r.text


def test_export_is_masked_and_both_channels_in_order(env):
    """CM2: a caller-visible transcript line is unmasked (the export trusts the stored text)."""
    cid = env.start("chat")
    env.call(cid)["transcript"] = [  # written past add_line on purpose: the export must mask on its own
        {"seq": 0, "at": "t", "who": "caller", "text": f"my pin is {PIN} card {CARD}", "final": True, "channel": "chat"},
        {"seq": 1, "at": "t", "who": "agent", "text": "Thanks, how can I help?", "final": True},
        {"seq": 2, "at": "t", "who": "caller", "text": "still typing", "final": False}]
    r = env.c.get("/customer/transcript")
    assert r.status_code == 200 and r.headers["content-disposition"].startswith("attachment")
    assert PIN not in r.text and CARD not in r.text and "4111" not in r.text and "still typing" not in r.text
    assert r.text.index("Caller:") < r.text.index("Assistant:") and "Thanks, how can I help?" in r.text
    assert any(x["action"] == "transcript_export" for x in env.rows())  # audited
    assert PIN not in env.audit.read_text()


def test_export_after_the_call_ended_still_works(env):
    cid = env.start("chat")
    env.call(cid)["transcript"] = [{"seq": 0, "at": "t", "who": "caller", "text": "hi", "final": True}]
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    assert env.call(cid)["state"] == "ended"
    # the gateway session is over, so ask call-state with the call's own token
    r = direct(env, "GET", f"/calls/{cid}/transcript/export", env.call(cid)["keypad_token"])
    assert r.status_code == 200 and "hi" in r.text


def test_download_through_the_gateway_after_the_end_is_masked_audited_and_own_call_only(env):
    """M6, M7: after End the gateway still serves the masked transcript, one allowed audit row per download, no text or token in the audit."""
    cid = env.start("chat")
    env.call(cid)["transcript"] = [{"seq": 0, "at": "t", "who": "caller", "text": f"my pin is {PIN} card {CARD}", "final": True, "channel": "chat"}]
    env.call(cid)["customer_id"] = "CUST-1"
    other = TestClient(env.gw, base_url=ORIGIN, raise_server_exceptions=False)
    assert other.post("/customer/session", json={"line": "main", "channel": "chat"}, headers=H).status_code == 200
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    r = env.c.get(f"/customer/transcript?call_id={next(c for c in env.cs.state.calls if c != cid)}")
    assert r.status_code == 200 and "my pin is" in r.text
    for secret in (PIN, CARD, "4111", env.call(cid)["keypad_token"], cid):
        assert secret not in r.text
    rows = [x for x in env.rows() if x["action"] == "transcript_export"]
    assert len(rows) == 1 and rows[0]["outcome"] == "allowed" and rows[0]["customer_id"] is None  # no bank customer has CUST-1: no ref, never the clear id
    env.call(cid)["ended_at"] -= 100000  # past the window: refused
    assert env.c.get("/customer/transcript").status_code == 410
    assert len([x for x in env.rows() if x["action"] == "transcript_export"]) == 1  # no second allowed row (the stale-token refusal writes none: unauthenticated)
    assert PIN not in env.audit.read_text() and env.call(cid)["keypad_token"] not in env.audit.read_text()


def test_chat_leg_switches_a_voice_call_to_chat_plus_voice_and_is_idempotent(env):
    cid = env.start("call")
    assert env.call(cid)["channel"] == "voice"
    r = env.c.post("/customer/chat/switch", json={}, headers=H)
    assert r.status_code == 200 and r.json() == {"channel": "chat+voice"}
    assert env.call(cid)["channel"] == "chat+voice" and env.disp.meta[-1] == json.dumps({"channel": "chat+voice"})
    assert env.c.post("/customer/chat/switch", json={}, headers=H).json() == {"channel": "chat+voice"}
    assert env.call(cid)["record"].tier == "unverified"  # same tier, same call


def test_chat_leg_on_a_pure_chat_call_changes_nothing(env):
    cid = env.start("chat")
    assert env.c.post("/customer/chat/switch", json={}, headers=H).json() == {"channel": "chat"}
    assert env.call(cid)["channel"] == "chat" and not env.disp.meta


def test_state_frame_carries_the_tier(env):
    """CM3: the state frame drops the verification field. (The call is ended first: the stream then closes after one frame.)"""
    cid = env.start("chat")
    env.call(cid)["record"].tier = "voice_verified"
    tok = env.call(cid)["keypad_token"]
    assert direct(env, "POST", f"/calls/{cid}/end", tok).status_code == 200
    r = direct(env, "GET", f"/calls/{cid}/chat/stream", tok)
    frame = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ") and "state" in l][0]
    assert frame["verification"] == "voice_verified" and frame["state"] == "ended"


def test_caller_verification_is_only_the_coarse_tier_on_the_callers_own_token(env):
    """A voice call has no chat stream: the page reads its own tier here. Only the tier, nothing about the customer."""
    cid = env.start("chat")
    tok = env.call(cid)["keypad_token"]
    for t in ("", "KPT-wrong"):
        assert direct(env, "GET", f"/calls/{cid}/caller/verification", t).status_code == 403
    assert direct(env, "GET", f"/calls/{cid}/caller/verification", tok).json() == {"verification": "unverified"}
    env.call(cid)["record"].tier = "strong_verified"
    env.call(cid)["customer_id"] = "cust-1"
    assert env.c.get("/customer/verification").json() == {"verification": "strong_verified"}


def test_feedback_is_masked_bounded_audited_and_once(env):
    """CM4: the feedback comment is stored unmasked (H2: an email address too, in the event and in the gateway file)."""
    cid = env.start("chat")
    body = {"rating": 4, "comment": f"card {CARD} and pin {PIN} thanks, mail jo.smith@example.com"}
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    assert direct(env, "POST", f"/calls/{cid}/feedback", env.call(cid)["keypad_token"], json={"rating": 4, "comment": "x" * 501}).status_code == 422
    r = env.c.post("/customer/feedback", json=body, headers=H)
    assert r.json() == {"state": "thanks"}
    ev = [e for e in env.cs.state.store.events_after(0)[0] if e["kind"] == "call.feedback"]
    assert len(ev) == 1 and ev[0]["data"]["rating"] == 4
    blob = json.dumps(ev) + env.audit.read_text() + (env.audit.parent / "fb.jsonl").read_text()
    assert CARD not in blob and PIN not in blob and "4111" not in blob
    assert "jo.smith" not in blob and "example.com" not in blob
    assert any(x["action"] == "feedback" for x in env.rows())
    assert direct(env, "POST", f"/calls/{cid}/feedback", env.call(cid)["keypad_token"], json={"rating": 3}).status_code == 409  # once


def test_feedback_before_the_call_ends_is_refused(env):
    cid = env.start("chat")
    assert direct(env, "POST", f"/calls/{cid}/feedback", env.call(cid)["keypad_token"], json={"rating": 3}).status_code == 409


def test_rate_limit_is_per_call_not_shared_with_staff_or_other_callers(env):
    """CM5: the export limit is keyed by the peer (the gateway) instead of the call, so all customers share one budget."""
    a = env.start("chat")
    tok = env.call(a)["keypad_token"]
    codes = [direct(env, "GET", f"/calls/{a}/transcript/export", tok).status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]
    other = TestClient(env.gw, base_url=ORIGIN, raise_server_exceptions=False)  # a second customer, same gateway peer
    b = next(c for c in env.cs.state.calls if c != a) if other.post("/customer/session", json={"line": "main", "channel": "chat"}, headers=H).status_code == 200 else None
    assert b and direct(env, "GET", f"/calls/{b}/transcript/export", env.call(b)["keypad_token"]).status_code == 200
    # the export budget is its own: the same call's other routes are not rate-limited by it (409 call not ended, not 429)
    assert direct(env, "POST", f"/calls/{a}/feedback", tok, json={"rating": 3}).status_code == 409


def test_every_page_line_resolves_to_a_published_flow():
    """The page's line table and flows/entrypoints.json agree, and each line resolves (no line the page offers is a dead end)."""
    from synapse.customer.routes_table import LINES
    from synapse.flow import lines
    bound = {x["id"]: x for x in lines.list_lines()}
    assert set(LINES) <= set(bound) and len(LINES) >= 10
    for k in LINES:
        assert bound[k]["exposure"] == "public"
        assert lines.resolve_line(k).flow == bound[k]["flow"]


def test_demo_lines_are_bound_to_the_latest_published_flow_version():
    """CM4: a line bound to a retired flow version (the voice-auth M3 regression: balance/dispute/replace_card on main_line v003)."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "flows"
    reg = json.loads((root / "registry.json").read_text())["flows"]
    lines = json.loads((root / "entrypoints.json").read_text())["lines"]
    assert {"balance", "dispute", "replace_card", "loans", "general"} <= set(lines)
    for name, ln in lines.items():
        active = [v for v, e in reg[ln["flow"]]["versions"].items() if e["state"] == "active"]
        assert [ln["version"]] == active, (name, ln["flow"], ln["version"], active)


def test_ended_calls_keypad_token_works_within_the_bound_and_not_after(env, monkeypatch):
    """CM5: the ended call's keypad token never expires (bound removed)."""
    import time
    cid = env.start("chat")
    env.call(cid)["transcript"] = [{"seq": 0, "at": "t", "who": "caller", "text": "hi", "final": True}]
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    tok, path = env.call(cid)["keypad_token"], f"/calls/{cid}/transcript/export"
    assert direct(env, "GET", path, tok).status_code == 200
    env.call(cid)["ended_at"] = time.time() - 599
    assert direct(env, "GET", path, tok).status_code == 200
    env.call(cid)["ended_at"] = time.time() - 601
    r = direct(env, "GET", path, tok)
    assert r.status_code == 403 and "hi" not in r.text
    monkeypatch.setenv("CALLER_ENDED_TOKEN_SECONDS", "3600")  # the bound is config
    assert direct(env, "GET", path, tok).status_code == 200


@pytest.mark.parametrize("raw,ok_after_5s", [("0", False), (None, True), ("junk", True), ("-1", True)])
def test_ended_token_seconds_zero_closes_at_the_end_and_a_bad_value_is_the_default(env, monkeypatch, raw, ok_after_5s):
    import time
    if raw is None:
        monkeypatch.delenv("CALLER_ENDED_TOKEN_SECONDS", raising=False)
    else:
        monkeypatch.setenv("CALLER_ENDED_TOKEN_SECONDS", raw)
    cid = env.start("chat")
    tok = env.call(cid)["keypad_token"]
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    env.call(cid)["ended_at"] = time.time() - 5
    status = direct(env, "GET", f"/calls/{cid}/transcript/export", tok).status_code
    assert (status == 200) is ok_after_5s


def test_feedback_after_memory_eviction_is_a_404_not_a_500(env):
    """H4: feedback for an ended call that left memory (restart) reaches mutate() and raises a KeyError."""
    cid = env.start("chat")
    tok = env.call(cid)["keypad_token"]
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    del env.cs.state.calls[cid]
    r = TestClient(env.cs, base_url="http://127.0.0.1:8800", headers={"Origin": ORIGIN}, raise_server_exceptions=False).post(
        f"/calls/{cid}/feedback", headers={"X-Keypad-Token": tok}, json={"rating": 3})
    assert r.status_code == 404


def test_an_ended_call_without_an_end_time_does_not_keep_a_working_token(env):
    """H5: the ended-call token window is only applied when ended_at is set; a row without it never expires."""
    cid = env.start("chat")
    tok = env.call(cid)["keypad_token"]
    env.c.post("/customer/end", json={}, headers=H)
    env.call(cid)["ended_at"] = None
    assert direct(env, "GET", f"/calls/{cid}/transcript/export", tok).status_code == 403


def test_a_voice_caller_rejoins_with_a_fresh_token_until_the_call_ends(env):
    """CM: the gateway hands back the create token, or call-state mints for an ended call."""
    import base64
    cid = env.start("call")
    sub = lambda t: json.loads(base64.urlsafe_b64decode(t.split(".")[1] + "=="))["sub"]
    first = env.c.post("/customer/call/token", json={}, headers=H)
    assert first.status_code == 200, first.text
    assert sub(first.json()["token"]) == f"caller-{cid}"
    assert env.c.post("/customer/call/token", json={}, headers=H).status_code == 200
    direct(env, "POST", f"/calls/{cid}/end", env.call(cid)["keypad_token"])
    r = env.c.post("/customer/call/token", json={}, headers=H)
    assert (r.status_code, r.json()) == (409, {"error": "conflict"})

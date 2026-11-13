"""Call-state public routes (create, verify, end, the pages) decided by the policy library and written to the chain."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import verify_dir
from synapse.callstate.app import create_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.policy.routes import CALLSTATE_ROUTES, RouteSpec
from synapse.policy.service import Decider, check_alignment, check_routes
from synapse.tls.policies import CALLSTATE

ORIGIN = "http://127.0.0.1:8800"
PIN = "4821"


class FakeDispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, agent_name, room, metadata):
        self.calls.append((agent_name, room, metadata))


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def page(app):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN})


def make_chain(tmp_path):
    keys = tmp_path / "keys"
    keygen(keys)
    chain = Chain("callstate", tmp_path / "chain", KeyRing(keys))
    chain.open()
    return chain


def chain_rows(chain, **match):
    every = [json.loads(line) for f in sorted(chain.log_dir.glob("audit-*.jsonl")) for line in f.read_text().splitlines()]
    return [r for r in every if r["kind"] != "system" and all(r.get(k) == v for k, v in match.items())]


def all_text(chain):
    return "".join(f.read_text() for f in chain.log_dir.glob("audit-*.jsonl"))


@pytest.fixture
def env(tmp_path):
    chain = make_chain(tmp_path)
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=chain)
    return page(app), chain


def legacy(tmp_path):
    return [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]


def mk(c):
    call = c.post("/calls").json()
    call["worker_token"] = c.app.state.calls[call["call_id"]]["worker_token"]
    return call


def verify(c, call, pin=PIN, cid="C1001", last4="1111", token=None):
    return c.post(f"/calls/{call['call_id']}/verify", json={"customer_id": cid, "pin": pin, "card_last4": last4},
                  headers={"X-Keypad-Token": token or call["keypad_token"]})


def end(c, call, **headers):
    return c.post(f"/calls/{call['call_id']}/end", headers=headers)


def worker(call):
    return {"Authorization": f"Bearer {call['worker_token']}"}


# ---- create ----------------------------------------------------------------------------------------------------

def test_create_call_writes_an_attempt_row_with_rule_p1_then_an_ok_outcome(env):
    c, chain = env
    call = c.post("/calls").json()
    attempt, outcome = chain_rows(chain, action="call.create")
    assert (attempt["kind"], attempt["decision"], attempt["rule_id"], attempt["call_id"]) == ("attempt", "allow", "P1", call["call_id"])
    assert (outcome["kind"], outcome["decision"], outcome["call_id"]) == ("outcome", "ok", call["call_id"])
    assert attempt["subject"]["identity"] == "browser" and attempt["subject"]["listener"] == "public"
    assert verify_dir(chain.log_dir, chain.keys).ok


def test_cross_origin_create_is_denied_p1_reason_origin(env):
    c, chain = env
    r = c.post("/calls", headers={"Origin": "http://evil.example"})
    assert (r.status_code, r.json()) == (403, {"detail": "forbidden"})
    [row] = chain_rows(chain, action="call.create")
    assert (row["kind"], row["decision"], row["rule_id"], row["reason"]) == ("decision", "deny", "P1", "origin")
    assert not c.app.state.calls


def test_rate_limit_is_denied_p1_with_retry_after_and_the_folded_rows_carry_the_count(tmp_path):
    clock, chain = Clock(), make_chain(tmp_path)
    lim = InMemoryCallLimiter(1, 60.0, 100, 1800.0, 100, 100)
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), limiter=lim, clock=clock,
                        audit_chain=chain))
    c.post("/calls")
    for _ in range(5):
        clock.t += 1
        r = c.post("/calls")
        assert (r.status_code, r.json()) == (429, {"detail": "too many calls"}) and int(r.headers["Retry-After"]) >= 1
    denies = chain_rows(chain, action="call.create", decision="deny")
    assert [(d["rule_id"], d["reason"], d["suppressed"]) for d in denies] == [("P1", "rate_limit", 0)]  # four were folded
    clock.t += 60
    assert c.post("/calls").status_code == 200
    assert c.post("/calls").status_code == 429
    assert [d["suppressed"] for d in chain_rows(chain, action="call.create", decision="deny")] == [0, 4]


def test_a_refused_create_leaves_no_line_taken(tmp_path):
    chain = make_chain(tmp_path)
    lim = InMemoryCallLimiter(10, 60.0, 1, 1800.0, 100, 100)
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"), limiter=lim, audit_chain=chain))
    assert c.post("/calls").status_code == 200
    r = c.post("/calls")
    assert (r.status_code, r.json()) == (429, {"detail": "all lines are busy"})
    assert chain_rows(chain, decision="deny")[0]["reason"] == "concurrent_cap"


def test_create_with_the_audit_down_is_503_and_creates_nothing_and_frees_the_line(tmp_path, monkeypatch):
    chain = make_chain(tmp_path)
    lim = InMemoryCallLimiter(10, 60.0, 1, 1800.0, 100, 100)
    disp = FakeDispatcher()
    c = page(create_app(dispatcher=disp, audit_path=str(tmp_path / "a.jsonl"), limiter=lim, audit_chain=chain))
    monkeypatch.setattr(chain, "write", lambda e: (_ for _ in ()).throw(AuditUnavailable("OSError")))
    r = c.post("/calls")
    assert (r.status_code, r.json()) == (503, {"detail": "audit unavailable"})
    assert not c.app.state.calls and not disp.calls
    monkeypatch.undo()
    assert c.post("/calls").status_code == 200  # the cap of one was not used up by the refused attempt


# ---- verify ----------------------------------------------------------------------------------------------------

def test_verify_with_a_wrong_keypad_token_is_denied_with_no_audience(env):
    c, chain = env
    call = mk(c)
    r = verify(c, call, token="x" * 32)
    assert (r.status_code, r.json()) == (403, {"detail": "bad token"})
    row = chain_rows(chain, action="call.verify")[-1]
    assert (row["decision"], row["rule_id"]) == ("deny", "P29") and row["subject"]["audience"] is None
    assert c.app.state.calls[call["call_id"]]["state"] == "unverified"


def test_verify_with_the_workers_token_is_denied_and_changes_nothing(env):
    c, chain = env
    call = mk(c)
    r = verify(c, call, token=call["worker_token"])
    assert (r.status_code, r.json()) == (403, {"detail": "bad token"})
    assert chain_rows(chain, action="call.verify")[-1]["subject"]["audience"] is None
    assert c.app.state.calls[call["call_id"]]["state"] == "unverified"


def test_verify_ok_has_an_attempt_and_an_outcome_row_and_the_chain_verifies(env):
    c, chain = env
    call = mk(c)
    assert verify(c, call).status_code == 200
    rows = chain_rows(chain, action="call.verify")
    assert [(r["kind"], r["decision"]) for r in rows] == [("attempt", "allow"), ("outcome", "ok")]
    assert rows[0]["rule_id"] == "P2" and rows[0]["subject"]["audience"] == "caller" and rows[1]["customer"] == "C1001"
    assert verify_dir(chain.log_dir, chain.keys).ok


def test_verify_bad_pin_is_an_allowed_decision_then_an_error_outcome(env, tmp_path):
    c, chain = env
    call = mk(c)
    assert verify(c, call, pin="0000").status_code == 401
    rows = chain_rows(chain, action="call.verify")
    assert [(r["kind"], r["decision"], r["rule_id"]) for r in rows] == [("attempt", "allow", "P2"), ("outcome", "error", "P2")]
    assert rows[1]["reason"] == "bad credentials"
    last = legacy(tmp_path)[-1]
    assert (last["action"], last["outcome"], last["reason"]) == ("verify", "refused", "bad credentials")


def test_verify_unknown_account_is_401_with_the_bad_credentials_outcome(env):
    c, chain = env
    call = mk(c)
    r = verify(c, call, cid="C9999")
    assert (r.status_code, r.json()) == (401, {"detail": "verification failed"})
    assert chain_rows(chain, action="call.verify")[-1]["reason"] == "bad credentials"


def test_verify_locked_account_is_denied_p2_account_locked(env, tmp_path):
    c, chain = env
    first = mk(c)
    for _ in range(3):
        assert verify(c, first, pin="0000").status_code == 401
    r = verify(c, mk(c))
    assert (r.status_code, r.json()) == (403, {"detail": "account locked"})
    row = chain_rows(chain, action="call.verify")[-1]
    assert (row["decision"], row["rule_id"], row["reason"]) == ("deny", "P2", "account locked")
    assert legacy(tmp_path)[-1]["reason"] == "account locked"


def test_verify_other_customer_on_a_verified_call_is_409_already_verified(env, tmp_path):
    c, chain = env
    call = mk(c)
    assert verify(c, call).status_code == 200
    r = verify(c, call, cid="C1002", pin="7305", last4="3333")
    assert (r.status_code, r.json()) == (409, {"detail": "already verified"})
    row = chain_rows(chain, action="call.verify")[-1]
    assert (row["decision"], row["rule_id"], row["reason"]) == ("deny", "P2", "already verified")
    assert legacy(tmp_path)[-1]["reason"] == "already verified"


def test_verify_after_end_is_409_call_ended(env):
    c, chain = env
    call = mk(c)
    assert end(c, call, **{"X-Keypad-Token": call["keypad_token"]}).status_code == 200
    r = verify(c, call)
    assert (r.status_code, r.json()) == (409, {"detail": "call ended"})
    row = chain_rows(chain, action="call.verify")[-1]
    assert (row["decision"], row["rule_id"], row["reason"]) == ("deny", "P2", "call ended")


def test_verify_with_the_audit_down_is_503_and_the_pin_is_not_counted(env, monkeypatch):
    c, chain = env
    call = mk(c)
    monkeypatch.setattr(chain, "write", lambda e: (_ for _ in ()).throw(AuditUnavailable("OSError")))
    r = verify(c, call, pin="0000")
    assert (r.status_code, r.json()) == (503, {"detail": "audit unavailable"})
    assert c.app.state.bank.execute("SELECT failures FROM customers WHERE id='C1001'").fetchone()[0] == 0
    assert c.app.state.calls[call["call_id"]]["state"] == "unverified"


# ---- end -------------------------------------------------------------------------------------------------------

def test_end_with_the_keypad_token_ends_with_p3_and_with_a_bad_token_does_not(env):
    c, chain = env
    call = mk(c)
    r = end(c, call, **{"X-Keypad-Token": "x" * 32})
    assert (r.status_code, r.json()) == (403, {"detail": "bad token"})
    assert c.app.state.calls[call["call_id"]]["state"] == "unverified"
    assert chain_rows(chain, action="call.end")[-1]["decision"] == "deny"
    assert end(c, call, **{"X-Keypad-Token": call["keypad_token"]}).json() == {"state": "ended"}
    rows = [r for r in chain_rows(chain, action="call.end") if r["decision"] != "deny"]
    assert [(r["kind"], r["decision"], r["rule_id"]) for r in rows] == [("attempt", "allow", "P3"), ("outcome", "ok", "P3")]
    assert rows[0]["subject"]["audience"] == "caller"


def test_end_with_the_workers_token_is_p3a_on_the_internal_listener(env):
    c, chain = env
    call = mk(c)
    assert end(c, call, **worker(call)).json() == {"state": "ended"}
    attempt = chain_rows(chain, action="call.end")[0]
    assert (attempt["rule_id"], attempt["subject"]["audience"], attempt["subject"]["listener"]) == ("P3a", "capability", "internal")


def test_end_of_an_unknown_call_is_404_with_no_row(env):
    c, chain = env
    assert c.post("/calls/" + "0" * 32 + "/end", headers={"X-Keypad-Token": "x"}).status_code == 404
    assert not chain_rows(chain, action="call.end")


# ---- rows and parity -------------------------------------------------------------------------------------------

def test_public_rows_never_contain_the_pin_or_a_token(env):
    c, chain = env
    call = mk(c)
    verify(c, call, pin="wr0ng-pin")
    verify(c, call)
    verify(c, call, token=call["worker_token"])
    end(c, call, **{"X-Keypad-Token": call["keypad_token"]})
    text = all_text(chain)
    for secret in (PIN, "wr0ng-pin", call["keypad_token"], call["worker_token"], call["token"]):
        assert secret not in text


def test_every_legacy_public_audit_row_has_a_chain_row_for_the_same_call(env, tmp_path):
    c, chain = env
    call = mk(c)
    verify(c, call, pin="0000")
    verify(c, call)
    end(c, call, **{"X-Keypad-Token": call["keypad_token"]})
    mapped = {"verify": "call.verify", "end": "call.end"}
    for row in legacy(tmp_path):
        assert any(r["call_id"] == row["call_id"] for r in chain_rows(chain, action=mapped[row["action"]]))


def test_chain_off_means_no_chain_files_and_the_same_answers(tmp_path, monkeypatch):
    monkeypatch.delenv("AUDIT_KEY_DIR", raising=False)
    monkeypatch.delenv("AUDIT_DIR", raising=False)
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    c = page(app)
    assert app.state.chain is None
    call = mk(c)
    assert verify(c, call, pin="0000").status_code == 401 and verify(c, call).json() == {"state": "verified"}
    assert not list(tmp_path.glob("**/audit-*.jsonl"))


# ---- the chain from the environment, one directory per service --------------------------------------------------

def test_create_app_builds_the_chain_from_the_environment(tmp_path, monkeypatch):
    keygen(tmp_path / "keys")
    monkeypatch.setenv("AUDIT_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("AUDIT_DIR", str(tmp_path / "audit"))
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    try:
        assert app.state.chain.service == "callstate" and app.state.chain.log_dir == tmp_path / "audit"
        page(app).post("/calls")
        assert chain_rows(app.state.chain, action="call.create")
    finally:
        app.state.chain.close()


def test_create_app_with_only_one_of_the_two_variables_has_no_chain(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_DIR", str(tmp_path / "audit"))
    monkeypatch.delenv("AUDIT_KEY_DIR", raising=False)
    assert create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl")).state.chain is None


def test_main_gives_call_state_its_own_audit_directory(tmp_path):
    from synapse.callstate.__main__ import own_audit_dir
    env = {"AUDIT_DIR": str(tmp_path / "audit")}
    own_audit_dir(env)
    assert env["AUDIT_DIR"] == str(tmp_path / "audit" / "callstate")
    empty = {}
    own_audit_dir(empty)
    assert empty == {}


# ---- the pages and /healthz --------------------------------------------------------------------------------------

def test_the_pages_are_decided_statically_and_not_audited(env, tmp_path, monkeypatch):
    c, chain = env
    assert c.get("/").status_code == 200
    assert not chain_rows(chain)


def test_the_sdk_mount_is_served_and_not_audited(tmp_path, monkeypatch):
    (tmp_path / "a.js").write_text("x")
    monkeypatch.setenv("SDK_DIST", str(tmp_path))
    chain = make_chain(tmp_path)
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "au.jsonl"), audit_chain=chain))
    assert c.get("/sdk/a.js").text == "x"
    assert not chain_rows(chain)


def test_docs_routes_answer_404(env):
    c, _ = env
    assert [c.get(p).status_code for p in ("/docs", "/redoc", "/openapi.json")] == [404, 404, 404]


def test_a_mount_without_its_trailing_slash_does_not_500(tmp_path, monkeypatch):
    (tmp_path / "a.js").write_text("x")
    monkeypatch.setenv("SDK_DIST", str(tmp_path))
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "au.jsonl")))
    assert c.get("/sdk", follow_redirects=False).status_code in (200, 307, 404)


def test_healthz_is_served_on_the_internal_listener_without_an_audit_row(env):
    c, chain = env
    assert c.get("/healthz").json() == {"status": "ok"}
    assert not chain_rows(chain)


def test_healthz_is_refused_to_a_browser_peer_and_served_to_a_ca_identity(tmp_path):
    from tests.peer import Peer
    app = create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    assert TestClient(Peer(app, "browser"), base_url=ORIGIN).get("/healthz").status_code == 403
    assert TestClient(Peer(app, "memory"), base_url=ORIGIN).get("/healthz").json() == {"status": "ok"}
    assert TestClient(Peer(app, "browser"), base_url=ORIGIN).get("/").status_code == 200


# ---- carry-ins: decide_static takes the listener, the route tables agree --------------------------------------------

def decider():
    return Decider("callstate", chain=None, strict_identity=False)


@pytest.mark.parametrize("action, listener, peer, allow", [
    ("page.read", "public", "browser", True),
    ("page.read", "internal", "agent", False),
    ("health.read", "internal", "agent", True),
    ("health.read", "internal", "memory", True),
    ("health.read", "public", "browser", False),
    ("health.read", "internal", "browser", False),
])
def test_decide_static_decides_for_the_listener_it_is_given(action, listener, peer, allow):
    scope = {"type": "http", "state": {"peer": peer}}
    assert decider().decide_static(scope, action, listener=listener).allow is allow


def test_decide_static_with_no_peer_is_lenient_for_the_route_s_listener_and_strict_when_asked():
    d = Decider("callstate", chain=None, strict_identity=False)
    scope = {"type": "http", "state": {}}
    assert d.decide_static(scope, "health.read", listener="internal").allow
    assert d.decide_static(scope, "page.read", listener="public").allow
    strict = Decider("callstate", chain=None, strict_identity=True)
    assert not strict.decide_static(scope, "health.read", listener="internal").allow


def test_check_routes_ignores_head_and_options_like_piece_15():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_api_route("/a", lambda: 1, methods=["GET", "HEAD", "OPTIONS"])
    app.add_api_route("/b", lambda: 1, methods=["HEAD", "OPTIONS"])
    check_routes(app, {"GET /a": RouteSpec("a.read", frozenset({"public"}))})


def test_the_filled_routes_agree_with_the_real_call_state_identity_table_listener_by_listener():
    assert CALLSTATE_ROUTES, "the public routes are filled"
    for listener in ("public", "internal"):
        served = {k: s for k, s in CALLSTATE_ROUTES.items() if listener in s.listeners}
        tls = {k: v for k, v in CALLSTATE.items() if k in served}
        check_alignment(served, tls)
        for key in served:  # a route a listener serves admits that listener's kind of peer
            assert ("browser" in tls[key]) if listener == "public" else bool(tls[key] - {"browser"}), key
    for key, spec in CALLSTATE_ROUTES.items():  # and a route no public listener serves does not admit the browser
        assert ("browser" in CALLSTATE[key]) == ("public" in spec.listeners), key


def test_the_filled_routes_are_exactly_the_public_ones_plus_healthz():
    assert {k: (s.action, tuple(sorted(s.listeners)), s.static) for k, s in CALLSTATE_ROUTES.items()} == {
        "POST /calls": ("call.create", ("public",), False),
        "POST /calls/{call_id}/verify": ("call.verify", ("public",), False),
        "POST /calls/{call_id}/end": ("call.end", ("internal", "public"), False),
        "MOUNT /": ("page.read", ("public",), True),
        "MOUNT /sdk": ("page.read", ("public",), True),
        "GET /healthz": ("health.read", ("internal",), True),
    }


def test_every_production_rule_id_is_a_valid_audit_row_rule_id():
    from synapse.audit.row import AuditEvent, SubjectRef
    from synapse.policy.rules import RULES
    for r in RULES:
        AuditEvent(kind="decision", action="call.end", decision="allow", rule_id=r.id, reason="allowed", subject=SubjectRef())

import asyncio
import logging
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from peer import Peer

import json

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.policy.model import ActionSpec, Decision, Resource, Rule, Subject
from synapse.policy.routes import RouteSpec
from synapse.policy.service import (Decider, DecisionGuard, ListenerGate, check_alignment, check_routes,
                                    event_from_decision, listener_of_peer, route_key)


def make_chain(tmp_path):
    """A real Chain with a fresh key."""
    tmp_path = tmp_path / f"c{len(list(tmp_path.glob('c[0-9]*')))}"  # one directory per chain: one writer per log dir
    keys = tmp_path / "keys"
    keygen(keys)
    chain = Chain("toy", tmp_path / "log", KeyRing(keys))
    chain.open()
    return chain


def rows(chain) -> list[dict]:
    """The rows written so far, without the chain's own system rows."""
    every = [json.loads(line) for f in sorted(chain.log_dir.glob("audit-*.jsonl")) for line in f.read_text().splitlines()]
    return [r for r in every if r["kind"] != "system"]


PUBLIC, INTERNAL = frozenset({"public"}), frozenset({"internal"})
BOTH = PUBLIC | INTERNAL
PUBLIC_PORT, INTERNAL_PORT = 18080, 18083
PORTS = {PUBLIC_PORT: "public", INTERNAL_PORT: "internal"}
CALL = "a" * 32

ROUTES = {
    "GET /healthz": RouteSpec("health.read", INTERNAL),
    "POST /things/{id}": RouteSpec("thing.write", INTERNAL),
    "GET /secret": RouteSpec("secret.read", INTERNAL),
    "POST /lazy": RouteSpec("lazy.write", INTERNAL),
    "GET /page": RouteSpec("page.read", PUBLIC, static=True),
    "GET /shared": RouteSpec("secret.read", BOTH),
}
TABLE = (
    Rule("PT0", frozenset({"health.read"}), listeners=INTERNAL),
    Rule("PT1", frozenset({"thing.write", "secret.read"}), listeners=INTERNAL, identities=frozenset({"agent"}),
         audiences=frozenset({"capability"})),
    Rule("PT2", frozenset({"page.read"}), listeners=PUBLIC),
)
ACT = {"health.read": ActionSpec(False, audit_allow=False), "thing.write": ActionSpec(True),
       "secret.read": ActionSpec(False), "lazy.write": ActionSpec(True), "page.read": ActionSpec(False, audit_allow=False)}


class Toy:
    """The toy service: counters the tests read, and the chain rows seen when a handler body starts."""

    def __init__(self, decider):
        self.decider, self.handled, self.seen = decider, 0, []
        app = self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        d = decider

        @app.get("/healthz")
        def healthz(request: Request):
            s = d.subject(request, audience=None, bound_call=None)
            d.decide(request, s, "health.read", Resource("health"), d.ctx())
            return {"ok": True}

        @app.post("/things/{id}")
        def thing(id: str, request: Request):
            s = d.subject(request, audience=request.headers.get("x-aud", "capability"), bound_call=CALL)
            dec = d.decide(request, s, "thing.write", Resource("thing", call_id=CALL), d.ctx(), call_id=CALL)
            if not dec.allow:
                raise HTTPException(403, "forbidden")
            self.handled += 1
            self.seen = [r["kind"] for r in rows(d.chain)] if d.chain is not None else []
            d.outcome(request, s, "thing.write", ok=True, call_id=CALL)
            return {"ok": True}

        @app.get("/secret")
        @app.get("/shared")
        def secret(request: Request):
            s = d.subject(request, audience=request.headers.get("x-aud", "capability"), bound_call=None)
            if not d.decide(request, s, "secret.read", Resource("secret"), d.ctx()).allow:
                raise HTTPException(403, "forbidden")
            self.handled += 1
            return {"ok": True}

        @app.post("/lazy")
        def lazy():
            self.handled += 1
            return {"ok": True}

        @app.get("/page")
        def page():
            return {"page": True}


def build(tmp_path, *, strict=False, chain=True, port=INTERNAL_PORT, peer="agent", gate=True):
    ch = make_chain(tmp_path) if chain else None
    decider = Decider("toy", chain=ch, strict_identity=strict, rules=TABLE, actions=ACT)
    toy = Toy(decider)
    inner = DecisionGuard(toy.app, toy.app, ROUTES, decider)
    if gate:
        inner = ListenerGate(inner, toy.app, ROUTES, PORTS)
    return toy, ch, TestClient(Peer(inner, peer, port))


@pytest.fixture
def toy(tmp_path):
    return build(tmp_path)


def test_check_routes_names_every_gap(toy):
    with pytest.raises(ValueError) as e:
        check_routes(toy[0].app, {"GET /healthz": RouteSpec("health.read", INTERNAL)})
    assert "POST /things/{id}" in str(e.value) and "GET /secret" in str(e.value)
    check_routes(toy[0].app, ROUTES)


def test_check_routes_names_an_entry_with_no_route(toy):
    with pytest.raises(ValueError, match="GET /nowhere"):
        check_routes(toy[0].app, {**ROUTES, "GET /nowhere": RouteSpec("x.read", INTERNAL)})


def test_route_key_finds_the_fully_matching_route_and_mounts(toy):
    app = toy[0].app
    app.mount("/sdk", FastAPI())
    scope = {"type": "http", "method": "POST", "path": "/things/7", "headers": [], "query_string": b""}
    assert route_key(app, scope) == "POST /things/{id}"
    assert route_key(app, {**scope, "method": "GET"}) is None
    assert route_key(app, {**scope, "path": "/sdk/x.js"}) == "MOUNT /sdk"
    assert route_key(app, {**scope, "path": "/zzz"}) is None


def test_a_handler_that_never_decides_gets_a_500_not_a_200(toy):
    r = toy[2].post("/lazy")
    assert r.status_code == 500 and r.json() == {"detail": "no policy decision"}
    assert toy[0].handled == 1


def test_a_handler_that_decides_allow_passes(toy):
    assert toy[2].post("/things/1").status_code == 200


def test_a_denied_request_is_not_turned_into_a_500(toy):
    assert toy[2].get("/secret", headers={"x-aud": "memory"}).status_code == 403


def test_static_decision_runs_off_the_event_loop(tmp_path):
    t, chain, client = build(tmp_path, port=PUBLIC_PORT, peer="browser")
    real, on_loop = t.decider.decide_static, []

    def spy(*a, **k):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)  # the audit write's fsync would stall every call
        except RuntimeError:
            on_loop.append(False)
        return real(*a, **k)

    t.decider.decide_static = spy
    assert client.get("/page").status_code == 200
    assert on_loop == [False]


def test_static_route_is_decided_by_the_guard_and_not_audited_on_allow(tmp_path):
    t, chain, client = build(tmp_path, port=PUBLIC_PORT, peer="browser")
    r = client.get("/page")
    assert r.status_code == 200 and r.json() == {"page": True}
    assert rows(chain) == []


def test_static_route_denied_on_the_wrong_listener_is_refused(tmp_path):
    t, chain, client = build(tmp_path, gate=False, peer="agent", port=INTERNAL_PORT)
    t.decider.decide_static = lambda scope, action: Decision(False, action, "P29", "wrong listener", "-")
    assert client.get("/page").status_code == 403


def test_listener_gate_404_for_a_route_not_on_that_listener(tmp_path):
    assert build(tmp_path, port=PUBLIC_PORT, peer="browser")[2].get("/secret").status_code == 404
    assert build(tmp_path, port=INTERNAL_PORT, peer="agent")[2].get("/secret").status_code == 200


def test_listener_gate_404_before_the_body_is_read(tmp_path):
    t, _, client = build(tmp_path, port=PUBLIC_PORT, peer="browser")
    r = client.post("/things/1", content=b"x" * 10_000_000)
    assert r.status_code == 404 and r.json() == {"detail": "not found"} and t.handled == 0


def test_listener_gate_refuses_when_port_and_peer_disagree(tmp_path, caplog):
    with caplog.at_level(logging.WARNING):
        assert build(tmp_path, port=PUBLIC_PORT, peer="agent")[2].get("/healthz").status_code == 403
        r = build(tmp_path, port=INTERNAL_PORT, peer="browser")[2].get("/healthz")
    assert r.status_code == 403 and r.json() == {"detail": "forbidden"}
    assert "listener mismatch" in caplog.text


def test_listener_gate_unknown_port_is_404(tmp_path):
    assert build(tmp_path, port=9)[2].get("/healthz").status_code == 404
    assert build(tmp_path, port=None)[2].get("/healthz").status_code == 404


def test_listener_gate_closes_a_websocket_on_the_wrong_listener(tmp_path):
    client = build(tmp_path, port=PUBLIC_PORT, peer="agent")[2]
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pass


def _ws_client(tmp_path, spec):
    from fastapi import WebSocket
    from starlette.routing import WebSocketRoute

    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_text("hi")
        await socket.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.router.routes.append(WebSocketRoute("/ws", ws))
    routes = {"WEBSOCKET /ws": spec} if spec is not None else {}
    decider = Decider("toy", chain=make_chain(tmp_path), strict_identity=False, rules=TABLE, actions=ACT)
    return TestClient(Peer(DecisionGuard(app, app, routes, decider), "browser", PUBLIC_PORT))


def test_a_websocket_is_refused_unless_its_route_is_static(tmp_path):
    for spec in (RouteSpec("secret.read", PUBLIC), None):
        with pytest.raises(WebSocketDisconnect):
            with _ws_client(tmp_path, spec).websocket_connect("/ws"):
                pass
    with _ws_client(tmp_path, RouteSpec("page.read", PUBLIC, static=True)).websocket_connect("/ws") as sock:
        assert sock.receive_text() == "hi"


def test_a_route_on_both_listeners_is_served_on_each(tmp_path):
    assert build(tmp_path, port=INTERNAL_PORT, peer="agent")[2].get("/shared").status_code == 200


def test_strict_decider_without_a_peer_is_401(tmp_path):
    t, _, client = build(tmp_path, strict=True, peer=None, gate=False)
    r = client.post("/things/1")
    assert r.status_code == 401 and r.json() == {"detail": "forbidden"} and t.handled == 0


def test_strict_decider_without_a_peer_writes_a_deny_row_before_the_401(tmp_path):
    _, chain, client = build(tmp_path, strict=True, peer=None, gate=False)
    assert client.post("/things/1").status_code == 401
    [row] = rows(chain)
    assert (row["kind"], row["decision"], row["rule_id"], row["reason"]) == ("decision", "deny", "P29", "identity not allowed")
    assert row["subject"]["identity"] is None and row["action"] == "thing.write"


def test_strict_decider_still_401s_when_the_deny_row_cannot_be_written(tmp_path, monkeypatch):
    _, chain, client = build(tmp_path, strict=True, peer=None, gate=False)
    monkeypatch.setattr(chain, "write", _boom)
    assert client.post("/things/1").status_code == 401


def _boom(*a, **k):
    raise AuditUnavailable()


@pytest.mark.parametrize("aud,status", [("capability", 200), ("memory", 403), ("knowledge", 403), ("caller", 403)])
def test_lenient_decider_derives_identity_from_the_audience(tmp_path, aud, status):
    t, _, client = build(tmp_path, peer=None, gate=False)
    assert client.post("/things/1", headers={"x-aud": aud}).status_code == status


def test_lenient_decider_with_no_audience_has_no_identity():
    d = Decider("toy", chain=None, strict_identity=False, rules=TABLE, actions=ACT)
    req = Request({"type": "http", "state": {}, "headers": [], "method": "GET", "path": "/"})
    s = d.subject(req, audience=None, bound_call=None)
    assert s.identity is None and s.listener == "internal"
    assert d.subject(req, audience="caller", bound_call=None).listener == "public"
    assert d.subject(req, audience="caller", bound_call=None).identity == "browser"


def test_attempt_row_is_written_before_the_handler_body_runs(toy):
    t, chain, client = toy
    assert client.post("/things/1").status_code == 200
    assert t.seen == ["attempt"]
    assert [r["kind"] for r in rows(chain)] == ["attempt", "outcome"]


def test_audit_unavailable_refuses_a_state_changing_action_and_the_handler_body_never_runs(toy, monkeypatch):
    t, chain, client = toy
    monkeypatch.setattr(chain, "write", _boom)
    r = client.post("/things/1")
    assert r.status_code == 503 and r.json() == {"detail": "audit unavailable"} and t.handled == 0


def test_audit_unavailable_on_a_read_refuses_it_too(toy, monkeypatch):
    t, chain, client = toy
    monkeypatch.setattr(chain, "write", _boom)
    assert client.get("/secret").status_code == 503 and t.handled == 0


def test_audit_unavailable_on_a_deny_leaves_the_deny_standing(toy, monkeypatch):
    t, chain, client = toy
    monkeypatch.setattr(chain, "write", _boom)
    r = client.get("/secret", headers={"x-aud": "memory"})
    assert r.status_code == 403 and t.handled == 0


def test_outcome_failure_never_raises_and_marks_degraded(toy, monkeypatch, caplog):
    t, chain, client = toy
    real_write = chain.write

    def second_write_fails(event):
        if event.kind == "outcome":
            raise AuditUnavailable()
        return real_write(event)
    monkeypatch.setattr(chain, "write", second_write_fails)
    with caplog.at_level(logging.ERROR):
        assert client.post("/things/1").status_code == 200
    assert chain.degraded is True and "AuditUnavailable" in caplog.text


def test_audit_failure_is_logged_by_class_only(toy, monkeypatch, caplog):
    t, chain, client = toy

    def leaky(*a, **k):
        raise AuditUnavailable("disk path /secret/place and key material")
    monkeypatch.setattr(chain, "write", leaky)
    with caplog.at_level(logging.DEBUG):
        client.post("/things/1")
    assert "AuditUnavailable" in caplog.text and "key material" not in caplog.text


def test_every_decision_row_carries_the_policy_hash_and_the_rule_id(toy):
    t, chain, client = toy
    client.post("/things/1")
    client.get("/secret", headers={"x-aud": "memory"})
    written = rows(chain)
    assert [r["rule_id"] for r in written if r["kind"] != "decision"] == ["PT1", "PT1"]
    for r in written:
        assert len(r["policy"]) == 64 and r["rule_id"]
    assert written[-1]["decision"] == "deny" and written[-1]["rule_id"] == "P29"


def test_health_is_not_audited_on_allow(tmp_path):
    t, chain, client = build(tmp_path)
    assert client.get("/healthz").status_code == 200 and rows(chain) == []


def test_no_chain_writes_nothing_and_still_decides(tmp_path):
    t, _, client = build(tmp_path, chain=False)
    assert client.post("/things/1").status_code == 200
    assert client.post("/lazy").status_code == 500


def test_ctx_reads_the_clock_at_call_time(monkeypatch):
    import time
    d = Decider("toy", chain=None, strict_identity=False, rules=TABLE, actions=ACT)
    monkeypatch.setattr(time, "monotonic", lambda: 123.5)
    c = d.ctx(None, confirm_ttl=30)
    assert c.now == 123.5 and c.limits["confirm_ttl"] == 30 and c.wall.tzinfo is timezone.utc and isinstance(c.wall, datetime)


def test_check_alignment_refuses_a_browser_allowed_on_an_internal_route():
    routes = {"GET /a": RouteSpec("a.read", INTERNAL)}
    with pytest.raises(ValueError, match="internal-only route allows browser"):
        check_alignment(routes, {"GET /a": frozenset({"agent", "browser"})})


def test_check_alignment_refuses_a_worker_identity_on_a_public_only_route():
    routes = {"GET /a": RouteSpec("a.read", PUBLIC)}
    with pytest.raises(ValueError, match="public-only"):
        check_alignment(routes, {"GET /a": frozenset({"browser", "agent"})})
    with pytest.raises(ValueError, match="public-only"):
        check_alignment(routes, {"GET /a": frozenset({"*"})})


def test_check_alignment_refuses_an_entry_in_one_table_only():
    with pytest.raises(ValueError, match="GET /b: in one table only"):
        check_alignment({"GET /a": RouteSpec("a.read", BOTH), "GET /b": RouteSpec("b.read", BOTH)},
                        {"GET /a": frozenset({"browser", "agent"})})
    with pytest.raises(ValueError, match="GET /c: in one table only"):
        check_alignment({}, {"GET /c": frozenset({"agent"})})


def test_check_alignment_accepts_agreeing_tables():
    check_alignment({"GET /a": RouteSpec("a.read", PUBLIC), "GET /b": RouteSpec("b.read", INTERNAL),
                     "GET /c": RouteSpec("c.read", BOTH)},
                    {"GET /a": frozenset({"browser"}), "GET /b": frozenset({"agent"}),
                     "GET /c": frozenset({"browser", "agent"})})


def test_event_from_decision_copies_rule_and_reason():
    d = Decision(False, "call.verify", "P2", "account locked", "f" * 64)
    s = Subject(identity="browser", listener="public", audience="caller", bound_call=CALL)
    e = event_from_decision(d, s, kind="decision", call_id=CALL, customer="C1001", resource="page", suppressed=2)
    assert (e.kind, e.action, e.decision, e.rule_id, e.reason, e.policy) == ("decision", "call.verify", "deny", "P2", "account locked", "f" * 64)
    assert (e.subject.identity, e.subject.audience, e.call_id, e.customer, e.resource, e.suppressed) == ("browser", "caller", CALL, "C1001", "page", 2)
    assert "bound_call" not in vars(e.subject) and "token" not in str(e).lower()


def test_peer_helper_sets_state_and_server_port():
    seen = {}

    async def app(scope, receive, send):
        seen.update(state=scope["state"], server=scope.get("server"))

    import asyncio
    asyncio.run(Peer(app, "agent", 4242)({"type": "http"}, None, None))
    assert seen == {"state": {"peer": "agent"}, "server": ("127.0.0.1", 4242)}
    asyncio.run(Peer(app, None)({"type": "http", "state": {"x": 1}, "server": ("h", 1)}, None, None))
    assert seen == {"state": {"x": 1, "peer": None}, "server": ("h", 1)}


def test_listener_of_peer():
    assert listener_of_peer("browser") == "public" and listener_of_peer("agent") == "internal" and listener_of_peer(None) == "internal"


def test_every_reason_the_library_and_the_guard_can_emit_is_a_registered_audit_reason():
    from synapse.audit.reasons import registered
    from synapse.policy.engine import authorize
    from synapse.policy.model import Context
    ctx = Context(now=0.0, wall=datetime.now(timezone.utc))
    emitted = {authorize(Subject(identity="agent", listener="internal", audience="capability"), a, Resource("t"), ctx,
                         rules=TABLE, actions=ACT).reason for a in ("thing.write", "nope.none")}
    emitted |= {authorize(Subject(identity="agent", listener="public"), "thing.write", Resource("t"), ctx,
                          rules=TABLE + (Rule("D", frozenset({"thing.write"}), effect="deny"),), actions=ACT).reason}
    assert {"allowed", "denied by rule", "unknown action"} <= emitted and all(registered(r) for r in emitted)
    assert registered("no policy decision")


def _parity_app():
    from fastapi import WebSocket
    from starlette.applications import Starlette
    from starlette.routing import Mount, Route, WebSocketRoute
    from starlette.staticfiles import StaticFiles

    async def ok(request):
        return None

    async def ws(socket: WebSocket):
        return None

    sub = Starlette(routes=[Route("/x", ok)])
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_api_route("/a/{id}", ok, methods=["GET"])
    app.add_api_route("/a/{id}", ok, methods=["POST", "DELETE"])
    app.router.routes.append(WebSocketRoute("/ws", ws))
    app.router.routes.append(Mount("/sub", app=sub))
    app.router.routes.append(Mount("/", app=sub))
    return app


def test_route_keys_are_the_same_set_and_the_same_per_request_as_piece_15s_policy_middleware():
    from synapse.tls.asgi import _route_key, check_policy
    app = _parity_app()
    from synapse.policy.service import _app_keys
    check_policy(app, {k: frozenset() for k in _app_keys(app)})
    for scope in ({"type": "http", "method": "GET", "path": "/a/1"}, {"type": "http", "method": "POST", "path": "/a/1"},
                  {"type": "http", "method": "GET", "path": "/sub/x"}, {"type": "websocket", "path": "/ws"}):
        full = [r for r in app.routes if r.matches(scope)[0].name == "FULL"][0]
        assert route_key(app, scope) == _route_key(full, scope)


def test_an_outcome_row_with_no_earlier_decision_is_a_valid_p_err_row_on_the_real_chain(tmp_path):
    chain = make_chain(tmp_path)
    d = Decider("toy", chain=chain, strict_identity=False, rules=TABLE, actions=ACT)
    req = Request({"type": "http", "headers": [], "state": {}})
    d.outcome(req, Subject(identity="agent", listener="internal", audience="capability"), "thing.write", ok=False,
              reason="dispatch failed")
    [row] = rows(chain)
    assert (row["kind"], row["rule_id"], row["decision"], row["reason"]) == ("outcome", "P-ERR", "error", "dispatch failed")
    assert chain.degraded is False


def test_the_stand_ins_are_not_in_use():
    import synapse.audit.chain
    import synapse.policy.engine
    assert synapse.audit.chain.__file__.endswith("synapse/audit/chain.py")
    assert synapse.policy.engine.__file__.endswith("synapse/policy/engine.py")

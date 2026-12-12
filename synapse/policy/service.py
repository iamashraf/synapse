"""Service base: the route table check, the listener gate, the decision guard and the decider.

Every request of a service is decided through the policy library and recorded in the audit chain. The gate and
the guard are pure ASGI classes (no BaseHTTPMiddleware, which buffers bodies). Nothing here logs a header, a body
or a token: log lines carry a rule id, a route key, a listener name or an error class.
"""
import logging
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

import anyio.to_thread
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.routing import Match, Mount

from synapse.audit.chain import AuditUnavailable, Chain
from synapse.audit.row import AuditEvent, RegisteredRef, SubjectRef
from synapse.policy.engine import authorize, policy_sha256
from synapse.policy.model import ActionSpec, Context, Decision, Resource, Rule, Subject
from synapse.policy.routes import RouteSpec
from synapse.policy.rules import ACTIONS, RULES
from synapse.policy.rules import code_bytes

log = logging.getLogger("synapse.policy")

_AUDIENCE_IDENTITY = {"capability": "agent", "memory": "memory", "knowledge": "knowledge", "caller": "browser"}
# the certificate's agent identity for the request in flight: a per-request box, so a handler on a worker thread
# (which runs on a copy of the context) still sees what the guard stored. Read by call-state's legacy audit rows.
PEER_AGENT: ContextVar[dict | None] = ContextVar("peer_agent", default=None)
PEER_ONLY = frozenset({"retention"})  # identities only a real peer certificate gives: plain HTTP never stands in for them


def route_key(app, scope) -> str | None:
    """The key of the route that fully matches the scope, "MOUNT <path>" for a mount, else None."""
    for route in app.routes:
        if route.matches(scope)[0] != Match.FULL:
            continue
        if isinstance(route, Mount):
            return f"MOUNT {route.path or '/'}"
        return f"{scope.get('method', 'WEBSOCKET')} {route.path}"
    return None


def _app_keys(app) -> set[str]:
    keys = set()
    for route in app.routes:
        if isinstance(route, Mount):
            keys.add(f"MOUNT {route.path or '/'}")
            continue
        # HEAD and OPTIONS never have an entry: tls.asgi.check_policy ignores them too
        keys.update(f"{m} {route.path}" for m in (getattr(route, "methods", None) or {"WEBSOCKET"}) if m not in ("HEAD", "OPTIONS"))
    return keys


def check_routes(app, routes: Mapping[str, RouteSpec]) -> None:
    """Refuse to start when a route has no entry or an entry has no route."""
    have, want = _app_keys(app), set(routes)
    if have - want or want - have:
        raise ValueError(f"routes with no entry: {sorted(have - want)}; entries with no route: {sorted(want - have)}")


def check_alignment(routes: Mapping[str, RouteSpec], tls_policy: Mapping[str, frozenset[str]]) -> None:
    """This table and the mTLS identity table (synapse/tls/policies.py) must never contradict each other."""
    problems = [f"{k}: in one table only" for k in sorted(set(routes) ^ set(tls_policy))]
    for key, spec in routes.items():
        allowed = tls_policy.get(key, frozenset())
        if spec.listeners == {"public"} and allowed - {"browser"}:
            problems.append(f"{key}: public-only route allows {sorted(allowed - {'browser'})}")
        if spec.listeners == {"internal"} and "browser" in allowed:
            problems.append(f"{key}: internal-only route allows browser")
    if problems:
        raise ValueError("; ".join(problems))


def listener_of_peer(peer: str | None) -> str:
    return "public" if peer == "browser" else "internal"


async def _refuse(scope, receive, send, status: int, detail: str) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send)


class ListenerGate:
    """Answers a route that the arriving listener does not serve with 404, before any body is read."""

    def __init__(self, app, starlette_app, routes: Mapping[str, RouteSpec], ports: Mapping[int, str]):
        self.app, self.starlette_app, self.routes, self.ports = app, starlette_app, routes, ports

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        server = scope.get("server")
        listener = self.ports.get(server[1]) if server else None
        if listener is None:
            return await _refuse(scope, receive, send, 404, "not found")
        if listener != listener_of_peer(scope.get("state", {}).get("peer")):
            log.warning("listener mismatch on %s", listener)  # two independent signals disagree
            return await _refuse(scope, receive, send, 403, "forbidden")
        key = route_key(self.starlette_app, scope)
        spec = self.routes.get(key or "")
        scope.setdefault("state", {})["route_key"] = key  # the guard behind this gate reads it
        if spec is None or listener not in spec.listeners:
            return await _refuse(scope, receive, send, 404, "not found")
        await self.app(scope, receive, send)


class DecisionGuard:
    """A 2xx or 3xx answer that no policy decision allowed becomes a 500. A websocket has no such answer to check, so one is
    served only on a static route, which the guard decides itself; any other websocket is refused."""

    def __init__(self, app, starlette_app, routes: Mapping[str, RouteSpec], decider: "Decider"):
        self.app, self.starlette_app, self.routes, self.decider = app, starlette_app, routes, decider

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        state = scope.setdefault("state", {})
        key = state["route_key"] if "route_key" in state else route_key(self.starlette_app, scope)
        spec = self.routes.get(key or "")
        if scope["type"] == "websocket":
            if spec is None or not spec.static:
                return await _refuse(scope, receive, send, 403, "forbidden")
            state["action"], state["route_listeners"] = spec.action, spec.listeners
            try:
                decision = await anyio.to_thread.run_sync(self.decider.decide_static, scope, spec.action)
            except HTTPException as e:
                return await _refuse(scope, receive, send, e.status_code, e.detail)
            if not decision.allow:
                return await _refuse(scope, receive, send, 403, "forbidden")
            return await self.app(scope, receive, send)
        state["decided"] = False
        peer = state.get("peer")
        relayed = peer == "mcp" and spec is not None and spec.action.startswith("bank.")  # a bank action the MCP server relays
        # relayed: the worker's own token and agent claim ride the server's certificate, so the row names the worker as a
        # direct call would and keeps the relaying certificate apart (`via`); the Decider's subject stays `mcp`
        PEER_AGENT.set({"agent": "agent", "via": peer} if relayed else {"agent": peer} if isinstance(peer, str) and peer.startswith("agent") else {})
        if spec is not None:
            state["action"], state["route_listeners"] = spec.action, spec.listeners
        if spec is not None and spec.static:
            try:
                decision = await anyio.to_thread.run_sync(self.decider.decide_static, scope, spec.action)  # the audit row fsyncs: not on the loop
            except HTTPException as e:
                return await _refuse(scope, receive, send, e.status_code, e.detail)
            if not decision.allow:
                return await _refuse(scope, receive, send, 403, "forbidden")
        swallow = False

        async def guarded(message):
            nonlocal swallow
            if swallow:
                return
            if message["type"] == "http.response.start" and message["status"] < 400 and not state["decided"]:
                log.error("no policy decision for %s", key)
                swallow = True
                return await JSONResponse({"detail": "no policy decision"}, status_code=500)(scope, receive, send)
            await send(message)

        await self.app(scope, receive, guarded)


def event_from_decision(d: Decision, subject: Subject, *, kind: str, call_id: str | None = None,
                        customer: str | None = None, resource: str | None = None, suppressed: int = 0) -> AuditEvent:
    ref = SubjectRef(identity=subject.identity, listener=subject.listener, audience=subject.audience,
                     user=subject.user, role=subject.role)
    return AuditEvent(kind=kind, action=d.action, decision="allow" if d.allow else "deny", rule_id=d.rule_id,
                      reason=d.reason, subject=ref, call_id=call_id, customer=customer, resource=resource,
                      suppressed=suppressed, policy=d.policy_sha256)


def _known(ref) -> tuple[frozenset[str], ...]:
    """The extra chain.write argument: the registered id a row's resource ref was validated against at the call site; none for any other ref."""
    return (frozenset({ref}),) if isinstance(ref, RegisteredRef) else ()


class Decider:
    """Builds the subject, runs the library and writes the audit row for one service."""

    def __init__(self, service: str, *, chain: Chain | None, strict_identity: bool,
                 rules: tuple[Rule, ...] = RULES, actions: Mapping[str, ActionSpec] = ACTIONS,
                 clock: Callable[[], float] = lambda: time.monotonic(),  # looked up per call: tests patch time.monotonic
                 wall: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 narrow: Callable[[Decision, Context], Decision] | None = None, sha: str | None = None):
        self.service, self.chain, self.strict = service, chain, strict_identity
        self.rules, self.actions, self.clock, self.wall = rules, actions, clock, wall
        # one hash for every row this service writes, always over the code the rules run: the same rules give the same hash in
        # every service. A caller whose rows run more code (the studio's) passes its own `sha` built the same way.
        self.sha = sha or policy_sha256(rules, actions, code_bytes())
        self.narrow = narrow  # policy blocks after the library: may turn an allow into a deny, never the reverse
        self._id_seen: dict[tuple, int] = {}
        self._id_lock = threading.Lock()  # handlers run on worker threads

    def degrade(self, err: Exception) -> None:
        log.error("audit write failed: %s", type(err).__name__)
        self.chain.degraded = True

    def subject(self, request: Request, *, audience: str | None, bound_call: str | None) -> Subject:
        state = request.scope.get("state", {})
        peer = state.get("peer")
        if peer is not None:
            return Subject(identity=peer, listener=listener_of_peer(peer), audience=audience, bound_call=bound_call)
        if self.strict:
            deny = Decision(False, state.get("action", "route.unknown"), "P29", "identity not allowed", "-")
            try:
                if self.chain is not None:
                    self.chain.write(event_from_decision(
                        deny, Subject(identity=None, listener="internal", audience=None), kind="decision"))
            except AuditUnavailable as e:  # the deny stands; the row is lost
                self.degrade(e)
            raise HTTPException(401, "forbidden")
        listeners = state.get("route_listeners") or frozenset()
        listener = next(iter(listeners)) if len(listeners) == 1 else ("public" if audience == "caller" else "internal")
        return Subject(identity=_AUDIENCE_IDENTITY.get(audience), listener=listener, audience=audience,
                       bound_call=bound_call)

    def identity_mismatch(self, subject: Subject, action: str, expected: str, *, enforced: bool,
                          call_id: str | None = None, customer: str | None = None) -> None:
        """The row for a worker request claiming an agent that is not the call's: P-IDS when the request is refused, P-IDL
        when it only would be (log mode). The row names the certificate's identity and the agent expected; never the claim."""
        reason = f"identity_mismatch: expected agent {expected}" if expected else "identity_mismatch"
        key = (subject.identity, action, call_id)  # repeats fold: the first row, then one per 50 with the count it stands for
        with self._id_lock:
            n = self._id_seen[key] = self._id_seen.get(key, 0) + 1
            if len(self._id_seen) > 4096:
                self._id_seen.clear()
        if n > 1 and n % 50:
            return
        try:
            if self.chain is not None:
                self.chain.write(AuditEvent(kind="decision", action=action, decision="deny", rule_id="P-IDS" if enforced else "P-IDL",
                                            reason=reason, subject=SubjectRef(identity=subject.identity, listener=subject.listener,
                                                                              audience=subject.audience), call_id=call_id,
                                            customer=customer, suppressed=49 if n > 1 else 0))
        except AuditUnavailable as e:  # a refusal stands without its row; log mode lets the request through
            self.degrade(e)

    def ctx(self, call_facts: Any = None, **limits: float) -> Context:
        return Context(now=self.clock(), wall=self.wall(), call=call_facts, limits=limits)

    def decide(self, request: Request, subject: Subject, action: str, resource: Resource, ctx: Context, *,
               call_id: str | None = None, customer: str | None = None, resource_ref: str | None = None,
               on_deny: Callable[[Decision], int | None] | None = None, defer: bool = False) -> Decision:
        """`on_deny` runs once for a refusal (chain or not) and returns the suppressed count the row carries, or None
        when the row is folded into an earlier one and none is written. `defer` holds back an allow's row: the caller
        writes it with attempt() before the act, or writes none when the act is refused first. A deny is written as ever."""
        return self._decide(request.scope, subject, action, resource, ctx, call_id, customer, resource_ref, on_deny, defer)

    def _decide(self, scope, subject, action, resource, ctx, call_id=None, customer=None, resource_ref=None,
                on_deny=None, defer=False) -> Decision:
        d = self._narrowed(authorize(subject, action, resource, ctx, rules=self.rules, actions=self.actions, sha=self.sha), ctx)
        suppressed = 0
        if on_deny is not None and not d.allow:
            folded = on_deny(d)
            if folded is None:  # folded into an earlier row: write none
                return d
            suppressed = folded
        if not (d.allow and defer):
            self.attempt(subject, d, call_id=call_id, customer=customer, resource_ref=resource_ref, suppressed=suppressed)
        if d.allow:
            state = scope.setdefault("state", {})
            state["decided"], state["decision"], state["subject"] = True, d, subject  # the outcome row names the same subject
        return d

    def _narrowed(self, d: Decision, ctx: Context) -> Decision:
        """Before any row is written, so a narrowed deny is recorded as the deny. Only a deny is taken from the hook."""
        if not d.allow or self.narrow is None:
            return d
        try:
            n = self.narrow(d, ctx)
        except Exception as e:  # fail closed: an unreadable policy block denies
            log.error("policy narrowing failed: %s", type(e).__name__)
            return Decision(False, d.action, "PN-ERR", "narrowing failed", d.policy_sha256)
        return d if n.allow else n

    def attempt(self, subject: Subject, d: Decision, *, call_id: str | None = None, customer: str | None = None,
                resource_ref: str | None = None, suppressed: int = 0) -> None:
        """The decision's row; for an allow it is written before the act, so a failed write blocks the act (503)."""
        spec = self.actions.get(d.action)
        if self.chain is not None and not (d.allow and spec is not None and not spec.audit_allow):
            kind = "attempt" if d.allow and spec is not None and spec.state_changing else "decision"
            try:
                self.chain.write(event_from_decision(d, subject, kind=kind, call_id=call_id, customer=customer,
                                                     resource=resource_ref, suppressed=suppressed), *_known(resource_ref))
            except AuditUnavailable as e:
                self.degrade(e)
                if d.allow:  # nothing runs that could not be recorded
                    raise HTTPException(503, "audit unavailable") from None

    def outcome(self, request: Request, subject: Subject, action: str, *, ok: bool, reason: str = "",
                call_id: str | None = None, customer: str | None = None, resource_ref: str | None = None) -> None:
        if self.chain is None:
            return
        try:
            earlier = request.scope.get("state", {}).get("decision")
            ref = SubjectRef(identity=subject.identity, listener=subject.listener, audience=subject.audience,
                             user=subject.user, role=subject.role)
            self.chain.write(AuditEvent(
                kind="outcome", action=action, decision="ok" if ok else "error",
                rule_id=earlier.rule_id if earlier else "P-ERR", reason=reason, subject=ref, call_id=call_id,
                customer=customer, resource=resource_ref, policy=earlier.policy_sha256 if earlier else "-"), *_known(resource_ref))
        except Exception as e:  # never raises: the act already happened
            self.degrade(e)

    def decide_static(self, scope, action: str, listener: str | None = None) -> Decision:
        """A route decided with no handler. `listener` is the one the request arrived on; without it, the peer's, else the route's."""
        state = scope.get("state", {})
        peer = state.get("peer")
        if listener is None:
            routed = state.get("route_listeners") or frozenset()
            listener = listener_of_peer(peer) if peer is not None else next(iter(routed)) if len(routed) == 1 else "public"
        # lenient, as subject(): no peer is a test client, so the listener names the identity; never for an action a
        # peer-only identity may take (the destructive staff acts): no peer stays no identity, and the rule denies it
        if peer is None and not self.strict and not any(action in r.actions and r.identities & PEER_ONLY for r in self.rules):
            peer = ("browser" if listener == "public" else "e2e" if action in ("test.reset_bank", "staff.bank_counts")
                    else "console" if action.startswith("staff.") else "agent")
        return self._decide(scope, Subject(identity=peer, listener=listener, audience=None), action, Resource("page"), self.ctx())

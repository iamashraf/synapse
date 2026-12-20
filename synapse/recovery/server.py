"""The recovery gate's HTTPS API: GET /v1/health and POST /v1/recover, mutual TLS, one caller identity (`recovery-agent`)."""
import json
import logging
import re
import secrets
import ssl
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from synapse.audit.chain import Chain
from synapse.audit.keys import KeyRing, keygen
from synapse.recovery import audit, health
from synapse.recovery.execute import Outcome
from synapse.recovery.health import Runner
from synapse.recovery.policy import ALLOWED, Allow, PolicyState, Snapshot, decide
from synapse.tls.files import TlsFolder, server_context
from synapse.tls.identity import peer_identity

log = logging.getLogger("synapse.recovery")

CALLER = "recovery-agent"
MAX_BODY = 4096
REASON_CODES = ("service_absent", "health_check", "error_share", "latency", "alert_firing")
HANDSHAKE_S = 10.0
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}")
_SAFE_NAME = re.compile(r"[a-z][a-z-]{0,39}")
# decide() error/reason -> registered audit reason
_DENY_REASON = {"not_unhealthy": "service healthy", "service_not_allowed": "not allowed", "held": "held",
                "swap_high": "host swap high", "stop_file": "stop file", "cooldown": "cooldown",
                "hourly_cap": "hourly cap", "global_cap": "global cap"}


@dataclass
class Deps:
    runner: Runner
    clock: Callable[[], float]
    state_path: Path
    stop_file: Path
    chain: Chain | None
    recover: Callable[[str, bool], Outcome]
    dry_run: bool
    host: str = "127.0.0.1"


def open_chain(root: Path) -> Chain:
    keys = root / "keys"
    keygen(keys, if_absent=True)
    chain = Chain("recovery", root / "audit", KeyRing(keys))
    chain.open()
    return chain


def trace_id_of(traceparent) -> str:
    m = _TRACEPARENT.fullmatch(traceparent) if isinstance(traceparent, str) else None
    return m.group(1) if m and int(m.group(1), 16) else secrets.token_hex(16)


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler, deps: Deps, folder: Path | None):
        super().__init__(addr, handler)
        self.deps, self.folder = deps, folder
        self.state_lock = threading.Lock()  # PolicyState has no lock of its own
        self.inflight = False
        self.peer: Callable = lambda conn: peer_identity(conn.getpeercert())  # tests replace this on a plain socket
        self._ctx = server_context(folder, require_client_cert=True) if folder else None
        self._tls = TlsFolder(folder) if folder else None
        self._seen = self._tls.fingerprint() if folder else None

    def _context(self) -> ssl.SSLContext:
        # 24 h leaves: pick up a renewed certificate without a restart; a bad new one keeps the old context.
        if self._tls.fingerprint() != self._seen:
            try:
                self._ctx = server_context(self.folder, require_client_cert=True)
                self._seen = self._tls.fingerprint()
            except ValueError as e:
                log.warning("tls reload failed: %s", e)
        return self._ctx

    def get_request(self):
        sock, addr = super().get_request()
        if self._ctx is None:
            return sock, addr
        # Handshake runs in the worker thread (finish_request) so a stalled client cannot block accept.
        return self._context().wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr

    def finish_request(self, request, client_address):
        if self._ctx is not None:
            try:
                request.settimeout(HANDSHAKE_S)
                request.do_handshake()
            except (ssl.SSLError, OSError):
                return
        super().finish_request(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    timeout = 30

    def log_message(self, *args):
        pass

    def _send(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _routes(self, method: str) -> bool:
        path = self.path.split("?", 1)[0]
        known = {"/v1/health": "GET", "/v1/recover": "POST"}
        if path not in known:
            self._send(404, {"ok": False, "error": "not_found"})
        elif known[path] != method:
            self._send(405, {"ok": False, "error": "method_not_allowed"})
        else:
            return True
        return False

    def do_GET(self):
        if not self._routes("GET"):
            return
        peer = self.server.peer(self.connection)
        if peer != CALLER:
            return self._send(403, {"ok": False, "error": "forbidden_identity"})
        d = self.server.deps
        with self.server.state_lock:
            body = health.collect(d.runner, PolicyState.load(d.state_path), d.clock())
        self._send(200, body)

    def do_POST(self):
        if not self._routes("POST"):
            return
        req = self._body()
        if req is None:
            return self._send(400, {"ok": False, "error": "bad_request"})
        service, trace = req["service"], trace_id_of(req.get("traceparent"))
        peer = self.server.peer(self.connection)
        name = service if _SAFE_NAME.fullmatch(service) else "unknown"
        if peer != CALLER:
            self._record("deny", name, "not allowed", peer or "unknown", trace)
            return self._send(403, {"ok": False, "error": "forbidden_identity"})
        code, body = self._recover(service, name, peer, trace)
        self._send(code, body)

    def _body(self) -> dict | None:
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= MAX_BODY:
                return None
            req = json.loads(self.rfile.read(n))
        except (ValueError, OSError):
            return None
        if not isinstance(req, dict) or not isinstance(req.get("service"), str) or req.get("reason_code") not in REASON_CODES:
            return None
        return req

    def _record(self, decision: str, name: str, reason: str, peer: str, trace: str) -> int | None:
        chain = self.server.deps.chain
        return audit.record(chain, decision, name, reason, peer, trace) if chain else None

    def _recover(self, service: str, name: str, peer: str, trace: str) -> tuple[int, dict]:
        srv, d = self.server, self.server.deps
        with srv.state_lock:
            if srv.inflight:
                return 409, {"ok": False, "error": "busy"}
            st = PolicyState.load(d.state_path)
            now = d.clock()
            snap = health.service_snapshot(d.runner, service, st, now) if service in ALLOWED else Snapshot("absent", "none", 0.0, 0.0, now)
            decision = decide(service, snap, st, d.stop_file.exists())
            if not isinstance(decision, Allow):
                self._record("deny", name, _DENY_REASON.get(decision.reason or decision.error, "not allowed"), peer, trace)
                if decision.error == "not_unhealthy":
                    return 409, {"ok": False, "error": "not_unhealthy", "service": service, "state": snap.state, "health": snap.health}
                if decision.error == "escalate":
                    return 429, {"ok": False, "error": "escalate", "reason": decision.reason}
                return decision.status, {"ok": False, "error": decision.error}
            self._record("allow", name, "allowed", peer, trace)
            st.record_attempt(service, now)  # before the recreate: a crash mid-recovery still counts
            srv.inflight = True
        try:
            out = d.recover(service, d.dry_run)
        finally:
            with srv.state_lock:
                srv.inflight = False
        return self._outcome(out, service, name, peer, trace)

    def _outcome(self, out: Outcome, service: str, name: str, peer: str, trace: str) -> tuple[int, dict]:
        d = self.server.deps
        if out.ok:
            row = self._record("ok", name, "recreated", peer, trace)
            return 200, {"ok": True, "service": service, "result": "dry_run" if d.dry_run else "healthy",
                         "seconds": out.seconds, "audit_row": row, "trace_id": trace}
        if out.error == "busy":
            self._record("error", name, "lock busy", peer, trace)
            return 409, {"ok": False, "error": "busy"}
        if out.held:
            with self.server.state_lock:
                st = PolicyState.load(d.state_path)
                st.hold(service, reason=out.error or "recovery_failed")
        self._record("error", name, "posture mismatch" if out.error == "posture_mismatch" else "recovery failed", peer, trace)
        return 502, {"ok": False, "error": "recovery_failed", "held": out.held}


def make_server(folder: Path | None, port: int, deps: Deps) -> ThreadingHTTPServer:
    """HTTPS with a required client certificate; folder=None serves plain HTTP for in-process tests only."""
    return _Server((deps.host, port), _Handler, deps, folder)

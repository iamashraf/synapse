"""The demo-1 contract world: the real gateway app and the real call-state app, in process, no sockets.

Every request to call-state (the test clients and the gateway's client) goes through the real PolicyMiddleware
(synapse.tls.asgi) with the real CALLSTATE table, and each client states its peer identity (`browser`, `agent` for the worker, `console` for the gateway) the way a certificate would.
The gateway's HttpCallState client talks to call-state through `transport`, carrying `X-Staff-Token`; the hub is polled by hand (`world.poll()`).
"""
import asyncio
import json
import os
import re
import threading
from dataclasses import dataclass, field

from fastapi.testclient import TestClient

import httpx

from flow_registry_fixtures import ACTOR, CHANNEL, add, publish, roots
from seeded import studio_catalogue
from synapse.callstate.store import END_REASONS
from flow_registry_fixtures import clock as _flow_clock
from synapse.callstate.app import create_app as callstate_app
from synapse.callstate.limits import InMemoryCallLimiter
from synapse.console.app import create_app as console_app
from synapse.console.callstate_client import HttpCallState
from synapse.console.calls_api import CallsConfig
from synapse.console.flows_api import FlowsConfig
from synapse.flow import lines
from synapse.tls.asgi import PolicyMiddleware
from synapse.tls.policies import CALLSTATE

PW = "correct horse battery"
GW_HOST = "127.0.0.1:8900"
GW_ORIGIN = "http://" + GW_HOST
CS_ORIGIN = "http://127.0.0.1:8800"

# planted secrets: none may appear in any response body or SSE frame
PIN = "4821"
SID = "PA_first"  # the caller's participant sid
TOKEN = "tok_9f8e7d6c5b4a39281706f5e4d3c2b1a0"
CARD = "4111 1111 1111 1111"  # Luhn-valid test number
PLANTED_TEXT = f"my pin is {PIN} and my token is {TOKEN} and my card is {CARD}"
PLANTED = (re.compile(rf"(?<![0-9a-zA-Z]){PIN}(?![0-9a-zA-Z])"), re.compile(re.escape(TOKEN)),
           re.compile(r"4111[ -]?1111[ -]?1111[ -]?1111"))

HEX32 = re.compile(r"[0-9a-f]{32}")
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z")  # RFC 3339 UTC
SNAKE = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")
NONE = type(None)


def _ok(value, spec) -> bool:
    if isinstance(spec, re.Pattern):
        return isinstance(value, str) and spec.fullmatch(value) is not None
    if isinstance(spec, (set, frozenset)):  # one of these literals
        return value in spec
    if isinstance(spec, tuple):  # any of these specs
        return any(_ok(value, s) for s in spec)
    if spec is NONE:
        return value is None
    if spec is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, spec)


def check(payload, spec, notes: list, where="$") -> list[str]:
    """Problems of `payload` against `spec`: a dict of key -> spec, [spec] for a list of items, or a leaf spec.

    A missing, mistyped or non-snake_case key is a problem. An extra key is only a note (parsers ignore unknown fields)."""
    if isinstance(spec, dict):
        if not isinstance(payload, dict):
            return [f"{where}: want object, got {type(payload).__name__}"]
        bad = [f"{where}.{k}: missing" for k in spec if k not in payload]
        bad += [f"{where}.{k}: not snake_case" for k in payload if not SNAKE.fullmatch(k)]
        notes += [f"{where}.{k}: extra field (ignored)" for k in payload if k not in spec]
        for k in spec:
            if k in payload:
                bad += check(payload[k], spec[k], notes, f"{where}.{k}")
        return bad
    if isinstance(spec, list):
        if not isinstance(payload, list):
            return [f"{where}: want list, got {type(payload).__name__}"]
        return [p for i, item in enumerate(payload) for p in check(item, spec[0], notes, f"{where}[{i}]")]
    return [] if _ok(payload, spec) else [f"{where}: {payload!r} is not {spec!r}"]


def must(payload, spec, notes, where="$"):
    problems = check(payload, spec, notes, where)
    assert not problems, "\n".join(problems)


# ---- contract v1.3 shapes -------------------------------------------------------------------------------------------

CAN = [str]
CALL_ITEM = {"id": HEX32, "line": str, "flow": str, "version": str, "step": str, "step_type": str, "agent": (str, NONE),
             "tier": str, "state": {"live", "ended"}, "started_at": ISO, "step_entered_at": ISO,
             "trace_id": (HEX32, NONE), "can": CAN}
CALL_DETAIL = {**CALL_ITEM, "trace_ref": (str, NONE), "ended_reason": (NONE, set(END_REASONS)),
               "transcript": [{"at": ISO, "who": {"caller", "agent", "system"}, "text": str}],
               "path": [{"step": str, "event": str, "at": ISO}], "graph_ref": {"flow": str, "version": str, "source": str}}
ME = {"user": {"id": str,  # v1.4: every id on the wire is a JSON string
 "name": str, "role": {"agent", "supervisor", "admin"}}, "permissions": [str], "csrf": str,
      "nav": [{"id": str, "label": str, "group": str, "path": str, "icon": str}], "live_updates": bool}
ERROR = {"error": {"code": SNAKE, "message": str, "ref": str}}
SSE_DATA = {"call.started": CALL_ITEM,
            "call.step": {"id": HEX32, "step": str, "event": str, "at": ISO},
            "call.transcript": {"id": HEX32, "at": ISO, "who": {"caller", "agent", "system"}, "text": str},
            "call.ended": {"id": HEX32, "at": ISO, "reason": {"hangup", "closed", "expired"}}}


# ---- clients that remember every body -------------------------------------------------------------------------------

class Rec(TestClient):
    """A client that appends every response body to `bodies`: the scan for planted secrets reads them all."""
    bodies: list

    def request(self, *a, **k):
        r = super().request(*a, **k)
        self.bodies.append(r.text)
        return r


class Peer:
    """ASGI wrapper that states the peer identity of a connection, as the mTLS listener does from the certificate."""

    def __init__(self, app, peer):
        self.app, self.peer = app, peer

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope["state"] = {**scope.get("state", {}), "peer": self.peer}
        await self.app(scope, receive, send)


class Dispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, agent_name, room, metadata):
        self.calls.append((agent_name, room, metadata))


def parse_frames(raw: str) -> list[dict]:
    """SSE text into frames: {event, id, data (parsed JSON), retry, comment}. A block of comment lines is one frame."""
    frames = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        f = {}
        for line in block.split("\n"):
            if line.startswith(":"):
                f["comment"] = line[1:].strip()
            elif ":" in line:
                k, _, v = line.partition(":")
                v = v[1:] if v.startswith(" ") else v
                f[k] = json.loads(v) if k == "data" else v
        if f:
            frames.append(f)
    return frames


def sse(world, client, path="/api/events", headers=None, after=0.5):
    """Read a whole stream. It stays open until the session ends, so the session is ended once the stream has run
    `after / 0.05` passes (the console tick): a count of events, not a wall-clock time, so load cannot cut it short.
    Returns the frames; the raw chunks go to `world.bodies` for the secret scan."""
    from console_fixtures import first_pass_done
    with first_pass_done(max(2, round(after / 0.05))) as done:
        t = threading.Thread(target=lambda: (done.wait(30), world.gw.state.ctx.sessions.destroy_user(client.me["user"]["id"])))
        t.start()
        try:
            r = client.get(path, headers=headers or {})  # Rec.request records the whole body
        finally:
            t.join()
    assert r.status_code == 200, r.text
    return parse_frames(r.text)


class Tap:
    """Reads `GET /api/events` in a thread (the stream never ends). `wait(n)` blocks until n non-retry frames arrived."""

    def __init__(self, client, path="/api/events", headers=None):
        self.raw, self._stop = "", threading.Event()
        self.t = threading.Thread(target=self._run, args=(client, path, headers or {}), daemon=True)
        self.t.start()

    def _run(self, client, path, headers):
        with client.stream("GET", path, headers=headers) as r:
            self.status = r.status_code
            for chunk in r.iter_text():
                self.raw += chunk
                client.bodies.append(chunk)
                if self._stop.is_set():
                    return

    def frames(self):
        return parse_frames(self.raw)

    def wait(self, n, timeout=8.0):
        end = threading.Event()
        for _ in range(int(timeout * 20)):
            if len([f for f in self.frames() if "event" in f]) >= n:
                break
            end.wait(0.05)
        return self.frames()

    def stop(self):
        self._stop.set()


@dataclass
class World:
    root: object
    prompts: object
    dispatcher: Dispatcher
    cs: object  # the call-state FastAPI app
    gw: object  # the gateway FastAPI app
    bodies: list
    notes: list = field(default_factory=list)
    clients: list = field(default_factory=list)

    def _client(self, app, origin, peer=None, **kw):
        # every call-state client goes through the real PolicyMiddleware(CALLSTATE); peer None is a connection with no identity
        c = Rec(Peer(PolicyMiddleware(app, CALLSTATE), peer) if app is self.cs else app, base_url=origin, headers={"Origin": origin}, raise_server_exceptions=False, **kw)
        c.bodies = self.bodies
        return c

    def add_admin(self, name="alice", password=PW, role="admin"):
        """What `python -m synapse.console users add` calls."""
        self.gw.state.ctx.users.add_user(name, password, role)

    def cs_as(self, peer):
        return self._client(self.cs, CS_ORIGIN, peer)  # peer None: a connection with no identity

    def session(self, name="sue", password=PW):  # sue is the supervisor: admin has no calls.* (set-up only)
        """A new gateway client, logged in; `.h` is the CSRF header."""
        c = self._client(self.gw, GW_ORIGIN)
        assert c.post("/api/login", json={"username": name, "password": password}).status_code == 204
        c.me = c.get("/api/me").json()
        c.h = {"X-CSRF-Token": c.me["csrf"]}
        return c

    def start_call(self):
        """What the browser does: POST /calls (the line defaults to main), then keypad verify. Returns the call dict plus
        `worker_token` (read server-side: the browser never sees it)."""
        call = self.browser.post("/calls").json()
        call["worker_token"] = self.cs.state.calls[call["call_id"]]["worker_token"]
        call["agent"] = "front_door"  # the agent the worker acts as (X-Synapse-Agent); call-state refuses any other
        r = self.worker.post(f"/calls/{call['call_id']}/caller_joined", json={"sid": SID},  # verify needs a recorded participant
                             headers={"Authorization": f"Bearer {call['worker_token']}", "X-Synapse-Agent": call["agent"]})
        assert r.status_code == 200, r.text
        r = self.browser.post(f"/calls/{call['call_id']}/verify", headers={"X-Keypad-Token": call["keypad_token"]},
                              json={"customer_id": "C1001", "pin": PIN, "card_last4": "1111"})
        assert r.status_code == 200, r.text
        return call

    def move_to_lost_card(self, call):
        """The worker's handoff, then its join: the flow position moves front -> lost_card."""
        h = {"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": SID}
        cid = call["call_id"]
        assert self.worker.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers={**h, "X-Synapse-Agent": call["agent"]}).status_code == 200
        call["agent"] = "lost_card"  # the incoming agent joins
        r = self.worker.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers={**h, "X-Synapse-Agent": call["agent"]})
        assert r.status_code == 200, r.text

    def transcript(self, call, who, text):
        call["seq"] = call.get("seq", -1) + 1  # call-state's W1 body needs `seq` (routes.md says {who, text}: see the mismatch log)
        return self.worker.post(f"/calls/{call['call_id']}/transcript", json={"who": who, "text": text, "seq": call["seq"]},
                                headers={"Authorization": f"Bearer {call['worker_token']}", "X-Caller-Sid": SID, "X-Synapse-Agent": call["agent"]})

    def poll(self):
        """One poll of call-state's event feed by the gateway's hub (the lifespan poller does not run in tests)."""
        asyncio.run(self.gw.state.hub.poll_once())

    def audit_rows(self):
        p = self.audit_path
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def end(self, call):
        return self.browser.post(f"/calls/{call['call_id']}/end", headers={"X-Keypad-Token": call["keypad_token"]})


class CallableTransport(httpx.AsyncBaseTransport):
    """Lets a test pass a plain function as `transport`: it gets the httpx request and returns a response or raises. It runs
    in a daemon thread and is given `timeout` seconds, so a function that hangs ends as an httpx.ReadTimeout (call-state down)."""

    def __init__(self, fn, timeout=5.0):
        self.fn, self.timeout = fn, timeout

    async def handle_async_request(self, request):
        loop, fut = asyncio.get_running_loop(), asyncio.get_running_loop().create_future()

        def run():
            try:
                out = ("ok", self.fn(request))
            except BaseException as e:  # noqa: BLE001 - handed to the caller whatever it is
                out = ("err", e)
            loop.call_soon_threadsafe(lambda: fut.done() or (fut.set_result(out)))

        threading.Thread(target=run, daemon=True).start()
        try:
            kind, val = await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError:
            raise httpx.ReadTimeout("call-state did not answer", request=request) from None
        if kind == "err":
            if isinstance(val, OSError):  # what a real httpx transport does with a socket error
                raise httpx.ConnectError(str(val), request=request) from None
            raise val
        return val


class Clock:
    """ONE clock for both apps: the gateway (session expiry) and call-state (call expiry). `advance(seconds)` moves both."""

    def __init__(self, t=1_700_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += seconds


DEFAULT_STAFF_SECRET = "stAffT0kenContractTests9xQ2mLpV7sWd4Yc8"  # 32+ characters: call-state refuses a shorter token
USE_DEFAULT = object()


def build_world(tmp_path, *, transport=None, clock=None, staff_secret=DEFAULT_STAFF_SECRET, staff_token_file=USE_DEFAULT,
                monkeypatch=None) -> World:
    """The real gateway over the real call-state, in memory.

    transport: replaces the in-memory ASGI transport between gateway and call-state: an httpx async transport, or a plain
    function(request) -> response that may raise or hang (a hang is cut off after 5 s as a timeout).
    clock: a callable, or an object with advance(seconds); given to both apps. Default: a fresh Clock.
    staff_secret: what the gateway presents as X-Staff-Token; a test may pass a wrong or empty one.
    staff_token_file: the token call-state holds in its mode-600 STAFF_TOKEN_FILE (default: DEFAULT_STAFF_SECRET); a short
    string gives a short file, None gives no file (call-state answers 503 on /staff/*).
    monkeypatch: sets STAFF_TOKEN_FILE through it when given (use the `world` fixture), else in os.environ.
    The three are also held on the World (`w.transport`, `w.clock`, `w.staff_secret`)."""
    clock = clock or Clock()
    root, prompts = roots(tmp_path)
    add(root, prompts)
    publish(root, prompts, "v001")  # the flow of demo-1, bound from the command line
    lines.bind("main", "lost_card_line", "v001", number=None, label="main", exposure="public", actor=ACTOR,
               channel=CHANNEL, approval=None, now=_flow_clock, root=root)
    tmp_path.mkdir(parents=True, exist_ok=True)
    token = DEFAULT_STAFF_SECRET if staff_token_file is USE_DEFAULT else staff_token_file
    path = tmp_path / "staff-token"
    if token is not None:
        path.write_text(token)
        path.chmod(0o600)
    if monkeypatch:
        monkeypatch.setenv("STAFF_TOKEN_FILE", str(path))
    else:
        os.environ["STAFF_TOKEN_FILE"] = str(path)
    disp = Dispatcher()
    cs = callstate_app(dispatcher=disp, audit_path=str(tmp_path / "audit.jsonl"), flows_root=root, prompts_root=prompts,
                       clock=clock, limiter=InMemoryCallLimiter(1000, 60.0, 1000, 600.0, 100, 1000))
    if callable(transport) and not isinstance(transport, httpx.AsyncBaseTransport):
        transport = CallableTransport(transport)
    transport = transport or httpx.ASGITransport(app=Peer(PolicyMiddleware(cs, CALLSTATE), "console"))
    client = httpx.AsyncClient(transport=transport, base_url=CS_ORIGIN, timeout=5,
                               headers={"Origin": CS_ORIGIN, "X-Staff-Token": staff_secret})
    gw = console_app(data_dir=tmp_path / "console", insecure_loopback_cookies=True, clock=clock,
                     flows=FlowsConfig(root=root, prompts_root=prompts, catalogue=studio_catalogue),
                     calls=CallsConfig(client=HttpCallState(CS_ORIGIN, client, staff_token=staff_secret), poll_interval=0.02, ping_interval=0.1, tick=0.05))
    w = World(root, prompts, disp, cs, gw, [])
    w.clock, w.staff_secret, w.staff_token_file, w.audit_path = clock, staff_secret, path, tmp_path / "audit.jsonl"
    w.browser, w.worker, w.console = w.cs_as("browser"), w.cs_as("agent"), w.cs_as("console")
    w.console.headers["X-Staff-Token"] = staff_secret  # the gateway's call-state client, until it has a real one
    w.transport = transport
    w.add_admin()
    w.add_admin("sue", role="supervisor")
    w.poll()  # the first poll only sets the cursor to now: events after it reach the stream
    return w

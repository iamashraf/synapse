import hashlib
import logging
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request

from synapse.pki.spec import AGENTS
from synapse.pki.spec import IDENTITIES
from synapse.pki.store import write_identity
from synapse.tls import client as tls_client
from synapse.tls import probe as tls_probe
from synapse.tls.asgi import Listener, check_policy
from synapse.tls.client import AsyncRotatingTransport, ClientTls, RotatingTransport
from synapse.tls.files import TlsFolder, client_context, public_context, server_context
from synapse.tls.identity import allowed, peer_identity
from synapse.tls.policies import CALLSTATE, KNOWLEDGE, MEMORY, STT, TTS
from tests.tlsutil import NOW, LiveServer, issue_client_with_uris, make_pki, raw_ctx

ROOT = Path(__file__).resolve().parent.parent
POLICY = {k: frozenset(v) for k, v in {
    "GET /healthz": {"*"},
    "GET /calls/{call_id}/state": {"agent", "memory"},
    "POST /calls": {"browser"},
    "POST /echo": {"agent"},
}.items()}


def make_app() -> tuple[FastAPI, list[int]]:
    calls: list[int] = []
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.get("/healthz")
    def healthz(request: Request):
        return {"status": "ok", "peer": request.state.peer}

    @app.get("/calls/{call_id}/state")
    def state(call_id: str, request: Request):
        return {"call": call_id, "peer": request.state.peer}

    @app.post("/calls")
    def create(request: Request):
        return {"peer": request.state.peer}

    @app.post("/echo")
    async def echo(request: Request):
        calls.append(1)
        return {"n": len(await request.body())}

    return app, calls


class Srv:
    def __init__(self, live_server: LiveServer, live: Path, calls: list[int], tmp_path: Path, ca) -> None:
        self.server, self.live, self._calls, self.tmp_path, self.ca = live_server, live, calls, tmp_path, ca
        self.internal, self.public = live_server.ports["internal"], live_server.ports["public"]

    @property
    def calls(self) -> int:
        return len(self._calls)

    def request(self, port: int, method: str, path: str, client: str | None, *, body: bytes | None = None, sni: str = "callstate",
                http: httpx.Client | None = None) -> httpx.Response:
        url = f"https://127.0.0.1:{port}{path}"
        if http:
            return http.request(method, url, content=body, extensions={"sni_hostname": sni})
        with httpx.Client(verify=raw_ctx(self.live, client), timeout=10) as c:
            return c.request(method, url, content=body, extensions={"sni_hostname": sni})

    def serial(self, port: int, client: str | None = "agent-client", sni: str | None = "callstate") -> str:
        ctx = raw_ctx(self.live, client)
        ctx.check_hostname = False
        with socket.create_connection(("127.0.0.1", port), timeout=5) as raw, ctx.wrap_socket(raw, server_hostname=sni) as s:
            return s.getpeercert()["serialNumber"]

    def renew(self, folder: str, **kw) -> None:
        name, role = folder.rsplit("-", 1)
        write_identity(self.live, folder, self.ca.issue(IDENTITIES[name], role, kw.get("now", NOW)))


@pytest.fixture
def srv(tmp_path, monkeypatch):
    monkeypatch.setenv("TLS_RELOAD_SECONDS", "0.2")
    ca = make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    app, calls = make_app()
    listeners = [Listener("internal", "127.0.0.1", 0, live / "callstate-server", True),
                 Listener("public", "127.0.0.1", 0, live / "callstate-server", False, anonymous="browser")]
    with LiveServer(app, listeners, POLICY) as server:
        yield Srv(server, live, calls, tmp_path, ca)


def wait_for(cond, timeout: float) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


# identity, policy tables

def test_peer_identity_reads_exactly_one_spiffe_uri():
    ok = {"subjectAltName": (("DNS", "x"), ("URI", "spiffe://synapse.internal/agent"))}
    assert peer_identity(ok) == "agent"
    assert peer_identity(None) is None and peer_identity({}) is None
    for bad in ("spiffe://other.internal/agent", "spiffe://synapse.internal/Agent", "spiffe://synapse.internal/agent/x",
                "https://synapse.internal/agent", "spiffe://synapse.internal/"):
        assert peer_identity({"subjectAltName": (("URI", bad),)}) is None
    two = {"subjectAltName": (("URI", "spiffe://synapse.internal/agent"), ("URI", "spiffe://synapse.internal/ops"))}
    assert peer_identity(two) is None


def test_allowed_is_deny_by_default_and_star_never_means_browser():
    policy = {"a": frozenset({"agent"}), "b": frozenset({"*"}), "c": frozenset({"browser"})}
    assert allowed(policy, "a", "agent") and not allowed(policy, "a", "memory") and not allowed(policy, "a", None)
    assert allowed(policy, "b", "ops") and not allowed(policy, "b", "browser") and not allowed(policy, "b", None)
    assert allowed(policy, "c", "browser")
    assert not allowed(policy, "missing", "agent")


def test_policy_tables_cover_the_plan():
    assert CALLSTATE["POST /calls/{call_id}/end"] == {"browser", *AGENTS}
    assert CALLSTATE["GET /calls/{call_id}/state"] == {*AGENTS, "memory", "knowledge"}
    assert all(CALLSTATE[k] == {"browser"} for k in ("POST /calls", "POST /calls/{call_id}/verify", "MOUNT /sdk", "MOUNT /"))
    assert {"GET", "POST", "DELETE"} == {k.split()[0] for k in MEMORY if k.endswith("/memory")}
    assert KNOWLEDGE["POST /search"] == AGENTS and KNOWLEDGE["POST /answers"] == AGENTS
    assert TTS["POST /v1/audio/speech"] == AGENTS and STT["GET /v1/models"] == {"agent", "ops"}
    assert all(p["GET /healthz"] == {"*"} for p in (CALLSTATE, MEMORY, KNOWLEDGE, TTS))


def test_every_callstate_route_is_in_the_policy_table(tmp_path):
    from synapse.callstate.app import create_app as callstate_app

    class Dispatcher:
        def dispatch(self, *a):
            pass

    app = callstate_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "a.jsonl"))
    # the service adds /healthz and the two mounts and turns the docs routes off; every other route needs a row
    docs = {"GET /docs", "GET /docs/oauth2-redirect", "GET /openapi.json", "GET /redoc"}
    with pytest.raises(ValueError) as e:
        check_policy(app, {})
    listed = set(__import__("ast").literal_eval(str(e.value).split("no entry for ")[1].split("; entry without")[0]))
    assert listed - docs <= set(CALLSTATE), sorted(listed - docs - set(CALLSTATE))
    flow = [k for k in CALLSTATE if "/calls/{call_id}/flow" in k]
    assert sorted(flow) == sorted(["GET /calls/{call_id}/flow", "GET /calls/{call_id}/flow/graph",
                                   "POST /calls/{call_id}/flow/event", "POST /calls/{call_id}/flow/turn",
                                   "POST /calls/{call_id}/flow/entered", "POST /calls/{call_id}/flow/spoken",
                                   "POST /calls/{call_id}/flow/hold"])
    assert all(CALLSTATE[k] == AGENTS for k in flow)
    assert CALLSTATE["POST /calls/{call_id}/transcript"] == AGENTS
    assert CALLSTATE["PATCH /calls/{call_id}/transcript/{seq}"] == CALLSTATE["POST /calls/{call_id}/speaking"] == AGENTS
    assert {k: v for k, v in CALLSTATE.items() if "/staff/" in k} == {
        "GET /staff/bank/counts": {"e2e"},
        "GET /staff/calls": {"console"}, "GET /staff/calls/{call_id}": {"console"},
        "GET /staff/calls/{call_id}/actions": {"console"},  # P30 staff.call_actions_read
        "GET /staff/calls/{call_id}/refusals": {"console"}, "GET /staff/refusals": {"console"},  # P30 staff.refusals_read
        "GET /staff/calls/{call_id}/explain": {"console"},  # P30 staff.call_explain_read
        "GET /staff/prompts/usage": {"console"},  # P30 staff.prompt_usage_read
        "GET /staff/health/calls": {"console"},  # P30 staff.health_calls_read
        "GET /staff/connectors/breakers": {"console"},  # P30 staff.breakers_read
        "GET /staff/calls/{call_id}/state": {"console", "e2e"}, "GET /staff/events": {"console", "observer"},
        "GET /staff/customers/{customer_id}/voice": {"console", "e2e"}, "GET /staff/voice/summary": {"console", "e2e"},
        "GET /staff/customers/{customer_id}/locks": {"console"}, "POST /staff/customers/ref": {"console"},
        "POST /staff/flows/reload": {"console"}, "GET /staff/flows/adopted": {"console"},
        "GET /staff/simulator/phone/{call_id}": {"console"},
        # human in the loop: rule P39 names the console identity only (call-state checks the X-Staff-Role itself)
        "POST /staff/calls/{call_id}/coach": {"console"}, "GET /staff/approvals": {"console"},
        "POST /staff/approvals/{rid}/claim": {"console"}, "POST /staff/approvals/{rid}/decide": {"console"},
        "GET /staff/calls/{call_id}/correction": {"console"}, "POST /staff/calls/{call_id}/correct": {"console"},
        "POST /staff/calls/{call_id}/review-scores": {"console"},
        # the 22 staff escalation routes: rule P4D names the console identity only (call-state checks X-Staff-Token and the role)
        **{k: {"console"} for k in ("PUT /staff/presence", "POST /staff/heartbeat", "POST /staff/leaving", "POST /staff/wrapup", "GET /staff/escalations/offers",
                                    "POST /staff/escalations/{eid}/accept", "POST /staff/escalations/{eid}/decline",
                                    "POST /staff/escalations/{eid}/say", "POST /staff/escalations/{eid}/hand_back", "GET /staff/escalations/mine", "GET /staff/escalations/handled",
                                    "GET /staff/monitor", "GET /staff/routing/mode", "PUT /staff/routing/mode", "GET /staff/routing", "PUT /staff/routing",
                                    "POST /staff/calls/{call_id}/monitor", "DELETE /staff/calls/{call_id}/monitor",
                                    "POST /staff/calls/{call_id}/monitor/renew", "GET /staff/escalations/aside",
                                    "GET /staff/escalations/{eid}/transfer_targets", "POST /staff/escalations/{eid}/transfer",
                                    "POST /staff/calls/{call_id}/take_over", "POST /staff/calls/{call_id}/end", "POST /staff/escalations/{eid}/end_call")}}  # take_over


def test_staff_escalation_routes_allow_exactly_the_identities_rule_p4d_names():
    from synapse.policy.routes import ESCALATION_ROUTES
    from synapse.policy.rules import RULES
    p4d = next(r for r in RULES if r.id == "P4D")
    staff = {k: v for k, v in ESCALATION_ROUTES.items() if "/staff/" in k}
    assert len(staff) == 25 and {v.action for v in staff.values()} == set(p4d.actions)
    for k in staff:
        assert CALLSTATE[k] == set(p4d.identities) == {"console"}, k
    assert CALLSTATE["POST /calls/{call_id}/caller_joined"] == CALLSTATE["POST /calls/{call_id}/closed"] == AGENTS


# contexts

def test_contexts_refuse_a_missing_mismatched_or_expired_folder(tmp_path):
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    with pytest.raises(ValueError, match="TLS folder .*nowhere"):
        server_context(tmp_path / "nowhere", require_client_cert=True)
    with pytest.raises(ValueError, match="expired"):
        client_context(live / "agent-expired-client")
    mismatch = tmp_path / "mismatch"
    mismatch.mkdir()
    for name in ("ca.crt", "tls.crt"):
        (mismatch / name).write_bytes((live / "memory-server" / name).read_bytes())
    (mismatch / "tls.key").write_bytes((live / "tts-server" / "tls.key").read_bytes())
    with pytest.raises(ValueError, match="does not match"):
        server_context(mismatch, require_client_cert=False)
    ok = server_context(live / "memory-server", require_client_cert=True)
    assert ok.verify_mode == ssl.CERT_REQUIRED and ok.minimum_version == ssl.TLSVersion.TLSv1_2
    c = client_context(live / "agent-client")
    assert c.check_hostname and c.verify_mode == ssl.CERT_REQUIRED
    assert public_context().check_hostname


def test_fingerprint_changes_when_a_file_is_replaced(tmp_path):
    ca = make_pki(tmp_path, NOW)
    folder = TlsFolder(tmp_path / "live" / "agent-client")
    before = folder.fingerprint()
    write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
    assert folder.fingerprint() != before
    assert TlsFolder(tmp_path / "nowhere").fingerprint() == (None, None, None)


# server behaviour

def test_valid_allowed_identity_passes(srv):
    r = srv.request(srv.internal, "GET", "/calls/c1/state", "agent-client")
    assert r.status_code == 200 and r.json() == {"call": "c1", "peer": "agent"}


@pytest.mark.parametrize("client", [None, "agent-otherca-client", "agent-expired-client"])
def test_handshake_refusals_never_reach_handler(srv, client):
    with pytest.raises(httpx.TransportError):
        srv.request(srv.internal, "POST", "/echo", client, body=b"hello")
    assert srv.calls == 0


def test_server_cert_as_client_refused(srv):
    with pytest.raises(httpx.TransportError):
        srv.request(srv.internal, "POST", "/echo", "memory-server", body=b"hello")
    assert srv.calls == 0


def test_identity_not_on_allow_list_gets_403_before_body(srv):
    for _ in range(5):  # the refusal must be a response, not a reset, every time
        r = srv.request(srv.internal, "POST", "/echo", "tts-client", body=b"x" * 10_000_000)
        assert r.status_code == 403 and r.json() == {"detail": "identity not allowed"}
    assert srv.calls == 0


def test_browser_listener_refuses_worker_route(srv):
    assert srv.request(srv.public, "GET", "/calls/c1/state", None).status_code == 403
    assert srv.request(srv.public, "POST", "/echo", None, body=b"x").status_code == 403
    assert srv.calls == 0
    r = srv.request(srv.public, "POST", "/calls", None)
    assert r.status_code == 200 and r.json() == {"peer": "browser"}


def test_browser_listener_ignores_a_presented_certificate_for_its_principal(srv):
    # a client certificate offered on the server-only listener is not asked for, so the caller is still the browser
    r = srv.request(srv.public, "GET", "/calls/c1/state", "agent-client")
    assert r.status_code == 403


def test_unknown_route_is_left_to_the_app(srv):
    assert srv.request(srv.internal, "GET", "/nope", "agent-client").status_code == 404


def test_plain_http_to_tls_port_fails(srv):
    with pytest.raises(httpx.TransportError):
        httpx.get(f"http://127.0.0.1:{srv.internal}/healthz", timeout=3)
    with pytest.raises(httpx.TransportError):
        httpx.get(f"http://127.0.0.1:{srv.public}/healthz", timeout=3)


def test_concurrent_connections_keep_their_own_identity(srv):
    clients = {n: httpx.Client(verify=raw_ctx(srv.live, f"{n}-client"), timeout=10) for n in ("agent", "memory")}  # closed below
    seen = []

    def run(name: str) -> None:
        for i in range(20):
            r = srv.request(srv.internal, "GET", f"/calls/{name}{i}/state", None, http=clients[name])
            seen.append((name, r.json()["peer"]))

    threads = [threading.Thread(target=run, args=(n,)) for n in clients]
    [t.start() for t in threads]
    [t.join() for t in threads]
    [c.close() for c in clients.values()]
    assert len(seen) == 40 and all(name == peer for name, peer in seen)


def test_check_policy_names_missing_routes_and_stale_entries():
    app, _ = make_app()
    with pytest.raises(ValueError, match="POST /echo"):
        check_policy(app, {k: v for k, v in POLICY.items() if k != "POST /echo"})
    with pytest.raises(ValueError, match="GET /gone"):
        check_policy(app, {**POLICY, "GET /gone": frozenset({"agent"})})
    check_policy(app, POLICY)


def test_serve_refuses_to_start_when_a_route_has_no_entry(tmp_path):
    make_pki(tmp_path, NOW)
    app, _ = make_app()
    bad = {k: v for k, v in POLICY.items() if k != "POST /echo"}
    with pytest.raises(ValueError, match="POST /echo"):
        with LiveServer(app, [Listener("i", "127.0.0.1", 0, tmp_path / "live" / "callstate-server", True)], bad):
            pass
    with pytest.raises(ValueError, match="TLS folder"):
        with LiveServer(app, [Listener("i", "127.0.0.1", 0, tmp_path / "live" / "absent", True)], POLICY):
            pass


# reload

def test_reload_serves_new_cert_and_keeps_old_connection(srv):
    with httpx.Client(verify=raw_ctx(srv.live, "agent-client"), timeout=10) as c:
        assert srv.request(srv.internal, "GET", "/healthz", None, http=c).status_code == 200
        old = srv.serial(srv.internal)
        srv.renew("callstate-server")
        wait_for(lambda: srv.serial(srv.internal) != old, timeout=5)
        assert srv.request(srv.internal, "GET", "/healthz", None, http=c).status_code == 200  # the same connection still works
    assert srv.serial(srv.public, client=None) != old  # the browser listener reloads too


def test_reload_applies_to_a_client_that_sends_no_server_name(srv):
    old = srv.serial(srv.internal, sni=None)
    srv.renew("callstate-server")
    wait_for(lambda: srv.serial(srv.internal, sni=None) != old, timeout=5)


def test_half_written_pair_is_refused_and_old_cert_kept(srv, caplog):
    caplog.set_level(logging.WARNING, logger="synapse.tls")
    old = srv.serial(srv.internal)
    folder = srv.live / "callstate-server"
    new = srv.ca.issue(IDENTITIES["callstate"], "server", NOW)  # a new certificate, whose key is not on disk yet
    (folder / "tls.crt").write_bytes(new.cert_pem)
    time.sleep(1.0)  # five polls
    assert srv.serial(srv.internal) == old
    refused = [r for r in caplog.records if "tls reload refused for internal" in r.getMessage()]
    assert len(refused) == 1
    (folder / "tls.key").write_bytes(new.key_pem)
    wait_for(lambda: srv.serial(srv.internal) != old, timeout=5)
    assert srv.request(srv.internal, "GET", "/healthz", "agent-client").status_code == 200


def test_reload_refuses_an_expired_pair(srv):
    old = srv.serial(srv.internal)
    srv.renew("callstate-server", now=NOW.replace(year=NOW.year - 1))
    time.sleep(1.0)
    assert srv.serial(srv.internal) == old


# client side

def test_client_tls_reloads_as_a_new_context_and_bumps_version(tmp_path):
    ca = make_pki(tmp_path, NOW)
    tls = ClientTls(tmp_path / "live" / "agent-client", interval=0)
    first = tls.context()
    assert tls.version == 0 and tls.context() is first
    write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
    second = tls.context()
    assert second is not first and tls.version == 1
    # a broken replacement keeps the working context and does not bump the version
    (tmp_path / "live" / "agent-client" / "tls.key").write_bytes(
        (tmp_path / "live" / "tts-client" / "tls.key").read_bytes())
    assert tls.context() is second and tls.version == 1


def test_client_tls_from_env_needs_a_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("TLS_CLIENT_DIR", raising=False)
    with pytest.raises(ValueError, match="TLS_CLIENT_DIR"):
        ClientTls.from_env()
    monkeypatch.setenv("TLS_CLIENT_DIR", str(tmp_path / "absent"))
    with pytest.raises(ValueError, match="TLS folder"):
        ClientTls.from_env()


def test_rotating_transport_switches_on_new_version(tmp_path, monkeypatch):
    made, closed = [], []

    class Fake(httpx.BaseTransport):
        def __init__(self, ctx):
            made.append(ctx)

        def close(self):
            closed.append(self)

    ca = make_pki(tmp_path, NOW)
    tls = ClientTls(tmp_path / "live" / "agent-client", interval=0)
    monkeypatch.setattr(RotatingTransport, "_make", staticmethod(Fake))
    t = RotatingTransport(tls, grace=0.05)
    first = t._inner
    assert t._current() is first and len(made) == 1
    write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
    assert t._current() is not first and len(made) == 2
    assert closed == []
    wait_for(lambda: closed == [first], timeout=2)  # the old one is closed after the grace


def test_rotating_transports_make_real_calls(srv):
    tls = ClientTls(srv.live / "agent-client", interval=0)
    with httpx.Client(transport=RotatingTransport(tls)) as c:
        r = c.get(f"https://127.0.0.1:{srv.internal}/healthz", extensions={"sni_hostname": "callstate"})
    assert r.status_code == 200 and r.json()["peer"] == "agent"

    async def go():
        async with httpx.AsyncClient(transport=AsyncRotatingTransport(tls)) as ac:
            return await ac.get(f"https://127.0.0.1:{srv.internal}/healthz", extensions={"sni_hostname": "callstate"})

    import asyncio
    assert asyncio.run(go()).json()["peer"] == "agent"


def test_async_rotating_transport_closes_the_old_one_after_the_grace(tmp_path, monkeypatch):
    import asyncio
    closed = []

    class Fake(httpx.AsyncBaseTransport):
        def __init__(self, ctx):
            pass

        async def aclose(self):
            closed.append(self)

    ca = make_pki(tmp_path, NOW)
    tls = ClientTls(tmp_path / "live" / "agent-client", interval=0)
    monkeypatch.setattr(AsyncRotatingTransport, "_make", staticmethod(Fake))

    async def go():
        t = AsyncRotatingTransport(tls, grace=0.05)
        first = t._inner
        write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
        assert t._current() is not first
        await asyncio.sleep(0.3)
        return closed == [first]

    assert asyncio.run(go())


@pytest.mark.parametrize("cls", [RotatingTransport, AsyncRotatingTransport])
def test_rotating_transport_never_pins_a_context_read_before_a_reload(tmp_path, monkeypatch, cls):
    import asyncio
    made = []
    ca = make_pki(tmp_path, NOW)
    tls = ClientTls(tmp_path / "live" / "agent-client", interval=0)
    monkeypatch.setattr(cls, "_make", staticmethod(lambda ctx: made.append(ctx) or SimpleNamespace(close=lambda: None)))
    t = cls(tls, grace=60)
    write_identity(tmp_path / "live", "agent-client", ca.issue(IDENTITIES["agent"], "client", NOW))
    real = tls.context

    def stale():  # the reload lands after the context is read and before the version is
        old = tls._context
        real()
        return old
    monkeypatch.setattr(tls, "context", stale)

    async def go():
        t._current()
    asyncio.run(go())
    assert tls.version == 1 and made[-1] is tls._context


def test_rotating_transport_swaps_once_when_two_threads_see_a_reload(monkeypatch):
    made, entered, arrived = [], threading.Event(), threading.Event()

    def make(ctx):
        made.append(ctx)
        if len(made) == 2:  # the first swap: hold it until the second thread is at the swap too
            entered.set()
            assert arrived.wait(5)
        elif len(made) == 3:  # a second swap: the race this test exists for
            arrived.set()
        return SimpleNamespace(close=lambda: None)

    tls = SimpleNamespace(version=0, context=lambda: "ctx", current=lambda: ("ctx", tls.version))
    monkeypatch.setattr(RotatingTransport, "_make", staticmethod(make))
    t = RotatingTransport(tls, grace=60)
    tls.version = 1
    second = threading.Thread(target=t._current)

    class Watched:  # marks the second thread's arrival at the lock, then waits on it
        def __init__(self, lock):
            self.lock = lock

        def __enter__(self):
            if threading.current_thread() is second:
                arrived.set()
            return self.lock.__enter__()

        def __exit__(self, *a):
            return self.lock.__exit__(*a)
    t._swap = Watched(getattr(t, "_swap", threading.Lock()))
    first = threading.Thread(target=t._current)
    first.start()
    assert entered.wait(5)
    second.start()
    first.join(5), second.join(5)
    assert len(made) == 2


# probe

def test_probe_exit_codes(srv, capsys):
    base = ["--server-name", "callstate", "--ca", str(srv.live / "agent-client" / "ca.crt")]
    url = f"https://127.0.0.1:{srv.internal}/healthz"
    assert tls_probe.probe(url, server_name="callstate", client_dir=srv.live / "ops-client", ca=srv.live / "ops-client" / "ca.crt") == 200
    assert tls_probe.main([url, *base, "--client-dir", str(srv.live / "agent-client")]) == 0
    assert capsys.readouterr().out.strip() == "200"
    assert tls_probe.main([url, *base, "--no-client-cert"]) == 1
    assert capsys.readouterr().out.strip() in {"SSLError", "ConnectionResetError", "BrokenPipeError", "ValueError"}
    missing = f"https://127.0.0.1:{srv.public}/calls/c1/state"
    assert tls_probe.main([missing, *base, "--no-client-cert"]) == 1  # 403 is not healthy
    assert capsys.readouterr().out.strip() == "403"


def test_probe_reads_defaults_from_tls_client_dir(srv, monkeypatch, capsys):
    monkeypatch.setenv("TLS_CLIENT_DIR", str(srv.live / "agent-client"))
    assert tls_probe.main([f"https://127.0.0.1:{srv.internal}/healthz", "--server-name", "callstate"]) == 0


# process level

def test_stdlib_modules_import_without_site_packages():
    for m in ("files", "identity", "policies", "probe"):
        r = subprocess.run([sys.executable, "-S", "-c", f"import synapse.tls.{m}"], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, (m, r.stderr)


SERVE_SCRIPT = """
import sys
from pathlib import Path
from fastapi import FastAPI
from synapse.tls.asgi import Listener, serve
app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
@app.get("/healthz")
def healthz(): return {}
folder = Path(sys.argv[1])
serve(app, [Listener("a", "127.0.0.1", int(sys.argv[2]), folder, True), Listener("b", "127.0.0.1", int(sys.argv[3]), folder, False, anonymous="browser")],
      {"GET /healthz": frozenset({"*"})})
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGINT"])
def test_signal_stops_both_listeners(tmp_path, sig):
    import signal
    make_pki(tmp_path, NOW)
    a, b = free_port(), free_port()
    p = subprocess.Popen([sys.executable, "-c", SERVE_SCRIPT, str(tmp_path / "live" / "callstate-server"), str(a), str(b)], cwd=ROOT,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for(lambda: listening(a) and listening(b), timeout=10)
        p.send_signal(getattr(signal, sig))
        assert p.wait(timeout=5) == 0
        assert not listening(a) and not listening(b)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


# the Whisper launcher

def stub_mlx_app() -> FastAPI:
    """The routes of mlx_audio.server that matter here, each answering 200 if it is ever reached."""
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    app.get("/")(lambda: {})
    app.get("/v1/models")(lambda: {"data": []})
    app.post("/v1/models")(lambda: {})
    app.delete("/v1/models")(lambda: {})
    app.post("/v1/audio/speech")(lambda: {})
    app.post("/v1/audio/transcriptions")(lambda: {"text": "hi"})
    return app


def test_stt_wrapper_denies_unlisted_mlx_routes(tmp_path):
    from synapse.tls.serve_stt import build_app
    make_pki(tmp_path, NOW)
    live = tmp_path / "live"
    app = build_app(stub_mlx_app())
    listener = Listener("stt", "127.0.0.1", 0, live / "stt-server", True)
    routes = [("GET", "/"), ("GET", "/v1/models"), ("POST", "/v1/models"), ("DELETE", "/v1/models"),
              ("POST", "/v1/audio/speech"), ("POST", "/v1/audio/transcriptions")]
    expected = {
        "agent-client": {("GET", "/v1/models"), ("POST", "/v1/audio/transcriptions")},
        "ops-client": {("GET", "/v1/models")},
    }
    with LiveServer(app, [listener], STT, complete=False) as server:
        for client, ok in expected.items():
            with httpx.Client(verify=raw_ctx(live, client), timeout=10) as c:
                for method, path in routes:
                    r = c.request(method, f"https://127.0.0.1:{server.ports['stt']}{path}", extensions={"sni_hostname": "host.containers.internal"})
                    assert r.status_code == (200 if (method, path) in ok else 403), (client, method, path, r.status_code)
        with pytest.raises(httpx.TransportError):  # no certificate, no handshake
            with httpx.Client(verify=raw_ctx(live, None), timeout=10) as c:
                c.get(f"https://127.0.0.1:{server.ports['stt']}/v1/models", extensions={"sni_hostname": "host.containers.internal"})


@pytest.mark.parametrize("uris", [[], ["spiffe://synapse.internal/agent", "spiffe://synapse.internal/memory"]],
                         ids=["no-uri", "two-uris"])
def test_ca_leaf_without_exactly_one_spiffe_uri_is_refused_on_the_internal_listener(srv, uris):
    write_identity(srv.live, "odd-client", issue_client_with_uris(srv.ca, uris))
    try:
        r = srv.request(srv.internal, "POST", "/echo", "odd-client", body=b"hello")
        assert r.status_code == 403
    except httpx.TransportError:
        pass  # the connection was closed
    assert srv.calls == 0

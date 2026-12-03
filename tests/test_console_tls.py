"""The console behind console-tls: a real uvicorn server, the real synapse.tls.proxy with the console-server leaf, and the compose wiring."""
import json
import socket
import threading
import time
from contextlib import contextmanager

import httpx
import pytest
import uvicorn

from console_fixtures import CALL, PW, FakeCallState
from synapse import serving
from synapse.console.app import create_app, public_hosts
from synapse.console.calls_api import CallsConfig
from synapse.tls.probe import probe
from synapse.tls.proxy import ProxyListener
from test_mtls_compose import DEMO, DEMO_MTLS, DEPLOY, OVERLAY, check_demo_mtls, compose_args, render, run_stack, services
from test_tls_proxy import ProxyThread
from tests.tlsutil import NOW, make_pki, raw_ctx

CONSOLE_TLS = DEPLOY / "compose.console-tls.yaml"
NAME = "console.localhost"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def behind_proxy(tmp_path):
    """The console on plain loopback, as in the container, and the TLS proxy in front of it."""
    make_pki(tmp_path, NOW)
    port, front, cs = free_port(), free_port(), FakeCallState()
    app = create_app(data_dir=tmp_path / "c", insecure_loopback_cookies=True, port=port, public_origins=f"https://{NAME}:{front}",
                     calls=CallsConfig(client=cs, poll_interval=0.05, ping_interval=0.2, tick=0.05))
    app.state.ctx.users.add_user("sam", PW, "supervisor")
    server = uvicorn.Server(serving.server_config(app, "127.0.0.1", port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    try:
        with ProxyThread([ProxyListener("127.0.0.1", front, tmp_path / "live" / "console-server", False)], port):
            yield app, cs, front, tmp_path / "live"
    finally:
        server.should_exit = True
        t.join(10)
        assert not t.is_alive()


def wait(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while not cond():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def test_sse_stays_open_flushes_each_event_and_closes_through_the_proxy(tmp_path):
    with behind_proxy(tmp_path) as (app, cs, front, live):
        origin = f"https://{NAME}:{front}"
        sni = {"sni_hostname": NAME}  # connect to 127.0.0.1, check the certificate for the console's name
        frames, pings, stop = [], [], threading.Event()
        with httpx.Client(base_url=f"https://127.0.0.1:{front}", verify=raw_ctx(live, None), timeout=10,
                          headers={"Host": f"{NAME}:{front}", "Origin": origin}) as c:
            assert c.post("/api/login", json={"username": "sam", "password": PW}, extensions=sni).status_code == 204
            # the client keys its cookie jar on the Host header, so /api/me proves the session travels
            assert c.get("/api/me", extensions=sni).status_code == 200

            def read():
                with c.stream("GET", "/api/events", extensions=sni) as r:
                    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
                    for line in r.iter_lines():
                        if line.startswith("data: "):
                            frames.append(json.loads(line[6:]))
                        elif line == ": ping":
                            pings.append(time.monotonic())
                        if stop.is_set():
                            return  # the client closes mid-stream

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            wait(lambda: pings)  # connected and the first small write arrived on its own
            hub = app.state.hub
            cs.start(CALL)
            wait(lambda: frames, 2.0)  # delivered while the stream is open, not held back until it ends
            idle_from = len(pings)
            wait(lambda: len(pings) >= idle_from + 5)  # an idle second: only pings, and the stream stays up
            before = len(frames)
            for i in range(3):  # each one arrives before the next is sent
                cs.say(CALL, "caller", f"line {i}")
                wait(lambda: len(frames) > before + i, 2.0)
            assert hub.subs
            stop.set()
            reader.join(5)
            assert not reader.is_alive()
        wait(lambda: not hub.subs)  # the proxy passed the disconnect on: no stream is left held


def test_probe_needs_the_host_override_to_pass_the_host_check(tmp_path):
    with behind_proxy(tmp_path) as (_, _, front, live):
        url, ca = f"https://127.0.0.1:{front}/api/health", live / "console-server" / "ca.crt"
        assert probe(url, server_name=NAME, client_dir=None, ca=ca) == 403
        assert probe(url, server_name=NAME, client_dir=None, ca=ca, host=f"{NAME}:{front}") == 200


# compose and stack.sh

def test_overlay_adds_one_loopback_port_one_origin_and_one_sidecar():
    over, merged = services(CONSOLE_TLS), render(DEPLOY / "compose.yaml", OVERLAY, CONSOLE_TLS, DEMO, DEMO_MTLS)
    assert set(over) == {"console", "console-tls"} and set(over["console"]) == {"environment", "ports"}
    assert merged["console"]["ports"] == ["127.0.0.1:8900:8900/tcp", "127.0.0.1:8943:8943/tcp"]
    env = merged["console"]["environment"]
    assert public_hosts(env["CONSOLE_PUBLIC_ORIGINS"]) == ("console.localhost:8943",)
    assert env["CONSOLE_INSECURE_LOOPBACK_COOKIES"] == "1"  # posture unchanged
    assert not [v for v in merged["console"]["volumes"] if "console-server" in v]  # the server key stays out of the console
    check_demo_mtls(render(DEPLOY / "compose.yaml", OVERLAY, CONSOLE_TLS, DEMO, DEMO_MTLS))
    side = merged["console-tls"]
    assert side["network_mode"] == "service:console" and "ports" not in side and "networks" not in side
    assert side["volumes"] == ["${SYNAPSE_PKI_DIR:-../.pki}/live/console-server:/run/synapse/tls/server:ro"]
    live = services(OVERLAY)["livekit-tls"]
    for key in ("read_only", "cap_drop", "security_opt", "pull_policy", "image", "restart", "tmpfs"):
        assert side[key] == live[key], key
    cmd = side["command"]
    assert cmd[cmd.index("--upstream") + 1] == "127.0.0.1:8900" and cmd[cmd.index("--listen") + 1] == "0.0.0.0:8943:/run/synapse/tls/server"
    check = side["healthcheck"]["test"]
    assert "synapse.tls.probe" in check and check[check.index("--host") + 1] == "console.localhost:8943"


@pytest.mark.parametrize("mtls,flag,layered", [("1", "1", True), ("1", None, False), ("1", "0", False), (None, "1", False)])
def test_overlay_is_layered_only_under_both_flags(mtls, flag, layered, tmp_path, monkeypatch):
    monkeypatch.delenv("STACK_CONSOLE_TLS", raising=False)
    if flag is not None:
        monkeypatch.setenv("STACK_CONSOLE_TLS", flag)
    args = compose_args(mtls, tmp_path)
    assert ("/r/deploy/compose.console-tls.yaml" in args) is layered
    if layered:
        assert args.index("/r/deploy/compose.mtls.yaml") < args.index("/r/deploy/compose.console-tls.yaml")


@pytest.mark.parametrize("mtls,flag,message", [("1", "yes", "STACK_CONSOLE_TLS must be unset, 0 or 1"),
                                               (None, "1", "STACK_CONSOLE_TLS=1 needs STACK_MTLS=1")])
def test_a_bad_flag_stops_before_any_container_starts(mtls, flag, message, tmp_path, monkeypatch):
    monkeypatch.setenv("STACK_CONSOLE_TLS", flag)
    r = run_stack(mtls, tmp_path, "up")
    assert r.returncode == 1 and message in r.stderr
    assert not (tmp_path / "podman.calls").exists()

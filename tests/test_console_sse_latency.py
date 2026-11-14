"""The stream is not buffered: over a REAL uvicorn socket each event reaches the client within a poll tick, spread over time."""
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
from synapse.console.app import create_app
from synapse.console.calls_api import CallsConfig

POLL = 0.1


@contextmanager
def live_server(tmp_path, cs):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    app = create_app(data_dir=tmp_path / "c", insecure_loopback_cookies=True, port=port,
                     calls=CallsConfig(client=cs, poll_interval=POLL, ping_interval=15.0, tick=0.5))
    app.state.ctx.users.add_user("sam", PW, "supervisor")
    server = uvicorn.Server(serving.server_config(app, "127.0.0.1", port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    base = f"http://127.0.0.1:{port}"
    try:
        yield app, base
    finally:
        server.should_exit = True
        t.join(10)
        assert not t.is_alive()


def read_frames(base, n, got, deadline=12.0):
    """Log in over real HTTP, open the stream with no client buffering, record (monotonic time, event) per frame."""
    with httpx.Client(base_url=base, headers={"Origin": base}, timeout=None) as c:
        assert c.post("/api/login", json={"username": "sam", "password": PW}).status_code == 204
        end = time.monotonic() + deadline
        with c.stream("GET", "/api/events") as r:
            assert r.status_code == 200
            ev = None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    ev = line[7:]
                elif line.startswith("data: ") and ev:
                    got.append((time.monotonic(), ev, json.loads(line[6:])))
                    ev = None
                if len(got) >= n or time.monotonic() > end:
                    return


def test_call_events_arrive_one_by_one_within_a_poll_tick(tmp_path):
    cs = FakeCallState()
    with live_server(tmp_path, cs) as (app, base):
        got, sent = [], []
        reader = threading.Thread(target=read_frames, args=(base, 7, got), daemon=True)
        reader.start()
        time.sleep(1.0)  # connected, first poll done
        cs.start(CALL)
        sent.append(time.monotonic())
        time.sleep(0.3)
        cs.step(CALL, "verify", "caller_ready")
        sent.append(time.monotonic())
        for i in range(5):
            time.sleep(0.3)
            cs.say(CALL, "caller", f"line {i}")
            sent.append(time.monotonic())
        reader.join(12)
        assert [g[1] for g in got] == ["call.started", "call.step"] + ["call.transcript"] * 5
        lag = [g[0] - s for g, s in zip(got, sent)]
        assert all(0 <= x < 0.5 for x in lag), lag  # under a poll tick plus the fetch, never the 15 s ping
        gaps = [b[0] - a[0] for a, b in zip(got, got[1:])]
        assert all(x > 0.15 for x in gaps), gaps  # spread over time, not delivered as one burst


def test_hub_published_events_arrive_at_once(tmp_path):
    cs = FakeCallState()
    with live_server(tmp_path, cs) as (app, base):
        got = []
        reader = threading.Thread(target=read_frames, args=(base, 3, got), daemon=True)
        reader.start()
        time.sleep(1.0)
        sent = []
        for i in range(3):
            sent.append(time.monotonic())
            app.state.hub.publish("line.bound", {"line": "main", "flow": "f", "version": f"v00{i}"})
            time.sleep(0.4)
        reader.join(8)
        lag = [g[0] - s for g, s in zip(got, sent)]
        assert len(got) == 3 and all(0 <= x < 0.3 for x in lag), lag

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent))
from peer import Peer  # noqa: E402

from synapse.relay.app import KeyFile, create_app  # noqa: E402
from synapse.tls.asgi import PolicyMiddleware, check_policy  # noqa: E402
from synapse.tls.policies import RELAY  # noqa: E402

TARGET = "http://lf.test/api/public/otel/v1/traces"
PUB, SEC = "pk-lf-fake-public", "sk-lf-fake-secret"


def key_file(tmp_path, text=f"{PUB}\n{SEC}\n", mode=0o600):
    p = tmp_path / "key"
    p.write_text(text)
    p.chmod(mode)
    return p


class Upstream:
    def __init__(self, status=200, hold=None, exc=None, headers=None):
        self.requests, self.status, self.hold, self.exc, self.headers = [], status, hold, exc, headers or {}

    async def __call__(self, request):
        self.requests.append(request)
        if self.hold is not None:
            await self.hold.wait()
        if self.exc:
            raise self.exc
        return httpx.Response(self.status, headers=self.headers, content=b"UPSTREAM-SECRET-BODY")


def build(tmp_path, upstream=None, peer="agent", **kw):
    upstream = upstream or Upstream()
    keys = KeyFile(key_file(tmp_path))
    app = create_app("http://lf.test", keys, transport=httpx.MockTransport(upstream), **kw)
    return app, upstream, Peer(PolicyMiddleware(app, RELAY), peer)


def call(asgi, method="POST", path="/v1/traces", body=b"\x0a\x00", headers=None, **kw):
    h = {"content-type": "application/x-protobuf", **(headers or {})}

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi), base_url="http://relay") as c:
            return await c.request(method, path, content=body, headers=h, **kw)
    return asyncio.run(go())


def test_relay_forwards_only_ingest(tmp_path):
    app, up, asgi = build(tmp_path)
    for method, path in [("GET", "/api/public/traces"), ("POST", "/api/public/traces"), ("GET", "/v1/traces"),
                         ("DELETE", "/v1/traces"), ("POST", "/v1/traces/../../api/public/traces"), ("POST", "//v1/traces/x"),
                         ("GET", "/api/public/sessions"), ("POST", "/api/public/ingestion"), ("GET", "/"),
                         ("POST", "/v1/traces/%2e%2e/%2e%2e/api/public/traces"), ("POST", "/v1%2Ftraces/..%2Fapi"),
                         ("POST", "/v1/traces/%2F..%2Fapi"), ("GET", "/docs"), ("GET", "/openapi.json")]:
        assert call(asgi, method, path).status_code in (404, 405), (method, path)
    assert up.requests == []


def test_the_upstream_target_is_a_constant_and_drops_the_query(tmp_path):
    _, up, asgi = build(tmp_path)
    assert call(asgi, path="/v1/traces?x=../..&y=/api/public/traces").status_code == 200
    assert [str(r.url) for r in up.requests] == [TARGET]


def test_inbound_authorization_is_replaced_by_the_relays_own(tmp_path):
    _, up, asgi = build(tmp_path)
    call(asgi, headers={"Authorization": "Bearer caller-token"})
    auth = up.requests[0].headers["authorization"]
    assert auth == "Basic " + __import__("base64").b64encode(f"{PUB}:{SEC}".encode()).decode()
    assert "caller-token" not in auth


def test_no_inbound_header_is_forwarded_except_the_two_named(tmp_path):
    _, up, asgi = build(tmp_path)
    call(asgi, headers={"X-Evil": "1", "Cookie": "a=b", "Host": "evil.test", "X-Langfuse-Ingestion-Version": "9",
                        "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"})
    h = up.requests[0].headers
    assert h["content-type"] == "application/x-protobuf" and h["x-langfuse-ingestion-version"] == "4"
    extra = set(h.keys()) - {"content-type", "x-langfuse-ingestion-version", "authorization", "host", "content-length", "accept",
                             "accept-encoding", "connection", "user-agent"}
    assert extra == set() and h["host"] == "lf.test"


@pytest.mark.parametrize("headers", [{"content-type": "application/json"}, {"content-type": "application/x-protobuf; charset=x"},
                                     {"content-encoding": "gzip"}, {"content-encoding": "identity"}])
def test_wrong_content_type_and_any_content_encoding_are_415(tmp_path, headers):
    _, up, asgi = build(tmp_path)
    assert call(asgi, headers=headers).status_code == 415 and up.requests == []


def test_oversize_body_is_413_and_never_reaches_upstream(tmp_path):
    _, up, asgi = build(tmp_path, max_body=100)
    assert call(asgi, body=b"x" * 101).status_code == 413
    assert up.requests == []
    assert call(asgi, body=b"x" * 100).status_code == 200


def test_inflight_cap_answers_503(tmp_path):
    async def go():
        hold = asyncio.Event()
        _, up, asgi = build(tmp_path, upstream=Upstream(hold=hold), max_inflight=32, rate=10_000, burst=10_000)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=asgi), base_url="http://relay") as c:
            hdr = {"content-type": "application/x-protobuf"}
            tasks = [asyncio.create_task(c.post("/v1/traces", content=b"x", headers=hdr)) for _ in range(32)]
            while len(up.requests) < 32:
                await asyncio.sleep(0.01)
            over = await c.post("/v1/traces", content=b"x", headers=hdr)
            hold.set()
            done = await asyncio.gather(*tasks)
            after = await c.post("/v1/traces", content=b"x", headers=hdr)
        return over, done, after, len(up.requests)
    over, done, after, n = asyncio.run(go())
    assert over.status_code == 503 and over.headers["retry-after"] == "1"
    assert all(r.status_code == 200 for r in done) and after.status_code == 200 and n == 33


@pytest.mark.parametrize("up", [Upstream(status=500), Upstream(status=401), Upstream(exc=httpx.ConnectError("down")),
                                Upstream(exc=httpx.ReadTimeout("slow")), Upstream(status=302, headers={"location": "http://evil.test/"})])
def test_upstream_down_slow_or_error_answers_502_with_a_fixed_text_and_no_upstream_body(tmp_path, up):
    _, up, asgi = build(tmp_path, upstream=up)
    r = call(asgi)
    assert r.status_code == 502 and r.json() == {"detail": "upstream unavailable"} and b"UPSTREAM" not in r.content
    assert len(up.requests) == 1  # a redirect is not followed


def test_upstream_success_answers_200_empty_without_the_upstream_body(tmp_path):
    _, _, asgi = build(tmp_path)
    r = call(asgi)
    assert r.status_code == 200 and r.json() == {}


def test_unlisted_identity_is_refused(tmp_path):
    for who in ("tts", "ops", None):
        _, up, asgi = build(tmp_path, peer=who)
        assert call(asgi).status_code == 403 and up.requests == []
    for who in ("agent", "callstate", "memory", "knowledge", "control"):
        _, up, asgi = build(tmp_path, peer=who)
        assert call(asgi).status_code == 200


def test_every_relay_route_has_a_policy_entry(tmp_path):
    app, _, _ = build(tmp_path)
    check_policy(app, RELAY)
    assert (app.docs_url, app.redoc_url, app.openapi_url) == (None, None, None)


def test_rate_limit_per_identity_before_the_body_is_read(tmp_path):
    t = [0.0]
    app, up, _ = build(tmp_path, rate=2, burst=3, clock=lambda: t[0])
    agent, memory = Peer(PolicyMiddleware(app, RELAY), "agent"), Peer(PolicyMiddleware(app, RELAY), "memory")
    assert [call(agent).status_code for _ in range(4)] == [200, 200, 200, 429]
    r = call(agent)
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
    assert call(memory).status_code == 200  # another identity has its own bucket
    t[0] = 1.0  # two tokens refill
    assert [call(agent).status_code for _ in range(3)] == [200, 200, 429]


def test_byte_budget_per_identity_per_minute(tmp_path):
    t = [0.0]
    app, up, _ = build(tmp_path, bytes_per_minute=1000, clock=lambda: t[0])
    asgi = Peer(PolicyMiddleware(app, RELAY), "agent")
    assert call(asgi, body=b"x" * 600).status_code == 200
    r = call(asgi, body=b"x" * 600)
    assert r.status_code == 429 and r.headers["retry-after"] == "1" and len(up.requests) == 1
    t[0] = 60.0
    assert call(asgi, body=b"x" * 600).status_code == 200


def test_limits_are_checked_before_the_body_is_read(tmp_path):
    app, up, _ = build(tmp_path, rate=1, burst=1)
    asgi = Peer(PolicyMiddleware(app, RELAY), "agent")
    call(asgi)
    reads = []

    async def go():
        scope = {"type": "http", "method": "POST", "path": "/v1/traces", "raw_path": b"/v1/traces", "query_string": b"", "headers":
                 [(b"content-type", b"application/x-protobuf"), (b"content-length", b"5")], "state": {}, "http_version": "1.1",
                 "scheme": "http", "server": ("h", 1), "client": ("c", 2), "root_path": ""}
        sent = []

        async def receive():
            reads.append(1)
            return {"type": "http.request", "body": b"hello", "more_body": False}

        async def send(m):
            sent.append(m)
        await asgi(scope, receive, send)
        return sent[0]["status"]
    assert asyncio.run(go()) == 429 and reads == []


def test_key_file_missing_empty_loose_or_symlink_stops_startup(tmp_path):
    good = key_file(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(good)
    one_line = key_file(tmp_path, text=SEC + "\n")
    cases = {"missing": tmp_path / "nope", "empty": key_file(tmp_path, text=""), "loose": key_file(tmp_path, mode=0o644),
             "symlink": link, "one line": one_line, "three lines": key_file(tmp_path, text="a\nb\nc\n")}
    for name, path in cases.items():
        with pytest.raises(ValueError) as e:
            KeyFile(path)
        assert str(path) in str(e.value), name
        assert PUB not in str(e.value) and SEC not in str(e.value), name


def test_key_change_is_picked_up_without_a_restart(tmp_path):
    p = key_file(tmp_path)
    keys = KeyFile(p)
    assert keys.current() == (PUB, SEC)
    p.write_text("pk-new\nsk-new-longer\n")
    p.chmod(0o600)
    assert keys.current() == ("pk-new", "sk-new-longer")
    p.write_text("")  # a bad rotation keeps the working key
    assert keys.current() == ("pk-new", "sk-new-longer")


def test_key_never_appears_in_a_response_log_or_exception(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    for up in (Upstream(), Upstream(status=500), Upstream(exc=httpx.ConnectError("down"))):
        _, _, asgi = build(tmp_path, upstream=up)
        r = call(asgi, headers={"Authorization": "Bearer caller-token"})
        assert SEC not in r.text and PUB not in r.text
    call(build(tmp_path)[2], headers={"content-encoding": "gzip", "Authorization": "Bearer caller-token"})
    text = caplog.text
    assert SEC not in text and PUB not in text and "caller-token" not in text and "UPSTREAM-SECRET" not in text
    with pytest.raises(ValueError) as e:
        KeyFile(key_file(tmp_path, mode=0o644))
    assert SEC not in str(e.value) and repr(KeyFile(key_file(tmp_path))).count(SEC) == 0


def test_refusals_are_logged_as_structured_lines_with_reason_and_identity(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="synapse.relay")
    _, _, asgi = build(tmp_path)
    call(asgi, headers={"content-encoding": "gzip"})
    rows = [json.loads(r.message) for r in caplog.records if r.name == "synapse.relay"]
    assert rows == [{"event": "relay", "decision": "refused", "reason": "content_encoding", "identity": "agent"}]


def test_healthz_says_ok_and_touches_no_upstream(tmp_path):
    _, up, asgi = build(tmp_path)
    r = call(asgi, "GET", "/healthz", body=b"")
    assert r.status_code == 200 and r.json() == {"status": "ok"} and up.requests == []


def test_main_requires_tls_and_builds_the_key_first(tmp_path, monkeypatch):
    from synapse.relay import __main__ as m
    monkeypatch.setenv("LANGFUSE_KEY_FILE", str(tmp_path / "nope"))
    with pytest.raises(ValueError, match="nope"):
        m.main()

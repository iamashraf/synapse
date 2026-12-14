"""The customer gateway: allow-list, session, CSRF, headers, no secrets in logs, keypad token never to the browser.
Each test names the mutant it kills (M#) in its docstring."""
import json
import logging
import os
import subprocess
import sys

import httpx
import pytest
from fastapi.testclient import TestClient

from synapse.console.routes_table import ROUTES as CONSOLE_ROUTES  # the TEST may import the console; the app never does
from synapse.customer.app import COOKIE, CSP, create_app, csp_for
from synapse.customer.routes_table import LINES, OWN, PROXIED, ROUTES
from synapse.customer.session import IDLE
from scan_roots import CUSTOMER, package_files

ORIGIN = "https://help.localhost:8901"
H = {"Origin": ORIGIN, "X-Synapse-Customer": "1", "Content-Type": "application/json"}
KEYPAD, CALL = "KPT-" + "k" * 40, "c" * 32
SECRET_WORDS = ("19700101", "7391", "123456", "hello-secret-message")


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


class Env:
    def __init__(self, tmp_path, web=None, **kw):
        self.seen, self.status, self.clock, self.detail, self.minted, self.reads = [], {}, Clock(), {}, 0, {}

        def handler(req: httpx.Request):
            self.seen.append((req.method, req.url.path, dict(req.headers), req.content))
            self.reads[req.url.path] = req.extensions["timeout"]["read"]
            if (st := self.status.get(req.url.path)) and req.url.path in self.detail:
                return httpx.Response(st, json={"detail": self.detail[req.url.path], "keypad_token": KEYPAD})
            if (st := self.status.get(req.url.path)):
                return httpx.Response(st, headers={"Retry-After": "7"} if st == 429 else {}, text="UPSTREAM-TEXT-" + KEYPAD)
            if req.url.path == "/calls":
                d = {"call_id": CALL, "room": "r", "keypad_token": KEYPAD}
                if json.loads(req.content)["channel"] == "voice":
                    d |= {"token": "ROOM-JWT", "livekit": {"ws_url": "ws://call.localhost:9980"}}
                return httpx.Response(200, json=d)
            if req.url.path.endswith("/token"):
                self.minted += 1
                return httpx.Response(200, json={"token": f"FRESH-JWT-{self.minted}", "livekit": {"ws_url": "ws://call.localhost:9980"}})
            if req.url.path.endswith("/voice-leg"):
                return httpx.Response(200, json={"call_id": CALL, "token": "LEG-JWT", "livekit": {"ws_url": "ws://x"}})
            if req.url.path.endswith("/chat/stream"):
                async def frames():  # a generator: MockTransport reads a bytes body before the caller can stream it
                    yield b"id: 1\nevent: state\ndata: {}\n\n"
                return httpx.Response(200, content=frames(), headers={"content-type": "text/event-stream"})
            if req.url.path.endswith("/transcript/export"):
                return httpx.Response(200, text="Customer: [date of birth withheld]\n")
            if req.url.path.endswith("/verify"):
                return httpx.Response(200, json={"verified": True, "keypad_token": KEYPAD})
            return httpx.Response(200, json={"state": "sent"})

        self.http = httpx.AsyncClient(base_url="http://callstate:8800", transport=httpx.MockTransport(handler),
                                      timeout=httpx.Timeout(10.0, connect=2.0, read=None))  # as __main__: no read limit, for the stream
        self.fb = tmp_path / "fb.jsonl"
        self.app = create_app(upstream=self.http, origin=ORIGIN, clock=self.clock, web_dir=web, feedback_file=self.fb, **kw)
        self.c = TestClient(self.app, base_url=ORIGIN, raise_server_exceptions=False)

    def start(self, channel="chat", line="lost_card", client=None):
        return (client or self.c).post("/customer/session", json={"line": line, "channel": channel}, headers=H)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def test_plain_requests_have_a_read_timeout_and_only_the_stream_has_none(env):
    """A stuck call-state handler must end in 503, not hold the page and a server task forever."""
    assert env.start().status_code == 200
    env.c.post("/customer/chat/messages", json={"text": "hi"}, headers=H)
    assert env.reads["/calls"] == 10.0
    assert all(v == 10.0 for k, v in env.reads.items() if not k.endswith("/chat/stream")) and len(env.reads) >= 2


def test_route_table_equals_registered_routes(env):
    """M1: a route registered but not in the table (or the reverse)."""
    reg = {(m, r.path) for r in env.app.routes for m in getattr(r, "methods", ()) or () if r.path.startswith("/customer/") and m not in ("HEAD",)}
    assert reg == set(ROUTES) and len(ROUTES) == len(PROXIED) + len(OWN)
    assert not any("/api/" in p or "/staff" in p for _, p in ROUTES)
    assert not ({p for _, p in ROUTES} & {p for _, p, _ in CONSOLE_ROUTES})


def test_session_sets_a_host_prefixed_httponly_cookie_and_returns_no_token_or_call_id(env):
    """M2: cookie flags / name; M3: keypad token or call id in the body."""
    r = env.start("call")
    assert r.status_code == 200 and set(r.json()) == {"ref", "channel", "line"}
    sc = r.headers["set-cookie"]
    assert sc.startswith(COOKIE + "=") and all(f in sc for f in ("HttpOnly", "Secure", "SameSite=strict", "Path=/")) and "Domain" not in sc
    assert KEYPAD not in r.text and CALL not in r.text and "ROOM-JWT" not in r.text
    assert env.seen[0][2]["origin"] == ORIGIN  # call-state's origin check sees the gateway's origin


@pytest.mark.parametrize("hdrs", [{}, {"Origin": "https://evil.example"}, {"X-Synapse-Customer": "0"}, {"Content-Type": "text/plain"}])
def test_post_needs_origin_header_and_json(env, hdrs):
    """M4: CSRF check dropped for any one of origin, header, content type."""
    base = dict(H)
    for k in ("Origin", "X-Synapse-Customer", "Content-Type"):
        if k in hdrs or hdrs == {}:
            base.pop(k, None)
    base.update(hdrs)
    r = env.c.post("/customer/session", content='{"line":"main","channel":"chat"}', headers=base)
    assert r.status_code == 403 and r.json() == {"error": "forbidden"} and not env.seen


@pytest.mark.parametrize("channel,upstream", [("call", "voice"), ("chat", "chat")])
def test_a_dialed_number_is_forwarded_as_to_number_and_never_echoed(env, channel, upstream):
    r = env.c.post("/customer/session", json={"to_number": "+15550100002", "channel": channel}, headers=H)
    assert r.status_code == 200 and "5550100002" not in r.text and r.json()["line"] == "dialed"
    assert json.loads(env.seen[0][3]) == {"to_number": "+15550100002", "channel": upstream}


def test_bad_dialed_numbers_and_a_line_with_a_number_never_reach_upstream(env):
    for b in ({"to_number": "5550100002"}, {"to_number": "+1 555"}, {"to_number": 5}, {"to_number": None},
              {"to_number": "+15550100002", "line": "main"}):
        assert env.c.post("/customer/session", json={**b, "channel": "call"}, headers=H).status_code == 400
    assert not env.seen


def test_bad_session_bodies(env):
    """M5: any line or channel reaches upstream."""
    for b in ({"line": "x" * 3, "channel": "chat"}, {"line": "main", "channel": "voice"}, {"line": "main", "channel": "chat", "flow": "f"}, []):
        assert env.c.post("/customer/session", json=b, headers=H).status_code == 400
    assert not env.seen


def test_staff_credentials_are_ignored_on_every_route(env):
    """M6: a staff cookie, Bearer token or console session id grants anything."""
    env.c.cookies.set("session", "x"); env.c.cookies.set("__Host-syn_session", "x")
    for m, p in sorted(ROUTES):
        if p in ("/customer/session", "/customer/lines"):
            continue
        r = env.c.request(m, p, headers={**H, "Authorization": "Bearer stafftoken", "X-Staff-Token": "s" * 40}, json={} if m == "POST" else None)
        assert r.status_code in (404, 410) and set(r.json()) == {"error"}, (m, p, r.status_code)
    assert not env.seen


def test_unknown_paths_and_wrong_methods_are_a_bare_404(env):
    """M7: framework detail leaks."""
    for m, p in (("GET", "/customer/nothing"), ("GET", "/api/users"), ("GET", "/customer/session"), ("PUT", "/customer/end")):
        r = env.c.request(m, p, headers=H)
        assert r.status_code == 404 and r.json() == {"error": "not_found"}


def test_invalid_input_is_not_echoed(env):
    """M8: pydantic/Starlette detail echoes the secret."""
    env.start()
    r = env.c.post("/customer/keypad", content='{"pin": ' + "9" * 3 + ", bad", headers=H)
    assert r.status_code == 400 and r.json() == {"error": "bad_request"}


def test_chat_message_proxied_with_the_keypad_token_server_side(env):
    """M9: the keypad token not attached; M10: the browser's cookie value forwarded upstream."""
    env.start()
    r = env.c.post("/customer/chat/messages", json={"text": "hello"}, headers=H)
    assert r.status_code == 200
    m, path, h, body = env.seen[-1]
    assert path == f"/calls/{CALL}/messages" and h["x-keypad-token"] == KEYPAD and "cookie" not in h and json.loads(body) == {"text": "hello"}
    assert KEYPAD not in r.text and not [k for k in r.headers if "token" in k.lower()]


@pytest.mark.parametrize("status,code", [(409, "conflict"), (413, "too_long"), (422, "refused"), (429, "rate"), (404, "unavailable"), (500, "unavailable"), (401, "expired")])
def test_upstream_refusals_become_fixed_codes(env, status, code):
    """M11: upstream text or token travels on; M12: Retry-After lost."""
    env.start()
    env.status[f"/calls/{CALL}/messages"] = status
    r = env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H)
    assert r.json() == {"error": code} and "UPSTREAM" not in r.text and KEYPAD not in r.text
    if status == 429:
        assert r.headers["retry-after"] == "7"


def test_upstream_down_is_unavailable(env):
    """M13: a transport error becomes a 500."""
    env.start()
    env.http._transport = httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H).json() == {"error": "unavailable"}


def test_keypad_route_scrubs_tokens_from_the_answer(env):
    """M14: an upstream body's token reaches the browser."""
    env.start()
    r = env.c.post("/customer/keypad", json={"customer_id": "C1001", "pin": "7391", "card_last4": "4242"}, headers=H)
    assert r.json() == {"verified": True}


@pytest.mark.parametrize("status,detail", [(401, "verification failed")])
def test_keypad_wrong_pin_is_422_wrong_pin(env, status, detail):
    """C3: a wrong PIN and a locked account look alike to the caller and keep the session."""
    env.start()
    env.status[f"/calls/{CALL}/verify"], env.detail[f"/calls/{CALL}/verify"] = status, detail
    r = env.c.post("/customer/keypad", json={"customer_id": "C1001", "pin": "7391", "card_last4": "4242"}, headers=H)
    assert r.status_code == 422 and r.json() == {"error": "wrong_pin"} and "locked" not in r.text and KEYPAD not in r.text
    env.status.clear()
    assert env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H).status_code == 200  # still the same session


def test_keypad_bad_token_and_other_bodies_keep_the_old_mapping(env):
    env.start()
    p = f"/calls/{CALL}/verify"
    body = {"customer_id": "C1001", "pin": "7391", "card_last4": "4242"}
    env.status[p], env.detail[p] = 403, "bad token"
    assert env.c.post("/customer/keypad", json=body, headers=H).json() == {"error": "expired"}
    del env.detail[p]  # a body that is not JSON
    assert env.c.post("/customer/keypad", json=body, headers=H).json() == {"error": "expired"}
    env.status[p] = 429
    assert env.c.post("/customer/keypad", json=body, headers=H).status_code == 429


def test_keypad_other_401_and_403_are_expired(env):
    """A 401 for another reason (no peer identity in strict mode) is not a wrong PIN."""
    env.start()
    p = f"/calls/{CALL}/verify"
    body = {"customer_id": "C1001", "pin": "7391", "card_last4": "4242"}
    for st, detail in [(401, "forbidden"), (403, "forbidden"), (403, "account locked")]:
        env.status[p], env.detail[p] = st, detail
        assert env.c.post("/customer/keypad", json=body, headers=H).json() == {"error": "expired"}
    del env.detail[p]
    env.status[p] = 401  # not JSON
    assert env.c.post("/customer/keypad", json=body, headers=H).json() == {"error": "expired"}


def test_keypad_texts_are_the_real_call_state_texts():
    from synapse.callstate.app import HTTP, VERIFY_FAILED
    from synapse.customer.app import KEYPAD
    assert set(KEYPAD) == {(401, VERIFY_FAILED)}
    assert HTTP["account locked"] == (401, VERIFY_FAILED)  # call-state answers a locked id as a wrong PIN, so the gateway has one case


def test_gateway_on_the_real_call_state_locked_looks_like_wrong(tmp_path):
    """3 wrong PINs lock the account: the 4th answer and the right PIN answer exactly like a wrong PIN on an unlocked one."""
    import asyncio
    from synapse.callstate.app import create_app as cs_app
    from tests.test_callstate import FakeDispatcher, worker
    cs = cs_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), dispatch_sleep=lambda s: None)
    cs_origin = "http://127.0.0.1:8800"  # the origin call-state allows (its own page)
    up = httpx.AsyncClient(base_url=cs_origin, transport=httpx.ASGITransport(app=cs), headers={"Origin": cs_origin})
    gw = TestClient(create_app(upstream=up, origin=cs_origin, insecure_loopback_cookies=True), base_url=cs_origin, raise_server_exceptions=False)
    hh = {**H, "Origin": cs_origin}

    r = gw.post("/customer/session", json={"line": "lost_card", "channel": "chat"}, headers=hh)
    assert r.status_code == 200, r.text
    call_id = next(iter(cs.state.calls))
    asyncio.run(up.post(f"/calls/{call_id}/caller_joined", json={"sid": "PA_first"}, headers=worker({"worker_token": cs.state.calls[call_id]["worker_token"]})))

    def attempt(pin, cid="C1001"):
        r = gw.post("/customer/keypad", json={"customer_id": cid, "pin": pin, "card_last4": "1111"}, headers=hh)
        return r.status_code, r.json(), dict(r.headers)

    def same(a, b):
        return a[0] == b[0] and a[1] == b[1] and {k: v for k, v in a[2].items() if k != "content-length"} == {k: v for k, v in b[2].items() if k != "content-length"}
    wrong = attempt("0000", cid="C1002")
    assert wrong[:2] == (422, {"error": "wrong_pin"})
    assert same(attempt("0000", cid="C9999"), wrong)
    for _ in range(3):
        attempt("0000")
    assert same(attempt("0000"), wrong) and same(attempt("4821"), wrong)


def test_session_route_401_stays_410_expired(env):
    env.start()
    env.status[f"/calls/{CALL}/messages"] = 401
    r = env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H)
    assert r.status_code == 410 and r.json() == {"error": "expired"} and "UPSTREAM" not in r.text


def test_call_token_for_a_call_and_a_chat_to_call_switch(env):
    """M15: a chat session never takes a voice token without voice-leg; M16: a second /calls on switch."""
    env.start("call")
    assert env.c.post("/customer/call/token", json={}, headers=H).json() == {"token": "FRESH-JWT-1", "livekit_url": "ws://call.localhost:9980"}
    e2 = Env(env.fb.parent)
    e2.start("chat")
    assert e2.c.post("/customer/call/token", json={}, headers=H).json() == {"token": "LEG-JWT", "livekit_url": "ws://x"}
    assert [p for _, p, _, _ in e2.seen] == ["/calls", f"/calls/{CALL}/voice-leg"]


def test_each_call_token_is_minted_upstream_with_the_keypad_token_and_never_the_create_token(env):
    """A rejoin after the create token's life (600 s) needs a new one: nothing is cached."""
    env.start("call")
    got = [env.c.post("/customer/call/token", json={}, headers=H).json()["token"] for _ in range(2)]
    assert got == ["FRESH-JWT-1", "FRESH-JWT-2"]
    asks = [x for x in env.seen if x[1] == f"/calls/{CALL}/token"]
    assert len(asks) == 2 and all(x[0] == "POST" and x[2]["x-keypad-token"] == KEYPAD for x in asks)


@pytest.mark.parametrize("status, want", [(404, (409, "conflict")), (403, (410, "expired")), (429, (429, "rate"))])
def test_a_refused_call_token_is_a_fixed_code(env, status, want):
    env.start("call")
    env.status[f"/calls/{CALL}/token"] = status
    r = env.c.post("/customer/call/token", json={}, headers=H)
    assert (r.status_code, r.json()) == (want[0], {"error": want[1]}) and "UPSTREAM" not in r.text and KEYPAD not in r.text
    if status == 429:
        assert r.headers["retry-after"] == "7"


def test_a_call_the_agent_ended_takes_its_one_feedback(env):
    """The agent ended the call (closing.py) and deleted the room: the page's rejoin finds no call, and the page's rating then posts."""
    env.start("call")
    env.status[f"/calls/{CALL}/token"] = 404
    assert env.c.post("/customer/call/token", json={}, headers=H).status_code == 409
    assert env.c.post("/customer/feedback", json={"rating": 5}, headers=H).json() == {"state": "thanks"}
    fb = [x for x in env.seen if x[1] == f"/calls/{CALL}/feedback"]
    assert len(fb) == 1 and fb[0][2]["x-keypad-token"] == KEYPAD
    assert env.c.post("/customer/keypad", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"}, headers=H).status_code == 410


def test_events_pass_through_resume_and_stream_cap(env):
    """M17: Last-Event-ID dropped / unvalidated; M18: stream cap."""
    env.start()
    r = env.c.get("/customer/events", headers={"Last-Event-ID": "41"})
    assert r.status_code == 200 and r.text.startswith("id: 1") and r.headers["content-type"].startswith("text/event-stream")
    assert env.seen[-1][2]["last-event-id"] == "41" and env.seen[-1][2]["x-keypad-token"] == KEYPAD
    env.c.get("/customer/events", headers={"Last-Event-ID": "0"})
    assert env.seen[-1][2]["last-event-id"] == "0"  # seq 0 is a real line: resuming after it must say so
    env.c.get("/customer/events", headers={"Last-Event-ID": "4; drop"})
    assert "last-event-id" not in env.seen[-1][2]
    next(iter(env.app.state.sessions.by_id.values())).streams = 2
    assert env.c.get("/customer/events").status_code == 429


def test_a_refused_stream_gives_its_slot_back(env):
    env.start()
    env.status["/calls/" + CALL + "/chat/stream"] = 500
    assert env.c.get("/customer/events").status_code == 503
    assert next(iter(env.app.state.sessions.by_id.values())).streams == 0


def test_idle_expiry_and_absolute_cap(env):
    """M19: idle expiry; M20: absolute cap."""
    env.start()
    env.clock.t += IDLE - 1
    assert env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H).status_code == 200
    env.clock.t += IDLE + 1
    r = env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H)
    assert r.status_code == 410 and r.json() == {"error": "expired"}


def test_end_clears_the_session_and_allows_one_feedback(env):
    """M21: the session survives end; M22: feedback unmasked / unlimited / without a call."""
    assert env.c.post("/customer/feedback", json={"rating": 5}, headers=H).status_code == 410
    env.start()
    assert env.c.post("/customer/feedback", json={"rating": 5}, headers=H).status_code == 400  # not ended yet
    assert env.c.post("/customer/end", json={}, headers=H).json() == {"state": "ended"}
    assert env.seen[-1][1] == f"/calls/{CALL}/end"
    assert env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H).status_code == 410
    for bad in ({"rating": 9}, {"rating": "5"}, {"rating": 5, "comment": "x" * 501}, {"rating": 5, "extra": 1}):
        assert env.c.post("/customer/feedback", json=bad, headers=H).status_code == 400
    assert env.c.post("/customer/feedback", json={"rating": 4, "comment": "pin 7391 card 4111 1111 1111 1111 thanks"}, headers=H).json() == {"state": "thanks"}
    assert env.c.post("/customer/feedback", json={"rating": 4}, headers=H).status_code == 400
    row = json.loads(env.fb.read_text())
    assert row["rating"] == 4 and "7391" not in row["comment"] and "4111" not in row["comment"] and CALL not in env.fb.read_text()


def test_second_session_ends_the_first_call(env):
    """M23: a browser keeps two calls."""
    env.start()
    env.start()
    assert [p for _, p, _, _ in env.seen if p.endswith("/end")] == [f"/calls/{CALL}/end"]


def test_session_creation_is_rate_limited_per_peer(env):
    """M24: no limit."""
    codes = [env.start().status_code for _ in range(7)]
    assert codes[:6] == [200] * 6 and codes[6] == 429
    env.clock.t += 61
    assert env.start().status_code == 200


def test_unbuilt_upstream_routes_are_unavailable_and_demo_phone_is_gated(env, tmp_path):
    """M25: a missing upstream route leaks 404 detail; M26: demo phone on by default."""
    env.start()
    for p in ("/calls/%s/caller/chat/verify/start" % CALL, f"/calls/{CALL}/voice/forget", f"/calls/{CALL}/chat-leg"):
        env.status[p] = 404
    assert env.c.post("/customer/chat/verify/start", json={}, headers=H).json() == {"error": "unavailable"}
    assert env.c.post("/customer/voice/forget", json={}, headers=H).json() == {"error": "unavailable"}
    assert env.c.get("/customer/demo-phone").status_code == 404 and not [s for s in env.seen if s[1].endswith("demo-phone")]
    on = Env(tmp_path, demo_phone=True)
    on.start()
    assert on.c.get("/customer/demo-phone").status_code == 200


def test_transcript_is_a_text_attachment_from_upstream(env):
    """M27: not an attachment."""
    env.start()
    r = env.c.get("/customer/transcript")
    assert r.headers["content-disposition"].startswith("attachment") and r.text == "Customer: [date of birth withheld]\n"


def test_headers_on_pages_and_errors_and_csp_has_no_staff_origin(env, tmp_path):
    """M28: CSP/Permissions-Policy missing on an error or a page; M29: a staff origin in the CSP."""
    web = tmp_path / "web"; (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html></html>"); (web / "assets" / "a.js").write_text("1")
    e = Env(tmp_path, web=web)
    for r in (e.c.get("/"), e.c.get("/some/spa/route"), e.c.get("/assets/a.js"), e.c.get("/customer/zzz"), e.c.post("/customer/end", json={})):
        assert r.headers["content-security-policy"] == CSP and "microphone=(self)" in r.headers["permissions-policy"], r.url
    assert e.c.get("/").headers["cache-control"] == "no-store" and e.c.get("/../../etc/passwd").text.startswith("<html")
    assert e.c.get("/a%00b").status_code == 200  # a NUL byte falls back to the page, never a 500
    assert "8900" not in CSP and "console" not in CSP and "connect-src 'self' ws://call.localhost:9980;" in CSP
    assert e.c.get("/customer/lines").json()["lines"][0]["key"] in LINES


def test_logs_carry_no_secrets(env, caplog):
    """M30: a body, query or token in a log line."""
    caplog.set_level(logging.DEBUG)
    env.start()
    env.c.post("/customer/keypad", json={"customer_id": "C1001", "pin": "7391", "card_last4": "4242"}, headers=H)
    env.c.post("/customer/chat/messages", json={"text": "hello-secret-message 19700101 123456"}, headers=H)
    env.c.get("/customer/events?x=19700101")
    out = "\n".join(r.getMessage() for r in caplog.records if r.name != "httpx2")  # httpx2 is the test client, not the gateway
    assert not [w for w in SECRET_WORDS if w in out] and KEYPAD not in out
    assert CALL not in "\n".join(r.getMessage() for r in caplog.records if r.name == "synapse.customer")


def test_oversize_body_is_refused_and_the_app_imports_nothing_from_the_console(env):
    """M31: no body cap; M32: staff code in the customer package."""
    assert env.c.post("/customer/session", content=b'{"line":"main","channel":"chat","x":"' + b"a" * 5000 + b'"}', headers=H).status_code == 413
    src = "".join(f.read_text() for f in package_files(CUSTOMER))
    assert "synapse.console" not in src and "/staff" not in src and "X-Staff" not in src


@pytest.mark.parametrize("length", [True, False])
def test_oversize_body_is_refused_without_reading_it_all(env, length):
    """M33: the cap is checked after the whole body is read (a chunked body has no length to refuse on)."""
    import asyncio
    sent = []

    async def run():
        chunks = [b"a" * 1024] * 4000  # 4 MB
        q = iter(chunks)
        hdrs = [(k.lower().encode(), v.encode()) for k, v in H.items()] + [(b"host", b"help.localhost")]
        if length:
            hdrs.append((b"content-length", str(1024 * 4000).encode()))

        async def receive():
            c = next(q, None)
            if c is None:
                return {"type": "http.disconnect"}
            sent.append(c)
            return {"type": "http.request", "body": c, "more_body": True}
        out = []

        async def send(m):
            out.append(m)
        await env.app({"type": "http", "method": "POST", "path": "/customer/session", "raw_path": b"/customer/session",
                       "query_string": b"", "headers": hdrs, "scheme": "http", "server": ("h", 80), "client": ("1.2.3.4", 1),
                       "http_version": "1.1", "root_path": ""}, receive, send)
        return out[0]["status"]
    assert asyncio.run(run()) == 413
    assert len(sent) <= 8  # 4 KB cap: stopped after a few chunks, not 4000


STRICT_DIRECTIVES = [
    "default-src 'none'", "script-src 'self'", "style-src 'self'", "img-src 'self'", "font-src 'self'",
    "connect-src 'self' ws://call.localhost:9980", "media-src 'self' blob:", "worker-src 'none'", "frame-src 'none'",
    "frame-ancestors 'none'", "form-action 'self'", "base-uri 'none'", "object-src 'none'",
    "require-trusted-types-for 'script'", "trusted-types 'none'"]
TRUSTED_TYPES = STRICT_DIRECTIVES[-2:]


def _csp_in_fresh_process(mode: str | None) -> str:
    env = {k: v for k, v in os.environ.items() if k != "CUSTOMER_CSP_MODE"} | ({} if mode is None else {"CUSTOMER_CSP_MODE": mode})
    return subprocess.run([sys.executable, "-c", "from synapse.customer.app import CSP, HEADERS; assert HEADERS['Content-Security-Policy'] == CSP; print(CSP)"],
                          env=env, capture_output=True, text=True, check=True).stdout.strip()


def test_csp_strict_is_the_default_and_keeps_every_directive():
    """Mutants: default flipped to relaxed; a directive dropped or changed in strict."""
    assert CSP.split("; ") == STRICT_DIRECTIVES and csp_for(None) == csp_for("strict") == CSP
    assert _csp_in_fresh_process(None).split("; ") == STRICT_DIRECTIVES


def test_csp_relaxed_differs_only_by_the_two_trusted_types_directives():
    """Mutant: relaxed drops (or weakens) any other directive."""
    relaxed = csp_for("relaxed").split("; ")
    assert relaxed == [d for d in STRICT_DIRECTIVES if d not in TRUSTED_TYPES]
    assert _csp_in_fresh_process("relaxed").split("; ") == relaxed


@pytest.mark.parametrize("mode", ["", "Relaxed", "RELAXED", " relaxed", "off", "none", "0", "true", "strict ", "relaxed;"])
def test_csp_unknown_mode_fails_closed_to_strict(mode):
    """Mutant: an unknown value (or a case variant) selects relaxed."""
    assert csp_for(mode) == CSP
    assert _csp_in_fresh_process(mode).split("; ") == STRICT_DIRECTIVES


@pytest.mark.parametrize("url,want", [("wss://call.localhost:9980", "wss://call.localhost:9980"), ("ws://call.localhost:9980", "ws://call.localhost:9980"),
                                      ("", "ws://call.localhost:9980"), ("wss://x.test:1; script-src *", "ws://call.localhost:9980"), ("https://call.localhost:9980", "ws://call.localhost:9980")])
def test_csp_connect_src_follows_livekit_ws_url_and_fails_closed(url, want):
    """The mtls overlay hands the browser a wss URL; a bad value must not widen the policy."""
    env = {k: v for k, v in os.environ.items() if k != "CUSTOMER_CSP_MODE"} | {"LIVEKIT_WS_URL": url}
    out = subprocess.run([sys.executable, "-c", "from synapse.customer.app import CSP; print(CSP)"], env=env, capture_output=True, text=True, check=True).stdout
    assert f"connect-src 'self' {want};" in out


def test_transcript_downloads_after_the_chat_ended(env):
    """H1 / M1, M2, M3, M4, M5: after End only the transcript route opens, on the call's own kept token."""
    env.start()
    assert env.c.post("/customer/end", json={}, headers=H).status_code == 200
    n = len(env.seen)
    r = env.c.get("/customer/transcript?call_id=" + "d" * 32 + "&id=" + "e" * 32)
    assert r.status_code == 200 and "withheld" in r.text and r.headers["content-disposition"] == 'attachment; filename="synapse-chat.txt"'  # mutant: filename taken from the call or the query
    assert env.seen[-1][1] == f"/calls/{CALL}/transcript/export" and env.seen[-1][2]["x-keypad-token"] == KEYPAD and len(env.seen) == n + 1
    for call in (lambda: env.c.post("/customer/chat/messages", json={"text": "x"}, headers=H), lambda: env.c.get("/customer/events"),
                 lambda: env.c.post("/customer/call/token", json={}, headers=H), lambda: env.c.post("/customer/end", json={}, headers=H)):
        assert call().status_code == 410
    assert len(env.seen) == n + 1  # none of them reached call-state
    assert env.c.post("/customer/feedback", json={"rating": 5}, headers=H).json() == {"state": "thanks"}


def test_transcript_after_the_window_is_410_expired(env):
    """Upstream refuses the kept token once the window passed: the gateway answers 410 and leaks nothing."""
    env.start()
    env.c.post("/customer/end", json={}, headers=H)
    env.status["/calls/" + CALL + "/transcript/export"] = 403
    r = env.c.get("/customer/transcript")
    assert r.status_code == 410 and r.json() == {"error": "expired"} and "UPSTREAM" not in r.text and KEYPAD not in r.text


def test_transcript_is_the_own_sessions_call_only(env):
    """M5: a second browser without a session gets 410; the id never comes from the request."""
    other = TestClient(env.app, base_url=ORIGIN, raise_server_exceptions=False)
    assert other.get("/customer/transcript?call_id=" + CALL).status_code == 410 and not env.seen


def test_feedback_comment_masks_an_email_in_the_gateway_file(env):
    """H2: the gateway's feedback row keeps a typed email address."""
    env.start()
    env.c.post("/customer/end", json={}, headers=H)
    assert env.c.post("/customer/feedback", json={"rating": 4, "comment": "write to jo.smith@example.com please"}, headers=H).status_code == 200
    assert "jo.smith" not in env.fb.read_text() and "example.com" not in env.fb.read_text()


def test_a_stream_the_client_never_starts_releases_its_slot(env):
    """H3: the stream counter is taken before the body runs and released only inside it, so a response cancelled before its
    first chunk keeps a slot for good (two such leaks lock the customer out of events)."""
    import asyncio
    from starlette.requests import Request
    env.start()
    sid = next(iter(env.app.state.sessions.by_id))
    scope = {"type": "http", "method": "GET", "path": "/customer/events", "query_string": b"", "scheme": "https", "root_path": "",
             "headers": [(b"cookie", f"__Host-syn_cust={sid}".encode())], "server": ("h", 1), "client": ("1.2.3.4", 5)}
    endpoint = next(r.endpoint for r in env.app.routes if getattr(r, "path", "") == "/customer/events")

    async def send(m):
        raise OSError("client gone before the first byte")

    async def go():
        resp = await endpoint(Request(scope))
        with pytest.raises(ExceptionGroup) as raised:  # the send error comes back wrapped by the task group
            await resp(scope, None, send)
        assert raised.group_contains(OSError, match="client gone")
    asyncio.run(go())
    assert next(iter(env.app.state.sessions.by_id.values())).streams == 0


PEER_TOKEN = "t" * 40


def test_with_the_peer_token_the_call_names_the_browsers_address_and_never_logs_it(tmp_path, caplog):
    """M: the peer header sent without the token (call-state ignores it), or the token in a log line."""
    env = Env(tmp_path, peer_token=PEER_TOKEN)
    with caplog.at_level(logging.DEBUG):
        assert env.start().status_code == 200
    _, path, h, _ = env.seen[-1]
    assert path == "/calls" and h["x-synapse-peer"] == "testclient" and h["x-synapse-peer-token"] == PEER_TOKEN
    assert PEER_TOKEN not in caplog.text


def test_without_a_peer_token_no_peer_header_is_sent(env):
    env.start()
    _, _, h, _ = env.seen[-1]
    assert "x-synapse-peer" not in h and "x-synapse-peer-token" not in h


@pytest.mark.parametrize("detail,code", [("too many live calls", "too_many_calls"), ("too many calls", "rate"), ("all lines are busy", "rate")])
def test_the_per_peer_live_cap_has_its_own_code_and_every_other_429_stays_rate(env, detail, code):
    """M: the cap worded as "sending messages too fast", or every 429 turned into too_many_calls."""
    env.status["/calls"], env.detail["/calls"] = 429, detail
    r = env.start()
    assert (r.status_code, r.json()) == (429, {"error": code}) and KEYPAD not in r.text


def test_a_spoken_answer_gets_the_larger_cap_only_on_its_own_route_and_no_text_comes_back(env):
    """M-voice: the voice clip route is proxied with its body as sent; the cap is raised for it alone."""
    env.start()
    clip = {"audio": "AQA" + "A" * 300_000}
    r = env.c.post("/customer/chat/voice", json=clip, headers=H)
    assert r.status_code == 200 and r.json() == {"state": "sent"}
    m, path, headers, body = env.seen[-1]
    assert (m, path, headers["x-keypad-token"], json.loads(body)) == ("POST", f"/calls/{CALL}/chat/voice", KEYPAD, clip)
    assert env.c.post("/customer/chat/messages", json={"text": "a" * 300_000}, headers=H).status_code == 413
    assert env.c.post("/customer/chat/voice", json={"audio": "A" * 400_000}, headers=H).status_code == 413

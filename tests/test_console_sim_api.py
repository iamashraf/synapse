"""/api/sim: staff reach call-state's public caller routes through fixed typed routes."""
import json
import logging

import httpx
import pytest

from console_fixtures import ORIGIN, PW, Env
from synapse.console.sim_api import SimConfig

CID = "ab" * 16
KEYPAD = "kp-" + "s3cr3t" * 4
JWT = "jwt-" + "x" * 30
CS_ORIGIN = "http://console.localhost:8900"


class Fake:
    """Call-state's public listener: records every request, answers from a table."""

    def __init__(self):
        self.seen, self.status, self.stream_status = [], {}, 200
        self.mint = None  # an iterator of call ids, when a test needs several distinct calls

    def handler(self, req: httpx.Request):
        self.seen.append(req)
        path = req.url.path
        st = self.status.get(path)
        if st:
            return httpx.Response(st, json={"detail": "upstream words " + KEYPAD})
        if path == "/calls":
            body = json.loads(req.content)
            out = {"call_id": next(self.mint) if self.mint else CID, "keypad_token": KEYPAD, "room": "r1", "worker_token": "w-secret"}
            if body["channel"] == "voice":
                out |= {"token": JWT, "livekit": {"ws_url": "wss://call.localhost:9980", "api_key": "k"}}
            return httpx.Response(200, json=out)
        if path.endswith("/chat/stream"):
            if self.stream_status != 200:
                return httpx.Response(self.stream_status, json={"detail": "not_chat"})

            async def body():
                yield b"id: 1\nevent: message\ndata: {\"text\":\"hello\"}\n\n"
                yield b"id: 2\nevent: message\ndata: {\"text\":\"again\"}\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body())
        if path.endswith("/voice-leg"):
            return httpx.Response(200, json={"room": "r1", "token": JWT, "livekit": {"ws_url": "wss://call.localhost:9980"}, "worker_token": "w"})
        return httpx.Response(200, json={"ok": True, "keypad_token": KEYPAD, "verified": True})


@pytest.fixture
def sim(tmp_path):
    fake = Fake()
    cfg = SimConfig(httpx.AsyncClient(base_url="https://callstate:8800", transport=httpx.MockTransport(fake.handler)), origin=CS_ORIGIN,
                    customers=frozenset({"C0001"}))
    env = Env(tmp_path, sim=cfg)
    env.fake, env.cfg = fake, cfg
    env.app.state.ctx.users.add_user("abe", PW, "admin")
    env.admin2 = env.session("abe")  # a second test-call holder: only roles that may draft flows place test calls
    for c in (env.admin, env.admin2, env.sup, env.agent):  # every user owns CID unless a test says otherwise
        cfg.live[c.id] = {CID: cfg.clock()}
    return env


def post(c, path, body=None, token=KEYPAD, **h):
    return c.post(path, json=body, headers={**c.h, **({"X-Keypad-Token": token} if token else {}), **h})


def create(c, channel="chat"):
    return post(c, "/api/sim/calls", {"line": "main", "channel": channel}, token=None)


@pytest.mark.parametrize("who", ["admin", "admin2"])
def test_a_flow_drafter_can_create_and_the_body_is_forwarded_with_test_and_origin(sim, who):
    r = create(getattr(sim, who))
    assert r.status_code == 200
    j = r.json()
    assert j["call_id"] == CID and j["keypad_token"] == KEYPAD and "worker_token" not in j and "token" not in j
    up = sim.fake.seen[-1]
    assert json.loads(up.content) == {"line": "main", "channel": "chat", "test": True}
    assert up.headers["origin"] == CS_ORIGIN and "x-staff-token" not in up.headers and "cookie" not in up.headers


def test_voice_create_returns_the_room_token_and_only_the_ws_url(sim):
    j = create(sim.admin, "voice").json()
    assert j["token"] == JWT and j["livekit"] == {"ws_url": "wss://call.localhost:9980"}


def test_no_session_is_401_and_nothing_goes_upstream(sim, tmp_path):
    from fastapi.testclient import TestClient
    c = TestClient(sim.app, base_url=ORIGIN, headers={"Origin": ORIGIN})
    assert c.post("/api/sim/calls", json={"line": "main", "channel": "chat"}).status_code == 401
    assert c.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD}).status_code == 401
    assert sim.fake.seen == []


@pytest.mark.parametrize("who", ["sup", "agent"])
def test_a_role_that_may_not_draft_flows_is_refused_a_test_call(sim, who):
    # owner ruling 2026-11-23: test calls are real calls, so only roles that may draft flows may place one
    r = create(getattr(sim, who))
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden" and sim.fake.seen == []
    assert post(getattr(sim, who), f"/api/sim/calls/{CID}/messages", {"text": "hi"}).status_code == 403 and sim.fake.seen == []


def test_missing_csrf_or_foreign_origin_is_403_and_nothing_goes_upstream(sim):
    c = sim.admin
    assert c.post("/api/sim/calls", json={"line": "main", "channel": "chat"}).status_code == 403
    r = c.post("/api/sim/calls", json={"line": "main", "channel": "chat"}, headers={**c.h, "Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_invalid"
    assert sim.fake.seen == []


def test_messages_forward_the_keypad_token_and_origin_and_scrub_the_answer(sim):
    r = post(sim.admin, f"/api/sim/calls/{CID}/messages", {"text": "hi"})
    assert r.status_code == 200 and r.json() == {"ok": True, "verified": True}  # keypad_token dropped
    up = sim.fake.seen[-1]
    assert up.url.path == f"/calls/{CID}/messages" and up.headers["x-keypad-token"] == KEYPAD and up.headers["origin"] == CS_ORIGIN
    assert json.loads(up.content) == {"text": "hi"}


@pytest.mark.parametrize("path,body,up", [
    ("verify", {"customer_id": "C0001", "pin": "1234", "card_last4": "4242"}, "/verify"),
    ("verify/start", {"customer_id": "C0001", "dob": "1990-01-02"}, "/caller/chat/verify/start"),
    ("verify/code", {"code": "123456"}, "/caller/chat/verify/code"),
    ("end", None, "/end"), ("voice-leg", None, "/voice-leg")])
def test_each_route_maps_to_one_fixed_upstream_path(sim, path, body, up):
    assert post(sim.admin2, f"/api/sim/calls/{CID}/{path}", body).status_code == 200
    assert sim.fake.seen[-1].url.path == f"/calls/{CID}{up}"


def test_bodies_refuse_extra_and_bad_fields_and_the_error_never_echoes_input(sim):
    for path, body in (("messages", {"text": "hi", "x": 1}), ("verify/code", {"code": "12"}), ("verify", {"customer_id": "C1", "pin": "9999", "card_last4": "1", "z": 1})):
        r = post(sim.admin, f"/api/sim/calls/{CID}/{path}", body)
        assert r.status_code == 422 and "9999" not in r.text
    assert post(sim.admin, "/api/sim/calls", {"line": "main", "channel": "chat+voice"}, token=None).status_code == 422
    assert post(sim.admin, "/api/sim/calls", {"line": "main", "channel": "chat", "test": False}, token=None).status_code == 422
    assert sim.fake.seen == []


def test_bad_call_id_or_missing_token_is_400_before_any_upstream_call(sim):
    assert post(sim.admin, "/api/sim/calls/not-hex/messages", {"text": "hi"}).status_code == 400
    assert post(sim.admin, f"/api/sim/calls/{CID}/messages", {"text": "hi"}, token="").status_code == 400
    assert sim.fake.seen == []


@pytest.mark.parametrize("up,want", [(401, 410), (403, 410), (404, 503), (409, 409), (413, 413), (422, 422), (429, 429), (500, 503)])
def test_status_map_and_upstream_text_never_travels(sim, up, want):
    sim.fake.status[f"/calls/{CID}/messages"] = up
    r = post(sim.admin, f"/api/sim/calls/{CID}/messages", {"text": "hi"})
    assert r.status_code == want and "upstream words" not in r.text and KEYPAD not in r.text


def test_a_refused_create_is_503_not_expired(sim):
    sim.fake.status["/calls"] = 403
    assert create(sim.admin).status_code == 503


def test_upstream_down_is_503(sim):
    def boom(req):
        raise httpx.ConnectError("no")
    sim.cfg.client._transport = httpx.MockTransport(boom)
    assert create(sim.admin).json()["error"]["code"] == "dependency_down"


def test_not_configured_is_503(tmp_path):
    e = Env(tmp_path)
    assert create(e.admin).status_code == 503


def test_stream_relays_frames_forwards_last_event_id_and_headers(sim):
    r = sim.admin.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD, "Last-Event-ID": "7"})
    assert r.status_code == 200 and r.text.count("event: message") == 2
    assert r.headers["cache-control"] == "no-store" and r.headers["x-accel-buffering"] == "no"
    up = sim.fake.seen[-1]
    assert up.url.path == f"/calls/{CID}/chat/stream" and up.headers["last-event-id"] == "7" and up.headers["x-keypad-token"] == KEYPAD
    assert up.headers["origin"] == CS_ORIGIN
    assert sim.admin.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD, "Last-Event-ID": "x"}).status_code == 200
    assert "last-event-id" not in sim.fake.seen[-1].headers


def test_stream_of_a_non_chat_call_is_409_and_the_stream_slot_is_freed(sim):
    sim.fake.stream_status = 409
    for _ in range(5):  # more than max_streams: a refusal must not leak a slot
        r = sim.admin.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD})
        assert r.status_code == 409 and r.json()["error"]["code"] == "conflict"


def test_stream_stops_when_the_staff_session_ends(sim):
    sim.cfg.client._transport = httpx.MockTransport(lambda req: httpx.Response(200, content=_Long(sim)))
    r = sim.admin.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD})
    assert r.status_code == 200 and r.text.count("data:") < 50


class _Long(httpx.AsyncByteStream):
    def __init__(self, env):
        self.env = env

    async def __aiter__(self):
        for i in range(50):
            if i == 2:
                self.env.admin.post("/api/logout", headers=self.env.admin.h)
            yield b"data: x\n\n"


def test_a_sim_create_writes_an_audit_row_and_voice_leg_too(sim):
    create(sim.admin2)
    row = sim.audit.rows[-1]
    assert (row["action"], row["outcome"], row["call_id"], row["actor"]) == ("sim.create", "allowed", CID, sim.admin2.id)
    assert KEYPAD not in json.dumps(sim.audit.rows)
    post(sim.admin2, f"/api/sim/calls/{CID}/voice-leg")
    assert sim.audit.rows[-1]["action"] == "sim.create" and sim.audit.rows[-1]["resource"] == "voice-leg"


def test_audit_failure_fails_closed_and_closes_the_call_just_opened(sim):
    sim.audit.fail = True
    r = create(sim.admin)
    assert r.status_code == 503 and sim.fake.seen[-1].url.path == f"/calls/{CID}/end"


def test_create_rate_cap_and_live_cap(sim):
    sim.cfg.live.clear()
    sim.fake.mint = iter(f"{i:032x}" for i in range(1, 99))
    assert [create(sim.admin).status_code for _ in range(3)] == [200, 200, 200]
    r = create(sim.admin)  # three live calls: the fourth is refused
    assert r.status_code == 429 and r.headers["retry-after"] == "60" and sim.audit.rows[-1]["reason"] == "rate_limit"
    post(sim.admin, f"/api/sim/calls/{1:032x}/end")  # ending one frees a slot
    assert create(sim.admin).status_code == 200
    assert create(sim.admin2).status_code == 200  # another user has their own count


def test_per_minute_create_cap(sim):
    sim.cfg.max_live = 99
    sim.cfg.live.clear()
    sim.fake.mint = iter(f"{i:032x}" for i in range(1, 99))
    codes = [create(sim.admin).status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]


def test_oversized_body_is_413(sim):
    r = sim.admin.post(f"/api/sim/calls/{CID}/messages", content=b'{"text":"' + b"a" * 20000 + b'"}', headers={**sim.admin.h, "X-Keypad-Token": KEYPAD, "content-type": "application/json"})
    assert r.status_code == 413 and sim.fake.seen == []


def test_no_secret_in_any_log(sim, caplog):
    caplog.set_level(logging.DEBUG)
    create(sim.admin, "voice")
    post(sim.admin, f"/api/sim/calls/{CID}/messages", {"text": "hi"})
    post(sim.admin, f"/api/sim/calls/{CID}/voice-leg")
    sim.fake.status[f"/calls/{CID}/end"] = 500
    post(sim.admin, f"/api/sim/calls/{CID}/end")
    sim.admin.get(f"/api/sim/calls/{CID}/stream", headers={"X-Keypad-Token": KEYPAD})
    assert logging.getLogger("httpx").level >= logging.WARNING
    text = caplog.text
    assert KEYPAD not in text and JWT not in text and "w-secret" not in text and CID not in text


def test_verify_accepts_only_listed_customer_ids_and_refuses_alike(sim):
    ok = post(sim.admin, f"/api/sim/calls/{CID}/verify/start", {"customer_id": "C0001", "dob": "1990-01-02"})
    other = post(sim.admin, f"/api/sim/calls/{CID}/verify/start", {"customer_id": "C9999", "dob": "1990-01-02"})
    kp = post(sim.admin, f"/api/sim/calls/{CID}/verify", {"customer_id": "C9999", "pin": "1234", "card_last4": "4242"})
    assert ok.status_code == 200 and other.status_code == 400 and kp.status_code == 400
    assert other.json()["error"]["code"] == "bad_request" and "C9999" not in other.text and "1234" not in kp.text
    assert len([r for r in sim.fake.seen if "verify" in r.url.path]) == 1


def test_unset_customer_list_refuses_every_id(sim):
    sim.cfg.customers = frozenset()
    for path, body in (("verify/start", {"customer_id": "C0001", "dob": "1990-01-02"}), ("verify", {"customer_id": "C0001", "pin": "1", "card_last4": "1"})):
        assert post(sim.admin, f"/api/sim/calls/{CID}/{path}", body).status_code == 400
    assert sim.fake.seen == []


def test_a_failed_end_keeps_the_call_open_and_counted(sim):
    sim.fake.status[f"/calls/{CID}/end"] = 500
    assert post(sim.admin, f"/api/sim/calls/{CID}/end").status_code == 503
    assert CID in sim.cfg.live[sim.admin.id]
    sim.fake.status.clear()
    assert post(sim.admin, f"/api/sim/calls/{CID}/end").status_code == 200
    assert CID not in sim.cfg.live[sim.admin.id]


def test_concurrent_creates_cannot_exceed_the_live_cap(sim):
    import asyncio
    sim.cfg.live.clear()
    sim.cfg.max_live = 3  # the per-minute limit (5) is read at router build: 5 concurrent creates fit it
    n = iter(range(1, 99))

    async def slow(req):
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"call_id": f"{next(n):032x}", "keypad_token": KEYPAD})
    sim.cfg.client._transport = httpx.MockTransport(slow)

    async def go():
        c = sim.admin
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=sim.app), base_url=ORIGIN, cookies=dict(c.cookies.items()),
                                     headers={"Origin": ORIGIN, **c.h}) as a:
            rs = await asyncio.gather(*[a.post("/api/sim/calls", json={"line": "main", "channel": "chat"}) for _ in range(5)])
        return sorted(r.status_code for r in rs)
    assert asyncio.run(go()) == [200, 200, 200, 429, 429]
    assert len(sim.cfg.live[sim.admin.id]) == 3


def test_a_call_id_the_user_did_not_open_is_refused_on_every_route(sim):
    other = "cd" * 16
    for m, path, body in (("post", "messages", {"text": "hi"}), ("post", "end", None), ("post", "voice-leg", None),
                          ("post", "verify/code", {"code": "123456"}), ("get", "stream", None)):
        c = sim.admin
        r = (c.get if m == "get" else lambda u, **k: c.post(u, json=body, **k))(f"/api/sim/calls/{other}/{path}", headers={**c.h, "X-Keypad-Token": KEYPAD})
        assert r.status_code == 410 and r.json()["error"]["code"] == "expired", path
    sim.cfg.live[sim.admin2.id] = {}  # another user's own call is equally refused
    assert post(sim.admin2, f"/api/sim/calls/{CID}/messages", {"text": "hi"}).status_code == 410
    assert sim.fake.seen == []

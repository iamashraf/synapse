"""/api/studio/chat/sessions/{s}/events and /api/studio/blocks/{kind}/{name}/versions/{v}/gate/events: the console relays the studio's
event feeds with the same session, role and audit rules as the routes they replace the polling of."""
import asyncio

import httpx
import pytest

from synapse.console import studio_api
from test_console_studio_lifecycle import ISO, USERS, Env as LcEnv  # noqa: F401

SID = "s" + "ab" * 8
CHAT = f"/api/studio/chat/sessions/{SID}/events"
GATE = "/api/studio/blocks/guardrail/g_one/versions/v001/gate/events"
UP_CHAT = f"/internal/studio/v1/assistant/sessions/{SID}/events"
UP_GATE = "/internal/studio/v1/blocks/guardrail/g_one/versions/v001/gate/events"
FRAMES = [b'id: 4\nevent: message\ndata: {"id": 4, "role": "assistant"}\n\n',
          b'event: state\ndata: {"status": "open", "pending": false}\n\n',
          b": ping\n\n"]


class Body(httpx.AsyncByteStream):
    pace = 0.0

    def __init__(self, chunks, hook=None):
        self.chunks, self.hook, self.closed = chunks, hook, False

    async def __aiter__(self):
        for i, c in enumerate(self.chunks):
            if self.hook:
                self.hook(i)
            if self.pace:
                await asyncio.sleep(self.pace)
            yield c

    async def aclose(self):
        self.closed = True


class Studio:
    def __init__(self):
        self.seen, self.status, self.bodies, self.chunks, self.hook, self.down = [], 200, [], FRAMES, None, False

    def __call__(self, req):
        self.seen.append(req)
        if self.down:
            raise httpx.ConnectError("refused")
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": "forbidden", "message": "SECRET studio words"}})
        body = Body(self.chunks, self.hook)
        self.bodies.append(body)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_api, "FEEDS", studio_api.Feeds(per_session=2, total=3))
    studio = Studio()
    e = LcEnv(tmp_path, client=httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(studio)))
    e.studio, e.alice = studio, e.login("alice")
    return e


def rows(env, verb):
    return [r for r in env.audit.rows if r["action"] == verb]


@pytest.mark.parametrize("path,up,verb", [(CHAT, UP_CHAT, "studio.chat.stream"), (GATE, UP_GATE, "studio.gate.stream")])
def test_the_feed_is_relayed_whole_with_the_stream_headers_and_one_audit_row(env, path, up, verb):
    r = env.alice.get(path)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-accel-buffering"] == "no"
    assert r.content == b"".join(FRAMES)
    (req,) = env.studio.seen
    assert req.url.path == up and req.headers["x-synapse-staff"].startswith("adm-0001;admin;")
    assert "cookie" not in req.headers and "x-csrf-token" not in req.headers
    assert [r["outcome"] for r in rows(env, verb)] == ["attempt"]  # one row per open, none per event
    assert studio_api.FEEDS.total == 0 and env.studio.bodies[0].closed


def test_last_event_id_is_forwarded_from_the_header_or_the_query_and_junk_is_dropped(env):
    env.alice.get(CHAT, headers={"Last-Event-ID": "7"})
    env.alice.get(CHAT + "?last_event_id=9")
    env.alice.get(CHAT, headers={"Last-Event-ID": "x"})
    env.alice.get(CHAT + "?last_event_id=" + "9" * 40)
    got = [r.headers.get("last-event-id") for r in env.studio.seen]
    assert got == ["7", "9", None, None]
    assert all("last_event_id" not in str(r.url) for r in env.studio.seen)


@pytest.mark.parametrize("path", [CHAT, GATE])
def test_no_session_is_401_and_nothing_goes_upstream(env, path):
    from fastapi.testclient import TestClient
    from console_fixtures import ORIGIN
    c = TestClient(env.app, base_url=ORIGIN, raise_server_exceptions=False)
    assert c.get(path).status_code == 401
    assert env.studio.seen == []


def test_a_role_without_the_screens_permission_is_403_and_nothing_goes_upstream(env):
    ann, sam = env.login("ann"), env.login("sam")
    assert ann.get(CHAT).status_code == 403 and sam.get(CHAT).status_code == 403  # studio.chat is admin only
    assert ann.get(GATE).status_code == 403  # studio.read excludes the agent role
    assert env.studio.seen == []
    assert sam.get(GATE).status_code == 200  # a supervisor reads the gate, as the report route allows


@pytest.mark.parametrize("path", ["/api/studio/chat/sessions/nope/events", "/api/studio/blocks/nokind/g_one/versions/v001/gate/events",
                                  "/api/studio/blocks/guardrail/G_ONE/versions/v001/gate/events", "/api/studio/blocks/guardrail/g_one/versions/x/gate/events"])
def test_a_bad_id_is_404_and_nothing_goes_upstream(env, path):
    assert env.alice.get(path).status_code == 404
    assert env.studio.seen == []


@pytest.mark.parametrize("up,want,code", [(404, 404, "not_found"), (403, 403, "forbidden"), (429, 429, "rate_limited"),
                                          (500, 502, "dependency_down"), (503, 503, "dependency_down")])
def test_a_studio_refusal_is_mapped_with_no_studio_words_and_the_slot_is_freed(env, up, want, code):
    env.studio.status = up
    for _ in range(4):  # more than the cap: a refused open never keeps its slot
        r = env.alice.get(CHAT)
        assert r.status_code == want and r.json()["error"]["code"] == code and "SECRET" not in r.text
    assert studio_api.FEEDS.total == 0
    assert [r["outcome"] for r in rows(env, "studio.chat.stream")][:2] == ["attempt", "denied" if up in (401, 403) else "error"]


def test_a_studio_that_is_down_is_503(env):
    env.studio.down = True
    r = env.alice.get(CHAT)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    assert studio_api.FEEDS.total == 0


def test_the_per_session_cap_is_429_with_retry_after_and_the_per_process_cap_too(env):
    sid = env.alice.cookies.get("session") or env.alice.cookies.get("__Host-session")
    held = [studio_api.FEEDS.take(sid), studio_api.FEEDS.take(sid)]
    r = env.alice.get(CHAT)
    assert r.status_code == 429 and r.headers["retry-after"] == "5" and env.studio.seen == []
    held.pop()()
    assert env.alice.get(CHAT).status_code == 200
    held.append(studio_api.FEEDS.take("other"))
    held.append(studio_api.FEEDS.take("other2"))
    assert env.alice.get(CHAT).status_code == 429  # three open in all
    for h in held:
        h()
    assert studio_api.FEEDS.total == 0


def test_a_slot_release_is_idempotent():
    f = studio_api.Feeds(per_session=1, total=1)
    release = f.take("a")
    release()
    release()
    assert f.total == 0


def test_an_audit_outage_blocks_the_open_and_nothing_goes_upstream(env):
    env.audit.fail = True
    r = env.alice.get(CHAT)
    assert r.status_code == 503 and env.studio.seen == [] and studio_api.FEEDS.total == 0


def test_the_stream_ends_when_the_staff_session_ends(env, monkeypatch):
    monkeypatch.setattr(studio_api, "RECHECK_S", 0)
    env.studio.chunks = FRAMES[:1] + [b": ping\n\n"] * 40
    env.studio.hook = lambda i: env.alice.post("/api/logout", headers=env.alice.h) if i == 2 else None
    r = env.alice.get(CHAT)
    assert r.status_code == 200 and r.content.count(b": ping") < 40
    assert studio_api.FEEDS.total == 0 and env.studio.bodies[0].closed


def test_the_stream_ends_when_the_role_is_taken_away(env, monkeypatch):
    monkeypatch.setattr(studio_api, "RECHECK_S", 0)
    env.studio.chunks = FRAMES[:1] + [b": ping\n\n"] * 40
    uid = env.ctx.users.find("alice")
    env.studio.hook = lambda i: env.ctx.users.set_roles(uid, ["agent"]) if i == 2 else None
    r = env.alice.get(CHAT)
    assert r.status_code == 200 and r.content.count(b": ping") < 40 and studio_api.FEEDS.total == 0


def test_the_stream_ends_at_its_max_lifetime(env, monkeypatch):
    monkeypatch.setattr(studio_api, "STREAM_MAX_S", 0)
    env.studio.chunks = [b": ping\n\n"] * 40
    r = env.alice.get(CHAT)
    assert r.status_code == 200 and r.content.count(b": ping") < 40 and studio_api.FEEDS.total == 0


@pytest.mark.parametrize("bad", [b'event: message\ndata: {"id": 1, "text": "my card 4111 1111 1111 1111"}\n\n',
                                 b'event: message\ndata: {"id": 1, "role": {"nested": 1}}\n\n',
                                 b'event: mystery\ndata: {}\n\n', b"event: state\ndata: not json\n\n"])
def test_a_frame_that_is_not_ids_and_state_is_never_relayed_and_ends_the_stream(env, bad):
    env.studio.chunks = [FRAMES[0], bad, FRAMES[1]]
    r = env.alice.get(CHAT)
    assert r.status_code == 200 and r.content == FRAMES[0] and b"4111" not in r.content
    assert studio_api.FEEDS.total == 0


def test_a_frame_split_across_chunks_is_relayed_once_whole(env):
    f = FRAMES[0]
    env.studio.chunks = [f[:10], f[10:25], f[25:]]
    assert env.alice.get(CHAT).content == f


def test_gate_events_are_relayed(env):
    env.studio.chunks = [b'event: gate.started\ndata: {"version": "v001", "status": "queued"}\n\n',
                         b'event: gate.settled\ndata: {"version": "v001", "status": "passed"}\n\n']
    assert env.alice.get(GATE).content == b"".join(env.studio.chunks)


def test_a_browser_that_leaves_mid_stream_frees_the_slot_and_closes_the_studio_stream(env, monkeypatch):
    monkeypatch.setattr(Body, "pace", 0.01)
    env.studio.chunks = FRAMES[:1] + [b": ping\n\n"] * 5000
    cookie = "; ".join(f"{k}={v}" for k, v in env.alice.cookies.items())

    async def go():
        gone, sent, first = asyncio.Event(), [], [True]

        async def receive():
            if first[0]:
                first[0] = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(m):
            sent.append(m)
            if m["type"] == "http.response.body" and m.get("body"):
                gone.set()
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "path": CHAT, "raw_path": CHAT.encode(),
                 "query_string": b"", "scheme": "https", "server": ("console.localhost", 8900), "client": ("203.0.113.9", 1),
                 "headers": [(b"host", b"console.localhost:8900"), (b"cookie", cookie.encode())]}
        await asyncio.wait_for(env.app(scope, receive, send), 10)
        return sent

    sent = asyncio.run(go())
    assert sent[0]["status"] == 200 and len(sent) < 500
    assert studio_api.FEEDS.total == 0 and env.studio.bodies[0].closed

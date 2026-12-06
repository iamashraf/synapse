"""Races between requests: each test forces one interleaving with an injected hook, never with sleeps."""
import asyncio
import re
import sqlite3
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.requests import Request

from console_fixtures import CALL, ORIGIN, PW, Env, calls_env
from synapse.console import events, users as users_mod
from synapse.console.auth import Subject
from synapse.console.calls_api import Watcher
from synapse.console.errors import ApiError
from synapse.console.sim_api import SimConfig
from synapse.console.throttle import ANON, LIMIT

NEW = "my fresh passphrase 42"


def fresh(env):
    return TestClient(env.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)


def reset_after_compare(monkeypatch, env, name):
    """An admin's reset_to_invited commits right after the password compare, before anything is written."""
    users, uid, real = env.app.state.ctx.users, env.app.state.ctx.users.find(name), users_mod.check_hash

    def racing(stored, pw):
        ok = real(stored, pw)
        users.reset_to_invited(uid)
        return ok
    monkeypatch.setattr(users_mod, "check_hash", racing)
    return uid


# ---- D1: a session or password write is bound to the credential that was verified ---------------------------------
def test_an_admin_reset_between_verify_and_session_leaves_no_session(tmp_path, monkeypatch):
    env = Env(tmp_path)
    uid = reset_after_compare(monkeypatch, env, "sam")
    c = fresh(env)
    r = c.post("/api/login", json={"username": "sam", "password": PW})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_credentials"
    assert c.get("/api/me").status_code == 401
    assert env.app.state.ctx.users.status(uid) == "invited"


def test_an_admin_reset_between_verify_and_set_password_is_not_overwritten(tmp_path, monkeypatch):
    env = Env(tmp_path)
    uid = reset_after_compare(monkeypatch, env, "sam")
    r = env.sup.post("/api/me/password", json={"current": PW, "new": NEW}, headers=env.sup.h)
    assert r.status_code == 401
    assert env.app.state.ctx.users.status(uid) == "invited"  # the reset holds: no password was set over it
    assert env.sup.get("/api/me").status_code == 401


def test_an_admin_reset_between_set_password_and_the_rotated_session_leaves_no_session(tmp_path, monkeypatch):
    env = Env(tmp_path)
    ctx = env.app.state.ctx
    uid, real = ctx.users.find("sam"), ctx.sessions.create

    def racing(*a, **k):
        ctx.users.reset_to_invited(uid)
        return real(*a, **k)
    monkeypatch.setattr(ctx.sessions, "create", racing)
    r = env.sup.post("/api/me/password", json={"current": PW, "new": NEW}, headers=env.sup.h)
    assert r.status_code == 401
    assert env.sup.get("/api/me").status_code == 401 and ctx.users.status(uid) == "invited"


# ---- D4: events are scheduled onto the loop in id order --------------------------------------------------------------
class ShimLoop:
    """Records scheduled callbacks. The first publisher waits inside call_soon_threadsafe for the second to schedule
    first; with scheduling under the hub lock the second cannot, so the wait ends by its timeout (the passing path)."""

    def __init__(self):
        self.queued, self.a_in, self.b_done = [], threading.Event(), threading.Event()

    def is_running(self):
        return True

    def call_soon_threadsafe(self, cb, *args):
        if threading.current_thread().name == "A":
            self.a_in.set()
            self.b_done.wait(0.5)
        self.queued.append((cb, args))
        if threading.current_thread().name == "B":
            self.b_done.set()


@pytest.mark.parametrize("live", [False, True])
def test_two_publishers_are_delivered_in_id_order(live):
    hub, loop = events.EventHub(None, None), ShimLoop()
    hub.loop = loop
    sub = events.Subscriber(10, 0)
    sub.call_id = "c1"
    hub.subs.add(sub)
    pub = (lambda: hub.publish_live("call.speaking", {"id": "c1"})) if live else (lambda: hub.publish("line.bound", {"id": "c1"}))
    a, b = threading.Thread(target=pub, name="A"), threading.Thread(target=pub, name="B")
    a.start()
    assert loop.a_in.wait(5)  # A holds id 1 and is scheduling it
    b.start()
    a.join(5), b.join(5)
    for cb, args in loop.queued:
        cb(*args)
    assert [f.id for f in sub.drain()] == [1, 2]


# ---- streams called straight through their route function, so a test controls when the body runs --------------------
def route(app, path):
    flat = [s for r in app.routes for s in (r.original_router.routes if hasattr(r, "original_router") else [r])]
    return next(r.endpoint for r in flat if getattr(r, "path", None) == path)


def request(app, path, headers=()):
    return Request({"type": "http", "app": app, "method": "GET", "path": path, "query_string": b"",
                    "headers": [(k.encode(), v.encode()) for k, v in headers]})


def subject(env, c):
    return Subject(env.app.state.ctx.users.get(c.id), c.cookies.get("__Host-session"), c.csrf)


def test_a_live_view_whose_body_never_starts_still_unsubscribes(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start()
    hub, path = env.app.state.hub, f"/api/calls/{CALL}/live"

    async def go():
        resp = await route(env.app, "/api/calls/{call_id}/live")(call_id=CALL, request=request(env.app, path), who=subject(env, env.sup))
        assert hub.subs
        await resp.background()  # the response ended before its body ran
    asyncio.run(go())
    assert not hub.subs and not hub.streams


def test_events_replay_goes_out_before_a_frame_delivered_during_the_first_yield(tmp_path):
    env = calls_env(tmp_path)
    hub = env.app.state.hub
    for _ in range(2):
        hub.publish("call.step", {"id": CALL})

    async def go():
        resp = await route(env.app, "/api/events")(request=request(env.app, "/api/events", [("last-event-id", "0")]),
                                                    who=subject(env, env.sup))
        body = resp.body_iterator
        assert (await anext(body)).startswith("retry")
        hub.publish("call.step", {"id": CALL})
        await asyncio.sleep(0)  # one loop turn: the scheduled delivery runs
        out = [await anext(body) for _ in range(3)]
        await body.aclose()
        await resp.background()
        return [int(re.match(r"id: (\d+)", f).group(1)) for f in out]
    assert asyncio.run(go()) == [1, 2, 3]


# ---- D5: the sim stream cap is reserved before the upstream open --------------------------------------------------
KEYPAD = "kp-" + "s3cr3t" * 4


def test_concurrent_sim_streams_past_the_cap_get_exactly_one_429(tmp_path):
    arrived, ev = [], {}

    async def handler(req):  # call-state holds every stream open until the test lets go
        arrived.append(req)
        if len(arrived) == 3:
            ev["all_in"].set()
        await ev["gate"].wait()
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"")

    cfg = SimConfig(httpx.AsyncClient(base_url="https://callstate:8800", transport=httpx.MockTransport(handler)),
                    origin="http://console.localhost:8900", max_streams=2)
    env = Env(tmp_path, sim=cfg)
    cfg.live[env.admin.id] = {CALL: cfg.clock()}
    who, path = subject(env, env.admin), f"/api/sim/calls/{CALL}/stream"
    stream = route(env.app, "/api/sim/calls/{call_id}/stream")

    async def go():
        ev.update(gate=asyncio.Event(), all_in=asyncio.Event())
        tasks = [asyncio.create_task(stream(call_id=CALL, request=request(env.app, path), who=who, x_keypad_token=KEYPAD)) for _ in range(3)]
        # before the fix all three pass the cap and reach upstream; after it the third is refused without going there
        await asyncio.wait([asyncio.create_task(ev["all_in"].wait()), *tasks], return_when=asyncio.FIRST_COMPLETED)
        ev["gate"].set()
        return await asyncio.gather(*tasks, return_exceptions=True)
    out = asyncio.run(go())
    refused = [o for o in out if isinstance(o, ApiError)]
    assert len(refused) == 1 and refused[0].status == 429 and len(arrived) == 2


# ---- D7: a lock set while a right password was being compared stands --------------------------------------------
def test_a_lock_set_during_a_right_passwords_compare_is_not_cleared(tmp_path, monkeypatch):
    env = Env(tmp_path)
    ctx = env.app.state.ctx
    uid = ctx.users.find("sam")
    for _ in range(LIMIT - 1):
        ctx.throttle.fail(str(uid), ANON)
    b_in, a_failed = threading.Event(), threading.Event()
    real_check, real_fail = ctx.users.check, ctx.throttle.fail

    def check(name, password):  # the right password passed the lock check, then waits in its compare for A's failure
        out = real_check(name, password)
        if password == PW:
            b_in.set()
            a_failed.wait(5)
        return out

    def fail(*a):
        real_fail(*a)
        a_failed.set()
    monkeypatch.setattr(ctx.users, "check", check)
    monkeypatch.setattr(ctx.throttle, "fail", fail)
    got = {}
    b = threading.Thread(target=lambda: got.update(b=fresh(env).post("/api/login", json={"username": "sam", "password": PW})))
    b.start()
    assert b_in.wait(5)
    assert fresh(env).post("/api/login", json={"username": "sam", "password": "wrong password!!"}).status_code == 401
    b.join(5)
    assert got["b"].status_code == 429 and "syn_dev" not in got["b"].cookies
    assert ctx.throttle.retry_after(str(uid), ANON) > 0  # the lock A earned is still there


# ---- D2: blocking work stays off the event loop ---------------------------------------------------------------------
def off_loop(fn):
    """Wrap a blocking call so it waits for an asyncio task to set an event. On a worker thread the loop runs the task
    at once; on the loop itself the task cannot run, so the wait times out and `blocked` says so."""
    released, blocked = threading.Event(), []

    def wrapped(*a, **k):
        if not released.wait(2):
            blocked.append(fn.__name__)
        return fn(*a, **k)
    return wrapped, released, blocked


def test_the_events_stream_checks_its_session_off_the_loop(tmp_path, monkeypatch):
    env = calls_env(tmp_path)
    ctx, hub = env.app.state.ctx, env.app.state.hub
    peek, released, blocked = off_loop(ctx.sessions.peek)
    monkeypatch.setattr(ctx.sessions, "peek", peek)

    async def go():
        resp = await route(env.app, "/api/events")(request=request(env.app, "/api/events"), who=subject(env, env.sup))
        body = resp.body_iterator
        await anext(body)
        hub.publish("call.step", {"id": CALL})
        asyncio.get_running_loop().call_soon(released.set)
        frame = await anext(body)
        await body.aclose()
        await resp.background()
        return frame
    frame = asyncio.run(go())
    assert blocked == [] and frame.startswith("id: 1")


def test_a_first_call_view_writes_its_audit_row_off_the_loop(tmp_path, monkeypatch):
    env = calls_env(tmp_path)
    env.cs.start()
    env.cs.actions[CALL] = {"items": [], "truncated": False}
    write, released, blocked = off_loop(env.audit.write)
    monkeypatch.setattr(env.audit, "write", write)
    path = f"/api/calls/{CALL}/actions"

    async def go():
        asyncio.get_running_loop().call_soon(released.set)
        return await route(env.app, "/api/calls/{call_id}/actions")(call_id=CALL, request=request(env.app, path), who=subject(env, env.sup))
    assert asyncio.run(go())["call_id"] == CALL and blocked == []
    assert env.audit.rows[-1]["action"] == "calls.watch"


def test_two_first_views_at_once_write_one_audit_row(tmp_path, monkeypatch):
    env = calls_env(tmp_path)
    entered, gate, real = threading.Event(), threading.Event(), env.audit.write

    def held(*a, **k):  # the first view's row is still being written when the second view asks
        entered.set()
        gate.wait(5)
        return real(*a, **k)
    monkeypatch.setattr(env.audit, "write", held)
    watcher, path = Watcher(SimpleNamespace(client=None), env.app.state.hub), f"/api/calls/{CALL}/actions"
    before = len(env.audit.rows)

    async def go():
        who = subject(env, env.sup)
        first = asyncio.ensure_future(watcher.note(request(env.app, path), who, CALL))
        await asyncio.to_thread(entered.wait, 5)
        second = asyncio.ensure_future(watcher.note(request(env.app, path), who, CALL))
        for _ in range(5):  # the second view runs up to its own await: no I/O lies before it
            await asyncio.sleep(0)
        gate.set()
        await asyncio.gather(first, second)
    asyncio.run(go())
    assert [r["action"] for r in env.audit.rows[before:]] == ["calls.watch"]


def test_scrypt_runs_outside_the_write_transaction(tmp_path, monkeypatch):
    env = Env(tmp_path)
    users = env.app.state.ctx.users
    locked, real = [], users_mod.make_hash

    def make_hash(pw, salt=None):  # the db must be free to write while the slow hash runs
        c = sqlite3.connect(users.path, timeout=0, isolation_level=None)
        try:
            c.execute("BEGIN IMMEDIATE")
            c.execute("ROLLBACK")
        except sqlite3.OperationalError:
            locked.append(pw)
        finally:
            c.close()
        return real(pw, salt)
    monkeypatch.setattr(users_mod, "make_hash", make_hash)
    assert users.set_password("sam", NEW)
    u = users.create_invited("newbie", "agent")
    code, _ = users.invite(u.id, env.clock())
    assert users.activate("newbie", code, NEW, env.clock()) == "ok"
    assert locked == []

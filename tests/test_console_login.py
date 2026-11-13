"""Login, logout, /api/me, the guard, throttling, audit, cookie postures."""
import json
import logging
import os
import stat

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from synapse.console.app import create_app
from synapse.console.auth import require
from synapse.console.sessions import ABSOLUTE, IDLE
from synapse.console.users import Users

PW = "correct horse battery"


class Clock:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t


class Rows:
    def __init__(self):
        self.rows = []

    def write(self, actor, action, resource, outcome, call_id=None, detail=None):
        self.rows.append(dict(actor=actor, action=action, resource=resource, outcome=outcome, call_id=call_id, detail=detail))


def build(tmp_path, **kw):
    clock = kw.pop("clock", None) or Clock()
    audit = kw.pop("audit", None) or Rows()
    extra = APIRouter()

    @extra.get("/api/t/flows")
    def flows(_=Depends(require("flows.read"))):
        return {"ok": True}

    @extra.post("/api/t/publish")
    def publish(_=Depends(require("flows.publish"))):
        return {"ok": True}

    app = create_app(data_dir=tmp_path, clock=clock, audit=audit, routers=[extra], **kw)
    users = app.state.ctx.users
    audit_users = users
    users.add_user("alice", PW, "admin")
    users.add_user("sam", PW, "supervisor")
    users.add_user("ann", PW, "agent")
    return app, clock, audit, users


def client(app, https=True):
    return TestClient(app, base_url="https://testserver" if https else "http://testserver")


def login(c, name="alice", pw=PW):
    return c.post("/api/login", json={"username": name, "password": pw})


@pytest.fixture
def env(tmp_path):
    app, clock, audit, users = build(tmp_path)
    return client(app), clock, audit, users, app


def test_login_me_logout_cycle(env):
    c, _, audit, *_ = env
    r = login(c)
    assert r.status_code == 204 and r.content == b""
    me = c.get("/api/me").json()
    assert me["user"]["name"] == "alice" and me["user"]["role"] == "admin" and "flows.publish" in me["permissions"]
    assert set(me["user"]) == {"id", "name", "role"} and me["csrf"]
    assert c.post("/api/logout").status_code == 403  # csrf required
    assert c.post("/api/logout", headers={"X-CSRF-Token": me["csrf"]}).status_code == 204
    assert c.get("/api/me").status_code == 401
    assert [(r["action"], r["outcome"]) for r in audit.rows] == [("login", "success"), ("csrf", "denied"), ("logout", "success")]


def test_unknown_and_wrong_password_are_byte_identical(env):
    c, *_ = env
    a = login(c, "nobody", "whatever whatever")
    b = login(c, "alice", "whatever whatever")
    assert a.status_code == b.status_code == 401
    assert a.content == b.content and a.json()["error"]["code"] == "invalid_credentials"
    assert "set-cookie" not in a.headers
    env[3].disable("sam")
    e = login(c, "sam", PW)
    assert e.content == a.content


def test_unknown_user_takes_the_dummy_compare_path(env):
    c, _, _, users, _ = env
    n = users.compares
    login(c, "nobody", "whatever whatever")
    assert users.compares - n == 1


def test_guard_401_403_and_csrf(env):
    c, *_ , app = env
    assert c.get("/api/t/flows").status_code == 401
    assert c.get("/api/t/flows").json()["error"]["code"] == "unauthenticated"
    login(c, "sam")
    csrf = c.get("/api/me").json()["csrf"]
    assert c.get("/api/t/flows").status_code == 200  # GET needs no csrf
    r = c.post("/api/t/publish", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    r = c.post("/api/t/publish")
    assert r.status_code == 403 and r.json()["error"]["code"] == "csrf_invalid"
    r = c.post("/api/t/publish", headers={"X-CSRF-Token": csrf + "x"})
    assert r.json()["error"]["code"] == "csrf_invalid"


def test_denials_are_audited(env):
    c, _, audit, *_ = env
    login(c, "sam")
    csrf = c.get("/api/me").json()["csrf"]
    c.post("/api/t/publish", headers={"X-CSRF-Token": csrf})
    c.post("/api/t/publish")
    out = [(r["actor"], r["action"], r["outcome"]) for r in audit.rows[1:]]
    assert out == [("sam", "flows.publish", "denied"), ("sam", "csrf", "denied")]


def test_rotation_old_cookie_dead_after_login(env):
    c, *_ = env
    login(c)
    old = c.cookies.get("__Host-session")
    login(c, "sam")  # presents the old cookie
    new = c.cookies.get("__Host-session")
    assert old != new
    c2 = client(env[4])
    c2.cookies.set("__Host-session", old)
    assert c2.get("/api/me").status_code == 401
    assert c.get("/api/me").json()["user"]["name"] == "sam"


def test_idle_and_absolute_expiry(env):
    c, clock, *_ = env
    login(c)
    clock.t += IDLE + 1
    assert c.get("/api/me").status_code == 401
    login(c)
    t0 = clock.t
    while clock.t < t0 + ABSOLUTE - IDLE:
        clock.t += IDLE - 60
        assert c.get("/api/me").status_code == 200
    clock.t = t0 + ABSOLUTE + 1
    assert c.get("/api/me").status_code == 401


def test_disabling_a_user_ends_their_session(env):
    c, _, _, users, _ = env
    login(c, "sam")
    users.disable("sam")
    assert c.get("/api/me").status_code == 401


def test_cookie_flags_secure_posture(env):
    c, *_ = env
    h = login(c).headers["set-cookie"]
    assert h.startswith("__Host-session=")
    for f in ("HttpOnly", "SameSite=strict", "Secure", "Path=/"):
        assert f.lower() in h.lower()
    assert "domain" not in h.lower()


def test_cookie_flags_loopback_posture(tmp_path):
    app, *_ = build(tmp_path, insecure_loopback_cookies=True)
    c = client(app, https=False)
    h = login(c).headers["set-cookie"]
    assert h.startswith("session=") and "__Host" not in h and "secure" not in h.lower()
    assert "httponly" in h.lower() and "samesite=strict" in h.lower() and "path=/" in h.lower()
    assert c.get("/api/me").status_code == 200


def test_logout_cookie_cleared_and_session_dead(env):
    c, *_ = env
    login(c)
    csrf = c.get("/api/me").json()["csrf"]
    sid = c.cookies.get("__Host-session")
    r = c.post("/api/logout", headers={"X-CSRF-Token": csrf})
    assert "max-age=0" in r.headers["set-cookie"].lower()
    c.cookies.set("__Host-session", sid)
    assert c.get("/api/me").status_code == 401


def test_throttle_backoff_caps_and_recovers(env):
    c, clock, *_ = env
    for _ in range(3):
        assert login(c, "alice", "bad password here").status_code == 401
    assert login(c, "alice", "bad password here").status_code == 401  # 4th fails and starts the window
    r = login(c, PW)  # right password during backoff: still refused
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited"
    assert 1 <= int(r.headers["retry-after"]) <= 2
    clock.t += 3
    assert login(c).status_code == 204  # recovered
    # keep failing: the window grows but never passes 15 minutes
    for _ in range(40):
        clock.t += 1000
        login(c, "alice", "bad password here")
        login(c, "alice", "bad password here")
    clock.t += 0
    for _ in range(30):
        r = login(c, "alice", "bad password here")
        clock.t += int(r.headers.get("retry-after", 0)) + 1
    assert r.status_code in (401, 429)
    if r.status_code == 429:
        assert int(r.headers["retry-after"]) <= 900
    clock.t += 900
    assert login(c).status_code == 204


def test_unknown_usernames_are_throttled_too_and_by_source(env):
    c, clock, *_ = env
    for _ in range(4):
        login(c, "ghost", "bad password here")
    r = login(c, "ghost", "bad password here")
    assert r.status_code == 429  # same path as a real user
    for i in range(8):  # many different names from one source
        login(c, f"n{i}", "bad password here")
    assert login(c, "alice", PW).status_code == 429  # the source is slowed
    clock.t += 901
    assert login(c, "alice", PW).status_code == 204


def test_throttle_state_survives_a_restart(tmp_path):
    app, clock, audit, users = build(tmp_path)
    c = client(app)
    for _ in range(4):
        login(c, "alice", "bad password here")
    app2 = create_app(data_dir=tmp_path, clock=clock, audit=audit)
    assert login(client(app2), "alice", PW).status_code == 429


def test_second_factor_hook_blocks_the_session(tmp_path):
    class Stub:
        def required(self, user):
            return user.name == "alice"

    app, *_ = build(tmp_path, second_factor=Stub())
    c = client(app)
    r = login(c)
    assert r.status_code == 200 and r.json() == {"second_factor": "totp"}
    assert "set-cookie" not in r.headers and c.get("/api/me").status_code == 401
    assert login(c, "sam").status_code == 204


def test_audit_rows_and_no_secrets(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    app, clock, audit, users = build(tmp_path)
    c = client(app)
    bad = "hunter2 hunter2 hunter2"
    r = login(c, "Mallory", bad)
    login(c)
    blob = json.dumps(audit.rows) + caplog.text + r.text
    assert bad not in blob and PW not in blob and "mallory" not in blob.lower()
    fail = audit.rows[0]
    assert (fail["action"], fail["outcome"]) == ("login", "failure")
    assert fail["actor"].startswith("sha256:") and len(fail["actor"]) == len("sha256:") + 12
    assert "source" in fail["detail"]


def test_default_audit_file_jsonl_mode_and_sorted(tmp_path):
    app = create_app(data_dir=tmp_path, clock=Clock())
    app.state.ctx.users.add_user("alice", PW, "admin")
    c = client(app)
    login(c, "alice", "bad password here")
    login(c)
    f = tmp_path / "audit.jsonl"
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    lines = f.read_text().splitlines()
    assert len(lines) == 2
    for ln in lines:
        d = json.loads(ln)
        assert ln == json.dumps(d, sort_keys=True, separators=(",", ":"))
        assert d["ts"].endswith("Z") and "password" not in ln
    assert PW not in f.read_text()


def test_login_body_shape_and_headers(env):
    c, *_ = env
    r = c.post("/api/login", json={"username": "a"})
    assert r.status_code == 422
    assert c.get("/api/me").headers["cache-control"] == "no-store"


def test_openapi_lists_session_routes():
    from synapse.console import __main__ as cli
    import json as j
    text = j.loads(__import__("pathlib").Path(cli.OPENAPI_PATH).read_text())
    assert {"/api/login", "/api/logout", "/api/me"} <= set(text["paths"])

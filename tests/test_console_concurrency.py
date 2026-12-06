"""Races between requests: each test forces one interleaving with an injected hook, never with sleeps."""
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Env
from synapse.console import users as users_mod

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

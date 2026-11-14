"""Forced change and POST /api/me/password."""
import json
import logging

import pytest

from console_fixtures import ORIGIN, PW, Clock, Rows
from test_console_users_api import W, err

NEW = "my fresh passphrase 42"


def flagged(tmp_path):
    w = W(tmp_path)
    w.users.add_user("fred", PW, "agent", must_change=True)
    return w, w.session("fred")


def change(c, cur=PW, new=NEW, **kw):
    return c.post("/api/me/password", json={"current": cur, "new": new}, headers=kw.pop("headers", c.h), **kw)


def test_flagged_user_can_read_me_logout_and_change_only(tmp_path):
    w, c = flagged(tmp_path)
    me = c.get("/api/me").json()
    assert me["must_change_password"] is True
    for url in ("/api/calls", "/api/events", "/api/users"):
        r = c.get(url)
        assert r.status_code == 403 and err(r) == "password_change_required", url
    r = change(c)
    assert r.status_code == 204
    assert c.get("/api/calls").status_code != 403  # usable after the change


def test_success_rotates_the_session_ends_others_and_kills_the_old_password(tmp_path):
    w, c = flagged(tmp_path)
    other = w.session("fred")
    before = c.cookies.get("__Host-session")
    dev = c.cookies.get("syn_dev")
    r = change(c)
    assert r.status_code == 204
    assert c.cookies.get("__Host-session") != before and c.cookies.get("syn_dev") == dev
    assert c.get("/api/me").json()["must_change_password"] is False
    assert other.get("/api/me").status_code == 401
    old = w.client()
    old.cookies.set("__Host-session", before)
    assert old.get("/api/me").status_code == 401  # the old session id is dead
    assert w.client().post("/api/login", json={"username": "fred", "password": PW}).status_code == 401
    assert w.client().post("/api/login", json={"username": "fred", "password": NEW}).status_code == 204
    assert any(x["reason"] == "password_changed" and x["actor"] == w.users.get(w.users.find("fred")).staff_id for x in w.audit.rows)


def test_wrong_current_is_the_login_failure_body_and_counts(tmp_path):
    w, c = flagged(tmp_path)
    bad = w.client().post("/api/login", json={"username": "fred", "password": "nope nope nope"})
    r = change(c, cur="nope nope nope")
    a, b = r.json(), bad.json()
    a["error"].pop("ref"); b["error"].pop("ref")
    assert r.status_code == 401 and a == b
    for _ in range(4):
        change(c, cur="nope nope nope")
    r = change(c, cur=PW)
    assert r.status_code == 429  # locked like login, even with the right password


@pytest.mark.parametrize("new,reasons", [("short", ["length", "too_few_distinct"]), ("fred plus other words", ["contains_username"]),
                                         ("aaaaaaaaaaaaaaaaaaaa", ["too_few_distinct"]), (PW, ["same_as_current"]),
                                         ("x" * 300, ["length", "too_few_distinct"])])
def test_weak_new_password(tmp_path, new, reasons):
    w, c = flagged(tmp_path)
    r = change(c, new=new)
    assert r.status_code == 400 and err(r) == "weak_password" and r.json()["error"]["details"]["reasons"] == reasons
    assert c.get("/api/me").json()["must_change_password"] is True  # nothing changed


@pytest.mark.parametrize("body", [{}, {"current": 1, "new": 2}, {"current": PW, "new": NEW, "x": 1}, [], None])
def test_hostile_bodies(tmp_path, body):
    w, c = flagged(tmp_path)
    r = c.post("/api/me/password", json=body, headers=c.h)
    assert r.status_code in (400, 422)
    r = c.post("/api/me/password", content=b"x" * 5000, headers={**c.h, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_needs_session_and_csrf(tmp_path):
    w, c = flagged(tmp_path)
    assert w.client().post("/api/me/password", json={"current": PW, "new": NEW}).status_code == 401
    assert err(c.post("/api/me/password", json={"current": PW, "new": NEW})) == "csrf_invalid"


def test_passwords_never_in_logs_or_audit(tmp_path, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    w, c = flagged(tmp_path)
    change(c, cur="wrong wrong wrong")
    change(c, new="short")
    change(c)
    out = capsys.readouterr()
    blob = out.out + out.err + caplog.text + json.dumps(w.audit.rows)
    for s in (PW, NEW, "wrong wrong wrong", NEW[:8]):
        assert s not in blob


def test_audit_failure_changes_nothing(tmp_path):
    w, c = flagged(tmp_path)
    w.audit.fail = True
    r = change(c)
    assert r.status_code == 503 and err(r) == "audit_unavailable"
    w.audit.fail = False
    assert w.client().post("/api/login", json={"username": "fred", "password": PW}).status_code == 204

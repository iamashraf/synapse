"""Login, logout, /api/me, the guard, lockout, hardening, audit, cookie postures."""
import json
import logging
import os
import sqlite3
import stat

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from synapse.console.app import create_app
from synapse.console.audit import REASONS
from synapse.console.auth import require
from synapse.console.sessions import ABSOLUTE, IDLE

PW = "correct horse battery"
BAD = "bad password here"
HOST = "console.localhost:8900"
ORIGIN = "https://" + HOST


class Clock:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t


class Rows:
    def __init__(self):
        self.rows = []
        self.fail = False

    def write(self, actor, action, resource, outcome, call_id=None, reason=None, role=None):
        if self.fail:
            raise OSError("disk full")
        if reason is not None and reason not in REASONS:  # the real JsonlAudit refuses these too
            raise ValueError("reason must be one of the closed codes")
        self.rows.append(dict(actor=actor, action=action, resource=resource, outcome=outcome, call_id=call_id, reason=reason))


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
    users.add_user("alice", PW, "admin")
    users.add_user("sam", PW, "supervisor")
    users.add_user("ann", PW, "agent")
    return app, clock, audit, users


def client(app, https=True, headers=None):
    base = ORIGIN if https else "http://localhost:8900"
    h = {"Origin": base}
    h.update(headers or {})
    return TestClient(app, base_url=base, headers=h)


def same(r):
    """The body without its per-response ref."""
    body = r.json()
    body["error"].pop("ref")
    return body


def login(c, name="alice", pw=PW, **kw):
    return c.post("/api/login", json={"username": name, "password": pw}, **kw)


@pytest.fixture
def env(tmp_path):
    app, clock, audit, users = build(tmp_path)
    return client(app), clock, audit, users, app


def test_login_me_logout_cycle(env):
    c, _, audit, users, _ = env
    r = login(c)
    assert r.status_code == 204 and r.content == b""
    me = c.get("/api/me").json()
    assert me["user"]["name"] == "alice" and me["user"]["role"] == "admin" and "flows.publish" in me["permissions"]
    assert set(me["user"]) == {"id", "staff_id", "name", "role", "roles"} and me["csrf"]
    assert isinstance(me["user"]["id"], str) and me["user"]["id"].isdigit()  # a string on the wire
    assert c.post("/api/logout").status_code == 403  # csrf required
    assert c.post("/api/logout", headers={"X-CSRF-Token": me["csrf"]}).status_code == 204
    assert c.get("/api/me").status_code == 401
    uid = int(me["user"]["id"])  # audit actors stay internal ints
    assert [(r["actor"], r["action"], r["outcome"], r["reason"]) for r in audit.rows] == [
        (uid, "login", "success", "ok"), (uid, "csrf", "denied", "csrf_invalid"), (uid, "logout", "success", "ok")]


NAV = {
    "admin": ["agents", "audit", "builder", "documents", "flows", "lines", "overview", "policies", "privacy", "prompts", "settings", "simulator", "tools", "users", "workflows"],  # v1.6b: no calls view for an admin
    "supervisor": ["alerts", "answers", "approvals", "audit", "calls", "cost", "customers", "desk", "flows", "health", "lines", "mycalls", "prompts", "quality", "queue", "settings", "team", "users", "workflows"],  # no simulator: a test call is a real call, only flow drafters place one. desk: a take-over. mycalls: their own handled calls. settings: Call routing (routing.mode)
    "agent": ["approvals", "desk", "mycalls"],
}


@pytest.mark.parametrize("name,role", [("alice", "admin"), ("sam", "supervisor"), ("ann", "agent")])
def test_me_carries_nav_decided_by_role_and_live_updates(env, name, role):
    c, *_ = env
    login(c, name)
    me = c.get("/api/me").json()
    assert sorted(i["id"] for i in me["nav"]) == sorted(NAV[role]) and me["live_updates"] is True
    for i in me["nav"]:
        assert set(i) == {"id", "label", "group", "path", "icon"} and i["path"] == {"calls": "/wall", "mycalls": "/desk/calls", "answers": "/knowledge/answers", "documents": "/knowledge/documents", "customers": "/customers/locks", "privacy": "/admin/privacy"}.get(i["id"], "/" + i["id"])
    assert [i["label"] for i in me["nav"] if i["id"] == "calls"] in ([], ["Live wall"])


def test_unknown_and_wrong_password_are_byte_identical(env):
    c, *_ = env
    a = login(c, "nobody", "whatever whatever")
    b = login(c, "alice", "whatever whatever")
    assert a.status_code == b.status_code == 401
    assert same(a) == same(b) and a.json()["error"]["code"] == "invalid_credentials"
    assert "set-cookie" not in a.headers
    env[3].disable("sam")
    assert same(login(c, "sam", PW)) == same(a)


def test_unknown_user_takes_the_dummy_compare_path(env):
    c, _, _, users, _ = env
    n = users.compares
    login(c, "nobody", "whatever whatever")
    assert users.compares - n == 1


def test_guard_401_403_and_csrf(env):
    c, *_ = env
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


def test_denials_are_audited_with_a_closed_reason(env):
    c, _, audit, users, _ = env
    login(c, "sam")
    csrf = c.get("/api/me").json()["csrf"]
    c.post("/api/t/publish", headers={"X-CSRF-Token": csrf})
    c.post("/api/t/publish")
    sam = users.verify("sam", PW).id
    assert [(r["actor"], r["action"], r["outcome"], r["reason"]) for r in audit.rows[1:]] == [
        (sam, "flows.publish", "denied", "denied"), (sam, "csrf", "denied", "csrf_invalid")]


def test_rotation_old_cookie_dead_after_login(env):
    c, *_ , app = env
    login(c)
    old = c.cookies.get("__Host-session")
    login(c, "sam")  # presents the old cookie
    new = c.cookies.get("__Host-session")
    assert old != new
    c2 = client(app)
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


def test_every_request_rechecks_the_user_is_active(env):
    c, _, _, users, _ = env
    login(c, "sam")
    users.raw("UPDATE users SET disabled=1 WHERE name='sam'")  # the session row is still there
    assert c.get("/api/me").status_code == 401 and c.get("/api/t/flows").status_code == 401


def test_sixth_login_ends_the_oldest_session(env):
    _, _, _, _, app = env
    jars = []
    for _ in range(6):
        c = client(app)
        assert login(c).status_code == 204
        jars.append(c)
    assert jars[0].get("/api/me").status_code == 401
    assert all(c.get("/api/me").status_code == 200 for c in jars[1:])


def test_cookie_flags_secure_posture(env):
    c, *_ = env
    r = login(c)
    h = r.headers["set-cookie"]
    assert h.startswith("__Host-session=")
    for f in ("HttpOnly", "SameSite=strict", "Secure", "Path=/"):
        assert f.lower() in h.lower()
    assert "domain" not in h.lower()
    dev = [v for k, v in r.headers.multi_items() if k == "set-cookie" and v.startswith("syn_dev=")][0].lower()
    for f in ("httponly", "samesite=strict", "secure", "path=/", f"max-age={90 * 86400}"):
        assert f in dev


def test_cookie_flags_loopback_posture(tmp_path):
    app, *_ = build(tmp_path, insecure_loopback_cookies=True)
    c = client(app, https=False)
    r = login(c)
    for h in (v.lower() for k, v in r.headers.multi_items() if k == "set-cookie"):
        assert "secure" not in h and "httponly" in h and "samesite=strict" in h and "path=/" in h
    assert r.headers["set-cookie"].startswith("session=") and "__Host" not in r.headers["set-cookie"]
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


# lockout --------------------------------------------------------------
def fails(c, n, name="alice"):
    return [login(c, name, BAD).status_code for _ in range(n)]


def test_five_failures_lock_for_900_seconds_and_a_locked_attempt_does_not_extend(env):
    c, clock, *_ = env
    assert fails(c, 5) == [401] * 5  # the fifth is still a 401: it starts the lock
    r = login(c, "alice", PW)  # right password while locked: refused
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limited" and r.headers["retry-after"] == "900"
    clock.t += 600
    for _ in range(3):  # locked attempts are not counted and do not extend the lock
        assert login(c, "alice", BAD).status_code == 429
    assert login(c, "alice", PW).headers["retry-after"] == "300"
    clock.t += 301
    assert login(c).status_code == 204


def test_failures_outside_the_window_do_not_add_up(env):
    c, clock, *_ = env
    fails(c, 4)
    clock.t += 901
    assert fails(c, 4) == [401] * 4
    assert login(c).status_code == 204


def test_unknown_names_lock_with_the_same_answer(env):
    c, *_ = env
    fails(c, 5, "ghost")
    ghost = login(c, "ghost", BAD)
    fails(c, 5, "alice")
    real = login(c, "alice", BAD)
    assert ghost.status_code == real.status_code == 429
    assert same(ghost) == same(real) and ghost.headers["retry-after"] == real.headers["retry-after"]


def test_no_source_address_counting(env):
    c, *_ = env
    for i in range(8):  # many names from one address: nobody is locked
        login(c, f"n{i}", BAD)
    assert login(c, "alice", PW).status_code == 204


def test_a_stranger_cannot_lock_out_a_browser_that_signed_in_before(env):
    c1, clock, _, _, app = env
    assert login(c1).status_code == 204  # sets syn_dev on this browser
    assert "syn_dev" in c1.cookies
    stranger = client(app)
    fails(stranger, 5)
    assert login(stranger, "alice", PW).status_code == 429  # the anonymous bucket is locked
    assert login(c1).status_code == 204  # the known browser is not


def test_failures_with_a_known_device_count_in_that_devices_bucket(env):
    c1, clock, _, _, app = env
    login(c1)
    fails(c1, 5)
    assert login(c1, "alice", PW).status_code == 429
    assert login(client(app), "alice", PW).status_code == 204  # another device is unaffected
    clock.t += 901
    assert login(c1).status_code == 204


def test_another_users_device_cookie_counts_as_anonymous(env):
    c1, _, _, _, app = env
    login(c1, "alice")
    fails(c1, 5, "sam")  # alice's device, sam's name: anon bucket for sam
    assert login(client(app), "sam", PW).status_code == 429
    assert login(c1, "alice").status_code == 204


def test_device_cookie_stores_only_its_hash(env):
    c, _, _, users, _ = env
    login(c)
    tok = c.cookies["syn_dev"]
    assert tok not in json.dumps(users.raw("SELECT * FROM devices"))


def test_unlock_clears_every_bucket(env):
    c1, _, _, users, app = env
    login(c1)
    fails(c1, 5)
    fails(client(app), 5)
    app.state.ctx.throttle.unlock(users.find("alice"))
    assert login(c1).status_code == 204 and login(client(app)).status_code == 204


def test_unlock_also_clears_the_activation_bucket(env):
    _, _, _, users, app = env
    t, uid = app.state.ctx.throttle, users.find("alice")
    for _ in range(5):
        t.fail("inv:" + str(uid), "anon")
    assert t.retry_after("inv:" + str(uid), "anon") > 0
    t.unlock(uid)
    assert t.retry_after("inv:" + str(uid), "anon") == 0


def test_lockout_state_survives_a_restart(tmp_path):
    app, clock, audit, users = build(tmp_path)
    fails(client(app), 5)
    app2 = create_app(data_dir=tmp_path, clock=clock, audit=audit)
    assert login(client(app2), "alice", PW).status_code == 429


# hardening before scrypt ---------------------------------------------
@pytest.mark.parametrize("kw", [
    dict(headers={"Origin": "https://evil.example"}),
    dict(headers={"Origin": ORIGIN + "/"}),
    dict(headers={"Origin": "http://" + HOST}),
    dict(headers={"Origin": "null"}),
    dict(headers={"Sec-Fetch-Site": "cross-site"}),
    dict(headers={"Sec-Fetch-Site": "same-site"}),
])
def test_cross_site_login_is_refused_before_any_scrypt(env, kw):
    c, _, _, users, _ = env
    n = users.compares
    r = c.post("/api/login", json={"username": "alice", "password": PW}, **kw)
    assert r.status_code == 403 and users.compares == n and "set-cookie" not in r.headers


def test_login_without_origin_is_refused(env):
    _, _, _, users, app = env
    c = TestClient(app, base_url=ORIGIN)
    assert login(c).status_code == 403 and users.compares == 0


def test_sec_fetch_site_same_origin_is_fine(env):
    c, *_ = env
    assert login(c, headers={"Sec-Fetch-Site": "same-origin"}).status_code == 204


def test_content_type_must_be_json(env):
    c, _, _, users, _ = env
    body = json.dumps({"username": "alice", "password": PW})
    for ct in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
        r = c.post("/api/login", content=body, headers={"Content-Type": ct})
        assert r.status_code == 400
    assert users.compares == 0


def test_body_over_one_kib_and_extra_fields_are_refused(env):
    c, _, _, users, _ = env
    r = c.post("/api/login", json={"username": "alice", "password": "p" * 1100})
    assert r.status_code == 413
    r = c.post("/api/login", json={"username": "alice", "password": PW, "extra": 1})
    assert r.status_code == 422 and "extra" not in r.text
    for body in (b"not json", b"[1]", b'{"username": 1, "password": 2}', b""):
        assert c.post("/api/login", content=body, headers={"Content-Type": "application/json"}).status_code == 422
    assert users.compares == 0


def test_login_body_shape(env):
    c, *_ = env
    assert c.post("/api/login", json={"username": "a"}).status_code == 422
    assert c.get("/api/me").headers["cache-control"] == "no-store"


def test_at_most_four_concurrent_scrypt_verifications(env):
    c, _, _, users, app = env
    slots = app.state.ctx.slots
    held = [slots.acquire(blocking=False) for _ in range(4)]
    assert all(held)
    n = users.compares
    r = login(c)
    assert r.status_code == 429 and r.headers["retry-after"] == "5" and users.compares == n
    assert "set-cookie" not in r.headers
    slots.release()
    assert login(c).status_code == 204
    for _ in range(3):
        slots.release()
    assert slots.acquire(blocking=False)  # the slot taken by the finished login was given back


def test_a_gate_refusal_is_not_counted_as_a_failure(env):
    c, _, _, _, app = env
    slots = app.state.ctx.slots
    for _ in range(4):
        slots.acquire(blocking=False)
    for _ in range(6):
        assert login(c, "alice", BAD).headers["retry-after"] == "5"
    for _ in range(4):
        slots.release()
    assert login(c).status_code == 204


# audit ---------------------------------------------------------------
def test_failure_rows_carry_the_user_id_or_null_never_the_name_or_address(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    app, clock, audit, users = build(tmp_path)
    c = client(app)
    bad = "hunter2 hunter2 hunter2"
    r1 = login(c, "Mallory", bad)
    r2 = login(c, "alice", bad)
    login(c)
    blob = json.dumps(audit.rows) + caplog.text + r1.text + r2.text
    assert bad not in blob and PW not in blob and "mallory" not in blob.lower() and "testclient" not in blob
    unknown, known = audit.rows[0], audit.rows[1]
    assert unknown["actor"] is None and known["actor"] == users.find("alice")
    for row in (unknown, known):
        assert (row["action"], row["outcome"], row["reason"]) == ("login", "failure", "sign_in_failed")
        assert set(row) == {"actor", "action", "resource", "outcome", "call_id", "reason"}  # no free text field
    assert all(r["reason"] in REASONS for r in audit.rows)


def test_locked_attempts_are_audited_as_locked(env):
    c, _, audit, *_ = env
    fails(c, 5)
    login(c)
    assert (audit.rows[-1]["outcome"], audit.rows[-1]["reason"]) == ("denied", "locked")


def test_reason_is_a_closed_set():
    assert set(REASONS) == {"sign_in_failed", "rate_limit", "locked", "sha_mismatch", "stale_base", "invalid_flow",
                            "publish_refused", "stale_binding", "bind_refused", "number_taken", "denied", "csrf_invalid", "upstream_down", "flows_busy", "ok", "live_view",
                            "user_created", "user_disabled", "user_enabled", "password_reset", "password_changed",
                            "bootstrap_created", "last_superuser", "role_denied", "invite_created", "invite_used",
                            "invite_refused", "roles_changed", "team_created", "team_assigned", "change_failed",
                            "demo_posture", "citation_mandatory", "sampling_unsupported",
                            "egress_refused", "transition_refused", "ground_pass", "ground_fail", "tool_ok", "tool_inactive",
                            "tool_state_unreadable", "tool_bad_params", "tool_failed", "tool_tier", "tool_cap", "tool_denied",
                            "tool_config_invalid", "tool_bad_shape", "tool_breaker_open", "tool_gate_unavailable", "tool_no_flow", "tool_not_in_step", "tool_unavailable", "output_filtered", "first_token_deadline", "model_failed", "forgotten", "partial_memory", "partial_voiceprint", "refused", "call_state_unavailable",
                            "ingested", "approved", "rejected", "outcome unknown", "write failed", "invalid name", "unsupported type",
                            "transferred", "unlocked", "was_not_locked",  # emitted by agent_api (transfer) and customers_api (unlock)
                            "withdrawn", "in use", "rollback failed", "reviewed", "superseded",  # emitted by documents_api (withdraw, edition) and answers_api (review)
                            "too large", "too many pages", "archive too large", "encrypted", "corrupt", "invalid document", "already exists", "not found",
                            "own_call_unlock", "own_call_score",  # separation of duties refusals
                            "context_budget", "context_overflow", "context_limit", "summary_failed", "summary_withheld",  # workers/compaction.py
                            "engine_direct", "engine_langgraph", "graph_mismatch", "graph_failed",  # workers/flow_*.py
                     "200", "201", "202", "400", "401", "403", "404", "409", "412", "413", "415", "422", "428", "429", "500", "502", "503"}


def test_default_audit_file_jsonl_mode_sorted_and_rejects_free_text(tmp_path):
    app = create_app(data_dir=tmp_path, clock=Clock())
    app.state.ctx.users.add_user("alice", PW, "admin")
    c = client(app)
    login(c, "alice", BAD)
    login(c)
    f = tmp_path / "audit.jsonl"
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    lines = f.read_text().splitlines()
    assert len(lines) == 2
    for ln in lines:
        d = json.loads(ln)
        assert ln == json.dumps(d, sort_keys=True, separators=(",", ":"))
        assert d["ts"].endswith("Z") and "detail" not in d and d["reason"] in REASONS
    assert PW not in f.read_text() and BAD not in f.read_text()
    with pytest.raises(ValueError):
        app.state.ctx.audit.write(1, "login", "session", "failure", reason="some free text")


def test_audit_failure_makes_login_503_and_creates_no_session(env):
    c, _, audit, *_ = env
    audit.fail = True
    r = login(c)
    assert r.status_code == 503 and r.json()["error"]["code"] == "audit_unavailable"
    assert "set-cookie" not in r.headers and not c.cookies
    audit.fail = False
    assert c.get("/api/me").status_code == 401
    audit.fail = True
    assert login(c, "alice", BAD).status_code == 503  # the failure path fails closed too
    audit.fail = False
    assert login(c).status_code == 204  # and recovers


def test_audit_failure_leaves_no_live_session_row(env):
    c, _, audit, _, app = env
    audit.fail = True
    login(c)
    path = app.state.ctx.users.path
    assert sqlite3.connect(path).execute("SELECT count(*) FROM sessions").fetchone() == (0,)


# fixed text ------------------------------------------------------------
def test_error_text_is_constant_and_never_echoes_input(env):
    c, _, _, _, app = env
    evil = "<script>EVIL-Name</script>"
    seen = {}
    seen["401"] = login(c, evil, BAD)
    seen["401b"] = login(c, "alice", BAD)
    assert same(seen["401"]) == same(seen["401b"])
    fails(c, 5)
    seen["429"] = login(c, evil, BAD)
    login(client(app), "sam")
    c2 = client(app)
    login(c2, "sam")
    seen["403"] = c2.post("/api/t/publish", headers={"X-CSRF-Token": evil})
    seen["403f"] = c2.post("/api/t/publish", headers={"X-CSRF-Token": c2.get("/api/me").json()["csrf"]})
    seen["403o"] = c.post("/api/login", json={"username": evil, "password": BAD}, headers={"Origin": "https://" + evil})
    for k, r in seen.items():
        assert "EVIL" not in r.text and "evil" not in r.text.lower(), k
    assert len({seen[k].json()["error"]["message"] for k in ("403", "403o")}) == 2  # fixed, per-case strings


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


def test_openapi_lists_session_routes():
    from synapse.console import __main__ as cli
    text = json.loads(__import__("pathlib").Path(cli.OPENAPI_PATH).read_text())
    assert {"/api/login", "/api/logout", "/api/me"} <= set(text["paths"])


@pytest.mark.parametrize("dev", [True, False])
def test_public_origin_may_sign_in_and_lookalikes_may_not(tmp_path, dev):
    public = "https://console.localhost:8943"
    app = build(tmp_path, insecure_loopback_cookies=dev, public_origins=public)[0]
    c = TestClient(app, base_url=public)
    body = {"username": "sam", "password": PW}
    for origin in ("http://console.localhost:8943", "https://console.localhost:8944", "https://console.localhost.evil.example:8943",
                   "https://evil.example:8943", "https://console.localhost"):
        assert c.post("/api/login", json=body, headers={"Origin": origin}).status_code == 403, origin
    assert c.post("/api/login", json=body, headers={"Origin": public, "Sec-Fetch-Site": "same-site"}).status_code == 403
    r = c.post("/api/login", json=body, headers={"Origin": public})
    assert r.status_code == 204
    assert ("Secure" in r.headers["set-cookie"]) is (not dev)  # the cookie posture does not follow the public origin
    # one process serves both listeners: the plain one accepts the https origin too, and keeps its own
    plain = ("http://" if dev else "https://") + HOST
    for origin in (public, plain):
        assert TestClient(app, base_url=plain).post("/api/login", json=body, headers={"Origin": origin}).status_code == 204, origin

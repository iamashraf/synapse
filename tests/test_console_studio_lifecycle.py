"""/api/studio/<tail>: the console's lifecycle proxy to the studio, and the password step-up.

Most tests run against a fake studio (httpx MockTransport) that records what the gateway sent. The last one mounts the real
studio app (GatewayStaff behind the mTLS peer layer) and drives one guardrail from draft to live as one admin."""
import hashlib
import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Clock, Rows
from synapse.console import studio_api
from synapse.console.app import create_app
from synapse.studio import routes as R
from synapse.studio.activeset import builtin_activeset
from synapse.studio.api import staff
from synapse.studio.audit import StudioAudit
from synapse.studio.blocks.common import NAME
from synapse.studio.ops import Studio
from synapse.studio.service import make_validators
from synapse.studio.store import KINDS, Store
from test_studio_api_foundation import Chain, Peer
from test_studio_api_lifecycle import GUARD
from registry_fixture import _tightened_risk_table  # noqa: F401 (autouse fixture)
from seeded import activeset as seeded_activeset


SHA = hashlib.sha256(b"v001").hexdigest()
ISO = "2026-11-28T10:00:00.123456+00:00"
CARD = "4111 1111 1111 1111"
A = "/api/studio"
G = f"{A}/blocks/guardrail/g_one"

ROUTES = [
    ("GET", f"{A}/blocks", None, "studio.read"),
    ("GET", G, None, "studio.read"),
    ("GET", f"{G}/schema", None, "studio.read"),
    ("GET", f"{G}/draft", None, "studio.read"),
    ("PUT", f"{G}/draft", {"body": {}}, "studio.build"),
    ("DELETE", f"{G}/draft", None, "studio.build"),
    ("POST", f"{G}/draft/test", None, "studio.build"),
    ("POST", f"{G}/publish", None, "studio.build"),
    ("GET", f"{G}/versions", None, "studio.read"),
    ("GET", f"{G}/versions/v001", None, "studio.read"),
    ("GET", f"{G}/diff", None, "studio.read"),
    ("POST", f"{G}/versions/v001/gate", {"confirm": True}, "studio.build"),
    ("GET", f"{G}/versions/v001/gate", None, "studio.read"),
    ("POST", f"{G}/versions/v001/promote/test", None, "studio.build"),
    ("POST", f"{G}/versions/v001/promote/canary", {"share": 10}, "studio.promote"),
    ("POST", f"{G}/versions/v001/promote/live", None, "studio.promote"),
    ("POST", f"{G}/versions/v001/approve", None, "studio.promote"),
    ("POST", f"{G}/versions/v001/reject", {"reason_code": "wording"}, "studio.disable"),
    ("POST", f"{G}/rollback", {"to": "v001"}, "studio.promote"),
    ("POST", f"{G}/versions/v001/retire", {"reason_code": "manual"}, "studio.promote"),
    ("POST", f"{G}/versions/v001/disable", {"reason_code": "manual"}, "studio.disable"),
    ("GET", f"{A}/blocks/agent/a_one/impact", None, "studio.read"),
    ("POST", f"{A}/blocks/agent/a_one/impact-seen?version=v001", None, "studio.build"),
    ("GET", f"{G}/history", None, "studio.read"),
    ("GET", f"{A}/kill-switch", None, "studio.read"),
    ("PUT", f"{A}/kill-switch", {"on": True, "reason_code": "incident"}, "studio.promote"),
]
HOLDERS = {"studio.read": {"admin", "supervisor", "flow_designer", "superuser"}, "studio.build": {"admin", "flow_designer"},
           "studio.promote": {"admin", "flow_designer"}, "studio.disable": {"admin", "supervisor", "flow_designer"}}
USERS = {"alice": "admin", "sam": "supervisor", "ann": "agent", "sue": "superuser", "dee": "flow_designer"}
STACKED = ("supervisor", "flow_designer")


class Fake:
    """The studio: answers `reply` (status, json, headers) and records each request."""

    def __init__(self):
        self.seen: list[httpx.Request] = []
        self.reply = (200, {"ok": True}, {})

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        status, body, headers = self.reply
        return httpx.Response(status, json=body, headers=headers)


class Env:
    def __init__(self, tmp_path, client=None):
        self.fake, self.clock, self.audit = Fake(), Clock(), Rows()
        self.clock.t = 1_700_000_000.0
        client = client or httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(self.fake))
        self.app = create_app(data_dir=tmp_path / "console", clock=self.clock, audit=self.audit, studio=client)
        for name, role in USERS.items():
            self.app.state.ctx.users.add_user(name, PW, role)
        self.app.state.ctx.users.add_user("dana", PW, "", roles=STACKED)
        self.ctx = self.app.state.ctx

    def login(self, name):
        c = TestClient(self.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
        assert c.post("/api/login", json={"username": name, "password": PW}).status_code == 204
        c.h = {"X-CSRF-Token": c.get("/api/me").json()["csrf"]}
        return c

    def send(self, c, method, path, body=None, headers=None):
        return c.request(method, path, headers={**c.h, **(headers or {})}, json=body)

    def staff_header(self):
        return self.fake.seen[-1].headers["x-synapse-staff"]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def alice(env):
    return env.login("alice")


def err(r, status, code):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert e["code"] == code and set(e) >= {"code", "message", "ref"}
    return e



def test_the_console_routes_mirror_the_studio_lifecycle_rows_one_to_one():
    console = {(m, "/internal/studio/v1" + p) for m, p, _, _ in studio_api.LIFECYCLE}
    console.add(("GET", "/internal/studio/v1/blocks/{kind}/{name}/versions/{v}/gate/events"))  # the event feed: relayed by feed_relay, not a LIFECYCLE row
    studio = {(r.method, r.path) for r in R.ROUTES if r.handler.startswith("lc_")}
    assert console == studio and len(ROUTES) == len(studio) - 1 == 26


def test_the_console_checks_names_and_kinds_as_the_studio_does():
    assert studio_api.KINDS == KINDS and studio_api.NAME.pattern == NAME.pattern


def test_each_role_holds_the_studio_actions_the_owner_decided():
    from synapse.console.routes_table import ROLE_PERMISSIONS as P
    held = {role: {a for a in P[role] if a.startswith("studio.") and a != "studio.chat"} for role in P}
    assert held == {"admin": {"studio.read", "studio.build", "studio.promote", "studio.disable", "studio.stepup"},
                    "supervisor": {"studio.read", "studio.disable", "studio.stepup"}, "agent": set(), "superuser": {"studio.read"},
                    "flow_designer": {"studio.read", "studio.build", "studio.promote", "studio.disable", "studio.stepup"}}


def test_workflows_is_in_the_nav_of_who_may_read_the_studio():
    from synapse.console.authz import nav
    for roles, shown in ((["admin"], True), (["supervisor"], True), (["agent"], False), (["superuser"], True),
                         (["flow_designer"], True)):
        got = [n for n in nav(roles) if n["id"] == "workflows"]
        assert bool(got) == shown, roles
        assert not got or (got[0]["path"], got[0]["group"]) == ("/workflows", "Set up")



@pytest.mark.parametrize("method,path,body,action", ROUTES, ids=[f"{m} {p}" for m, p, _, _ in ROUTES])
def test_signed_out_is_401_and_the_studio_is_not_asked(env, method, path, body, action):
    c = TestClient(env.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    assert c.request(method, path, json=body).status_code == 401
    assert env.fake.seen == []


ROLE_CASES = [(m, p, b, a, u) for m, p, b, a in ROUTES for u in USERS]


@pytest.mark.parametrize("method,path,body,action,user", ROLE_CASES, ids=[f"{m} {p} {u}" for m, p, _, _, u in ROLE_CASES])
def test_each_role_gets_only_what_it_holds(env, method, path, body, action, user):
    c = env.login(user)
    r = env.send(c, method, path, body)
    if USERS[user] in HOLDERS[action]:
        assert r.status_code == 200, r.text
        assert len(env.fake.seen) == 1
    else:
        err(r, 403, "forbidden")
        assert env.fake.seen == []


@pytest.mark.parametrize("method,path,body,action", [x for x in ROUTES if x[0] != "GET"], ids=lambda x: str(x))
def test_writes_need_the_csrf_token(env, alice, method, path, body, action):
    assert alice.request(method, path, json=body).status_code == 403
    assert alice.request(method, path, json=body, headers={"X-CSRF-Token": "nope"}).json()["error"]["code"] == "csrf_invalid"
    assert env.fake.seen == []


def test_supervisor_reads_and_disables_but_cannot_publish_or_promote(env):
    sam = env.login("sam")
    assert env.send(sam, "GET", f"{A}/blocks").status_code == 200
    assert env.send(sam, "POST", f"{G}/versions/v001/disable", {"reason_code": "incident"}).status_code == 200
    for m, p, b in (("POST", f"{G}/publish", None), ("POST", f"{G}/versions/v001/promote/live", None),
                    ("PUT", f"{A}/kill-switch", {"on": True, "reason_code": "incident"})):
        err(env.send(sam, m, p, b), 403, "forbidden")
    assert len(env.fake.seen) == 2



@pytest.mark.parametrize("path", [
    f"{A}/blocks/nokind/g_one", f"{A}/blocks/guardrail/G_one", f"{A}/blocks/guardrail/g1", f"{A}/blocks/guardrail/{'a' * 33}",
    f"{G}/versions/v1", f"{G}/versions/v0001", f"{G}/versions/V001/gate", f"{A}/blocks/agent/Bad/impact",
    f"{A}/blocks/guardrail/..%2Fx",
])
def test_a_bad_path_part_is_404_without_asking_the_studio(env, alice, path):
    err(alice.get(path), 404, "not_found")
    assert env.fake.seen == []


def test_the_path_maps_one_to_one_and_only_the_known_headers_go_through(env, alice):
    key = "0b9f3c6e-3d3a-4b9e-9a51-6f3d1c2b4a10"
    h = {"If-Match": f'"{SHA}"', "Idempotency-Key": key, "X-Synapse-Staff": "mallory;admin;1",
         "X-Peer": "staff-gateway", "Authorization": "Bearer t", "X-Forwarded-For": "1.2.3.4"}
    assert env.send(alice, "POST", f"{G}/versions/v001/promote/live", headers=h).status_code == 200
    got = env.fake.seen[-1]
    assert got.url.path == "/internal/studio/v1/blocks/guardrail/g_one/versions/v001/promote/live"
    assert got.headers["if-match"] == f'"{SHA}"' and got.headers["idempotency-key"] == key
    assert got.headers["x-synapse-staff"] == "adm-0001;admin;"
    for k in ("authorization", "x-peer", "x-forwarded-for", "cookie", "x-csrf-token", "origin"):
        assert k not in got.headers, k


def test_bad_header_values_are_dropped(env, alice):
    h = {"If-Match": '"abc"', "If-None-Match": "W/x", "Idempotency-Key": "x" * 300}
    env.send(alice, "PUT", f"{G}/draft", {"body": {}}, headers=h)
    got = env.fake.seen[-1].headers
    assert "if-match" not in got and "if-none-match" not in got and "idempotency-key" not in got
    env.send(alice, "PUT", f"{G}/draft", {"body": {}}, headers={"If-None-Match": "*"})
    assert env.fake.seen[-1].headers["if-none-match"] == "*"
    assert env.fake.seen[-1].headers["content-type"] == "application/json"


def test_only_known_query_values_go_through(env, alice):
    alice.get(f"{G}/diff?from=v001&to=draft&evil=1&limit=5")
    assert dict(env.fake.seen[-1].url.params) == {"from": "v001", "to": "draft", "limit": "5"}
    alice.get(f"{G}/diff?from=v1;drop&to=../x")
    assert dict(env.fake.seen[-1].url.params) == {}
    alice.get(f"{A}/blocks/agent/a_one/impact?version=v002")
    assert dict(env.fake.seen[-1].url.params) == {"version": "v002"}


def test_body_caps(env, alice):
    big = {"body": {"x": "a" * (9 * 1024)}}
    assert env.send(alice, "PUT", f"{G}/draft", big).status_code == 200
    err(env.send(alice, "POST", f"{G}/versions/v001/gate", big), 413, "body_too_large")
    err(env.send(alice, "PUT", f"{G}/draft", {"body": {"x": "a" * (65 * 1024)}}), 413, "body_too_large")
    assert len(env.fake.seen) == 1


def test_the_etag_comes_back_and_a_strange_one_does_not(env, alice):
    env.fake.reply = (200, {"rev": 3}, {"ETag": '"3"'})
    assert alice.get(f"{G}/draft").headers["etag"] == '"3"'
    env.fake.reply = (200, {"rev": 3}, {"ETag": '"<script>"'})
    assert "etag" not in alice.get(f"{G}/draft").headers



def test_the_draft_says_when_masking_changed_the_body_and_the_schema_is_not_rewritten(env, alice):
    env.fake.reply = (200, {"rev": 1, "body": {"title": "Card coach"}}, {})
    assert "masked" not in alice.get(f"{G}/draft").json()
    env.fake.reply = (200, {"rev": 1, "body": {"title": f"Card {CARD}"}}, {})
    r = alice.get(f"{G}/draft")
    assert r.json()["masked"] is True and "4111" not in r.text
    # opening hours in an agent's test scenario read as they are, so the form keeps its Save (a masked body has none)
    hours = {"scenarios": [{"tool_results": {"hours": '{"branch":"airport","hours":"Daily 06:00-22:00"}'}}]}
    env.fake.reply = (200, {"rev": 2, "body": hours}, {})
    r = alice.get(f"{G}/draft")
    assert "masked" not in r.json() and r.json()["body"] == hours
    schema ={"properties": {"name": {"pattern": "^[a-z][a-z_]{0,31}$", "maxLength": 32}}}
    env.fake.reply = (200, {"schema": schema, "choices": {"grants": [{"value": "list_cards", "label": f"Card {CARD}"}]},
                            "template": {"name": "g_one"}}, {})
    r = alice.get(f"{G}/schema")
    assert r.json()["schema"] == schema and "4111" not in r.text


def summary():
    return {"kind": "guardrail", "name": "g_one", "draft_rev": 2, "latest": {"version": "v002", "state": "gated"},
            "test": {"version": "v001", "sha256": SHA}, "live": {"version": "v001", "sha256": SHA, "disabled": False, "regate": False},
            "gate": "passed", "draft": {"rev": 2, "updated_by": "adm-0001", "updated_at": ISO, "editors": ["alice"], "last_validation": None},
            "versions": {"items": [{"kind": "guardrail", "name": "g_one", "version": "v001", "parent": None, "sha256": SHA,
                                    "state": "active", "created_by": "adm-0001", "created_at": ISO, "locks": None}], "next": "Z3VhcmQ"}}


def test_shas_versions_names_and_times_survive_masking(env, alice):
    env.fake.reply = (200, summary(), {})
    assert alice.get(G).json() == summary()
    gate = {"version": "v001", "status": "passed", "version_sha": SHA, "report_sha": SHA, "report": {}, "at": ISO}
    env.fake.reply = (200, gate, {})
    assert alice.get(f"{G}/versions/v001/gate").json() == gate


def test_free_text_is_masked_even_under_a_safe_key_or_in_a_body(env, alice):
    body = {"title": f"Card {CARD}", "sha256": SHA}
    env.fake.reply = (200, {"version": "v001", "sha256": f"card {CARD}", "created_at": CARD, "reason": f"card {CARD}",
                            "body": body}, {})
    r = alice.get(f"{G}/versions/v001")
    assert CARD not in r.text and "4111" not in r.text
    assert r.json()["body"]["sha256"] != SHA



@pytest.mark.parametrize("status,studio,code,want", [
    (400, {"code": "validation_failed"}, 400, "invalid"),
    (400, {"code": "bad_cursor"}, 400, "bad_request"),
    (403, {"code": "forbidden", "reason": "role not allowed", "rule_id": "S07"}, 403, "forbidden"),
    (403, {"code": "forbidden", "reason": "step-up required", "rule_id": "S12"}, 403, "step_up_required"),
    (404, {"code": "not_found"}, 404, "not_found"),
    (409, {"code": "state_conflict", "refusal": "gate_not_passed"}, 409, "conflict"),
    (412, {"code": "stale_revision", "current_rev": 4}, 412, "stale"),
    (412, {"code": "stale_hash"}, 412, "stale"),
    (413, {"code": "too_large"}, 413, "body_too_large"),
    (422, {"code": "bad_request"}, 422, "invalid_request"),
    (428, {"code": "precondition_required"}, 428, "precondition_required"),
    (429, {"code": "rate_limited"}, 429, "rate_limited"),
    (401, {"code": "no_staff"}, 502, "dependency_down"),
    (500, {"code": "internal_error"}, 502, "dependency_down"),
    (503, {"code": "studio_unavailable"}, 503, "dependency_down"),
])
def test_studio_errors_map_to_the_console_shape(env, alice, status, studio, code, want):
    env.fake.reply = (status, {"error": {"message": "studio text " + CARD, "issues": [], "request_id": "0" * 32, **studio}}, {})
    e = err(env.send(alice, "POST", f"{G}/publish"), code, want)
    assert CARD not in json.dumps(e) and "studio text" not in e["message"]
    if code < 500:
        d = e["details"]
        assert d["studio_code"] == studio["code"]
        for k in ("refusal", "reason", "rule_id", "current_rev"):
            assert d.get(k) == studio.get(k)


def test_issues_pass_masked_and_capped(env, alice):
    issues = [{"code": "bad_field", "path": f"/rules/{i}", "message": f"card {CARD} not allowed", "extra": "x"} for i in range(60)]
    env.fake.reply = (400, {"error": {"code": "validation_failed", "message": "m", "issues": issues}}, {})
    e = err(env.send(alice, "POST", f"{G}/publish"), 400, "invalid")
    got = e["details"]["issues"]
    assert len(got) == 50 and set(got[0]) == {"code", "path", "message"}
    assert got[3]["path"] == "/rules/3" and got[0]["code"] == "bad_field" and "4111" not in json.dumps(got)


def test_a_studio_outage_is_503(tmp_path):
    def down(request):
        raise httpx.ConnectError("refused")
    env = Env(tmp_path, httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(down)))
    err(env.login("alice").get(f"{A}/blocks"), 503, "dependency_down")



def test_audit_attempt_then_outcome_with_the_verb(env, alice):
    env.send(alice, "POST", f"{G}/publish")
    env.fake.reply = (409, {"error": {"code": "state_conflict"}}, {})
    env.send(alice, "POST", f"{G}/versions/v001/promote/live")
    env.fake.reply = (200, {}, {})
    env.send(alice, "PUT", f"{A}/kill-switch", {"on": True, "reason_code": "incident"})
    rows = [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows if x["action"].startswith("studio.")]
    assert rows == [("studio.publish", "attempt", "ok"), ("studio.publish", "ok", "200"),
                    ("studio.promote_live", "attempt", "ok"), ("studio.promote_live", "error", "409"),
                    ("studio.kill_switch", "attempt", "ok"), ("studio.kill_switch", "ok", "200")]
    assert env.audit.rows[-1]["resource"] == f"{A}/kill-switch"


def test_an_audit_outage_blocks_the_call(env, alice):
    env.audit.fail = True
    err(env.send(alice, "POST", f"{G}/publish"), 503, "audit_unavailable")
    assert env.fake.seen == []



NEEDS = (403, {"error": {"code": "forbidden", "reason": "step-up required", "rule_id": "P56"}}, {})
LIVE = f"{G}/versions/v001/promote/live"
IFM = {"If-Match": f'"{SHA}"'}


def challenge(env, c, method="POST", path=LIVE, body=None, headers=IFM):
    """The studio refuses for want of a step-up: the console answers with the digest of the refused request."""
    env.fake.reply = NEEDS
    e = err(env.send(c, method, path, body, headers), 403, "step_up_required")
    env.fake.reply = (200, {"ok": True}, {})
    assert stamp(env) == "" and len(e["details"]["challenge"]) == 64
    return e["details"]["challenge"]


def stepup(env, c, ch, password=PW):
    return c.post(f"{A}/stepup", json={"password": password, "challenge": ch}, headers=c.h)


def stamp(env):
    return env.staff_header().split(";")[2]


def test_a_wrong_password_is_401_audited_and_grants_nothing(env, alice):
    ch = challenge(env, alice)
    err(stepup(env, alice, ch, "wrong password"), 401, "invalid_credentials")
    assert ("studio.stepup", "failure", "sign_in_failed") in [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows]
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""
    assert "wrong password" not in json.dumps(env.audit.rows) and PW not in json.dumps(env.audit.rows)


def test_wrong_passwords_are_throttled_like_sign_in(env, alice):
    ch = challenge(env, alice)
    codes = [stepup(env, alice, ch, f"wrong {i}").status_code for i in range(12)]
    assert codes[0] == 401 and 429 in codes
    r = stepup(env, alice, ch)
    assert r.status_code == 429 and "retry-after" in r.headers
    assert ("studio.stepup", "denied", "locked") in [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows]


def test_the_stepup_body_is_strict(env, alice):
    ch = "a" * 64
    assert alice.post(f"{A}/stepup", json={"password": PW, "challenge": ch, "user": "x"}, headers=alice.h).status_code == 422
    assert alice.post(f"{A}/stepup", json={"password": 1, "challenge": ch}, headers=alice.h).status_code == 422
    assert alice.post(f"{A}/stepup", json={"password": PW}, headers=alice.h).status_code == 422
    assert alice.post(f"{A}/stepup", json={"password": PW, "challenge": "A" * 64}, headers=alice.h).status_code == 422
    assert alice.post(f"{A}/stepup", json={"password": PW, "challenge": ch}).status_code == 403
    assert env.login("ann").post(f"{A}/stepup", json={"password": PW, "challenge": ch}).status_code == 403


def test_the_right_password_pays_for_that_one_request_once(env, alice):
    ch = challenge(env, alice)
    r = stepup(env, alice, ch)
    assert r.status_code == 200 and r.json() == {"expires_in_seconds": 120}
    assert ("studio.stepup", "success", "ok") in [(x["action"], x["outcome"], x["reason"]) for x in env.audit.rows]
    env.clock.t += 5
    env.send(alice, "POST", LIVE, headers=IFM)
    assert float(stamp(env)) == env.clock.t
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""


def test_a_bad_kind_is_refused_before_the_grant_is_spent(env, alice):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    assert env.send(alice, "POST", LIVE + "?kind=nope", headers=IFM).status_code == 422
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) != ""


@pytest.mark.parametrize("method,path,body,headers", [
    ("POST", f"{G}/versions/v002/promote/live", None, IFM),
    ("POST", LIVE, None, {"If-Match": f'"{"0" * 64}"'}),
    ("POST", f"{G}/rollback", {"to": "v001"}, None),
    ("POST", f"{A}/blocks/guardrail/g_two/versions/v001/promote/live", None, IFM),
])
def test_a_grant_pays_for_nothing_else_and_stays_for_its_own_request(env, alice, method, path, body, headers):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    env.send(alice, method, path, body, headers)
    assert stamp(env) == ""
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) != ""


def test_the_body_is_bound_so_kill_on_never_pays_for_kill_off(env, alice):
    on = {"on": True, "reason_code": "incident"}
    assert stepup(env, alice, challenge(env, alice, "PUT", f"{A}/kill-switch", on, None)).status_code == 200
    env.send(alice, "PUT", f"{A}/kill-switch", {"on": False, "reason_code": "incident"})
    assert stamp(env) == ""
    env.send(alice, "PUT", f"{A}/kill-switch", on)
    assert stamp(env) != ""


def test_a_grant_expires_after_two_minutes(env, alice):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    env.clock.t += 121
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""


def test_a_new_step_up_replaces_the_last_grant_of_the_session(env, alice):
    first = challenge(env, alice)
    assert stepup(env, alice, first).status_code == 200
    assert stepup(env, alice, challenge(env, alice, "POST", f"{G}/rollback", {"to": "v001"}, None)).status_code == 200
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""


def test_a_supervisor_may_step_up_to_disable(env):
    sam = env.login("sam")
    path, body = f"{G}/versions/v001/disable", {"reason_code": "incident"}
    assert stepup(env, sam, challenge(env, sam, "POST", path, body, None)).status_code == 200
    env.send(sam, "POST", path, body)
    assert env.staff_header() == f"sup-0001;supervisor;{env.clock.t!r}"


def test_another_session_of_the_same_user_does_not_inherit_the_grant(env, alice):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    other = env.login("alice")
    env.send(other, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""
    assert other.post("/api/logout", headers=other.h).status_code == 204
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) != ""


def test_logout_ends_the_grant(env, alice):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    assert alice.post("/api/logout", headers=alice.h).status_code == 204
    again = env.login("alice")
    env.send(again, "POST", LIVE, headers=IFM)
    assert stamp(env) == ""


def test_the_builder_chat_and_draft_routes_never_carry_a_step_up(env, alice):
    """The assistant's path: whatever grant the person holds, the studio sees no step-up time on it."""
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    for method, path, body in (("POST", f"{A}/chat/sessions", None), ("POST", f"{A}/drafts/flow/f_one/submit", {"expected_rev": 1}),
                               ("GET", f"{A}/drafts/flow/f_one", None)):
        env.send(alice, method, path, body)
        assert env.staff_header().endswith(";"), path
    env.send(alice, "POST", LIVE, headers=IFM)
    assert stamp(env) != ""


def test_no_grant_table_row_holds_a_session_id_or_a_password(env, alice):
    assert stepup(env, alice, challenge(env, alice)).status_code == 200
    import sqlite3
    db = env.ctx.sessions.path
    rows = sqlite3.connect(db).execute("SELECT * FROM stepup_grants").fetchall()
    assert len(rows) == 1 and PW not in repr(rows) and all(v not in repr(rows) for v in alice.cookies.values())



def real_studio(tmp_path, activeset=seeded_activeset):
    """The console in front of the real studio app (GatewayStaff behind the peer layer), one clock for both."""
    clock = Clock()
    clock.t = 1_764_324_000.0
    wall = lambda: datetime.fromtimestamp(clock(), timezone.utc)  # noqa: E731
    store = Store(tmp_path / "s.db", clock=wall)
    s = Studio(store, StudioAudit(Chain()), make_validators(store), activeset, clock=clock)
    app = R.build_app(s, staff.GatewayStaff(), decider=R.studio_decider(Chain(), wall=wall), ports={8804: "internal"})
    client = httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.ASGITransport(app=Peer(app)),
                               headers={"x-peer": "staff-gateway"})
    env = Env(tmp_path, client)
    env.clock = clock
    env.app = create_app(data_dir=tmp_path / "console2", clock=clock, audit=env.audit, studio=client)
    for name in ("alice", "bob"):
        env.app.state.ctx.users.add_user(name, PW, "admin")
    env.app.state.ctx.users.add_user("dana", PW, "", roles=STACKED)
    return env, store, app, clock


def stepped(env, c, method, path, body=None, headers=None):
    """Send; on step_up_required enter the password for that request and send it once more, as the page does."""
    r = env.send(c, method, path, body, headers)
    if r.status_code == 403 and r.json()["error"]["code"] == "step_up_required":
        assert stepup(env, c, r.json()["error"]["details"]["challenge"]).status_code == 200
        r = env.send(c, method, path, body, headers)
    return r


def test_one_admin_takes_a_guardrail_from_draft_to_live_through_the_real_studio(tmp_path, monkeypatch):
    env, store, app, clock = real_studio(tmp_path)
    a = env.login("alice")

    put = env.send(a, "PUT", f"{G}/draft", {"body": GUARD}, headers={"If-None-Match": "*"})
    assert put.status_code == 201, put.text
    assert put.headers["etag"] == '"1"'
    test = env.send(a, "POST", f"{G}/draft/test")
    assert test.status_code == 200 and test.json()["ok"] is True, test.text
    pub = env.send(a, "POST", f"{G}/publish", headers={"If-Match": put.headers["etag"]})
    assert pub.status_code == 201, pub.text
    v, sha = pub.json()["version"], pub.json()["sha256"]
    assert v == "v001" and sha == store.get_version("guardrail", "g_one", "v001").sha256
    gate = env.send(a, "POST", f"{G}/versions/{v}/gate", {"confirm": True})
    assert gate.status_code == 200 and gate.json()["status"] == "passed", gate.text
    assert gate.json()["version_sha"] == sha
    pt = env.send(a, "POST", f"{G}/versions/{v}/promote/test", headers={"If-Match": f'"{sha}"'})
    assert pt.status_code == 200, pt.text
    early = env.send(a, "POST", f"{G}/versions/{v}/promote/live", headers={"If-Match": f'"{sha}"'})
    ch = err(early, 403, "step_up_required")["details"]["challenge"]
    assert stepup(env, a, ch).status_code == 200
    clock.t += 30
    live = env.send(a, "POST", f"{G}/versions/{v}/promote/live", headers={"If-Match": f'"{sha}"'})
    assert live.status_code == 200, live.text
    assert store.active_version("guardrail", "g_one").version == v
    hist = a.get(f"{G}/history")
    assert hist.status_code == 200, hist.text
    ops = [h["op"] for h in hist.json()["items"]]
    assert ops[-1] in ("activate", "promote_live") and len(ops) >= 3, ops
    summary_ = a.get(G).json()
    assert summary_["live"] == {"version": v, "sha256": sha, "disabled": False, "regate": False}
    assert summary_["versions"]["items"][0]["created_at"] == store.get_version("guardrail", "g_one", v).created_at
    direct = TestClient(Peer(app), base_url="http://studio:8804", headers={"x-peer": "staff-gateway",
                                                                          "x-synapse-staff": "adm-0001;admin;"})
    for tail in ("", "/draft", f"/versions/{v}", f"/versions/{v}/gate", "/history", "/versions", f"/diff?from={v}&to=draft"):
        mine, theirs = a.get(G + tail).json(), direct.get("/internal/studio/v1/blocks/guardrail/g_one" + tail).json()
        assert mine == theirs, tail
    assert a.get(f"{A}/blocks?limit=1").json() == direct.get("/internal/studio/v1/blocks?limit=1").json()
    kinded = a.get(f"{A}/blocks?kind=guardrail").json()["items"]
    assert kinded and {x["kind"] for x in kinded} == {"guardrail"}  # the proxy forwards kind
    assert kinded == direct.get("/internal/studio/v1/blocks?kind=guardrail").json()["items"]
    assert a.get(f"{A}/blocks?kind=nope").status_code == 422  # an unknown kind fails loudly, never an unfiltered page
    store.close()


def test_alice_alone_takes_her_own_high_risk_change_live_through_the_real_studio(tmp_path):
    env, store, _, _ = real_studio(tmp_path)
    a, b = env.login("alice"), env.login("bob")

    def publish(body, headers):
        put = env.send(a, "PUT", f"{G}/draft", {"body": body}, headers=headers)
        assert put.status_code in (200, 201), put.text
        pub = env.send(a, "POST", f"{G}/publish", headers={"If-Match": put.headers["etag"]})
        v, sha = pub.json()["version"], pub.json()["sha256"]
        for r in (env.send(a, "POST", f"{G}/versions/{v}/gate", {"confirm": True}),
                  env.send(a, "POST", f"{G}/versions/{v}/promote/test", headers={"If-Match": f'"{sha}"'})):
            assert r.status_code == 200, r.text
        return v, {"If-Match": f'"{sha}"'}

    v1, h1 = publish(GUARD, {"If-None-Match": "*"})
    assert stepped(env, a, "POST", f"{G}/versions/{v1}/promote/live", headers=h1).status_code == 200
    rev = store.get_draft("guardrail", "g_one").rev
    put = env.send(a, "PUT", f"{G}/draft", {"body": GUARD | {"screen": "standard"}}, headers={"If-Match": f'"{rev}"'})
    assert put.status_code == 200, put.text
    sub = env.send(a, "POST", f"{A}/drafts/guardrail/g_one/submit", {"expected_rev": rev + 1})
    assert sub.status_code == 200 and sub.json()["state"] == "candidate", sub.text
    v2 = sub.json()["version"]
    h2 = {"If-Match": f'"{store.get_version("guardrail", "g_one", v2).sha256}"'}
    for r in (env.send(b, "POST", f"{G}/versions/{v2}/gate", {"confirm": True}),
              env.send(b, "POST", f"{G}/versions/{v2}/promote/test", headers=h2)):
        assert r.status_code == 200, r.text
    live = f"{G}/versions/{v2}/promote/live"
    assert stepped(env, a, "POST", live, headers=h2).status_code == 200
    assert store.active_version("guardrail", "g_one").version == v2 and store.approvals("guardrail", "g_one", v2) == []
    t = [x for x in store.transitions("guardrail", "g_one") if x.version == v2 and x.op == "activate"]
    assert [x.actor for x in t] == ["adm-0001"]
    store.close()


def test_bob_rejects_alices_candidate_with_a_step_up_through_the_real_studio(tmp_path):
    env, store, _, _ = real_studio(tmp_path)
    a, b = env.login("alice"), env.login("bob")
    put = env.send(a, "PUT", f"{G}/draft", {"body": GUARD}, headers={"If-None-Match": "*"})
    pub = env.send(a, "POST", f"{G}/publish", headers={"If-Match": put.headers["etag"]})
    v, sha = pub.json()["version"], pub.json()["sha256"]
    assert env.send(a, "POST", f"{G}/versions/{v}/gate", {"confirm": True}).status_code == 200
    h, path = {"If-Match": f'"{sha}"'}, f"{G}/versions/{v}/reject"
    body = {"reason_code": "wording", "note": "unclear"}
    first = env.send(b, "POST", path, body, headers=h)
    ch = err(first, 403, "step_up_required")["details"]["challenge"]
    assert stepup(env, b, ch).status_code == 200
    r = env.send(b, "POST", path, body, headers=h)
    assert r.status_code == 200 and r.json()["state"] == "rejected", r.text
    assert store.get_version("guardrail", "g_one", v).state == "rejected"
    assert [(x.approver, x.decision) for x in store.approvals("guardrail", "g_one", v)] == [("adm-0002", "reject")]
    store.close()


def test_a_console_route_can_require_a_grant_itself(env, alice):
    """stepup.require: the seam for a console-local route (the prompts screen): 403 with the challenge, then once."""
    from synapse.console import stepup as grants
    from synapse.console.errors import ApiError
    db, uid = env.ctx.sessions.path, env.ctx.users.find("alice")
    sid = alice.cookies.get(env.ctx.cookie_name)
    ch = grants.digest("adm-0001", "POST", "/api/prompts/x/release", "", b"{}")
    with pytest.raises(ApiError) as e:
        grants.require(db, uid, sid, ch, env.clock())
    assert (e.value.status, e.value.code, e.value.details) == (403, "step_up_required", {"challenge": ch})
    assert stepup(env, alice, ch).status_code == 200
    grants.require(db, uid, sid, ch, env.clock())
    with pytest.raises(ApiError):
        grants.require(db, uid, sid, ch, env.clock())



def test_a_stacked_person_sends_every_persona_to_the_studio_and_the_audit_row_names_them(env):
    dana = env.login("dana")
    assert env.send(dana, "GET", f"{A}/blocks").status_code == 200
    assert env.staff_header() == "fd-0002;studio_designer,supervisor;"
    assert dana.post("/api/studio/chat/sessions", headers=dana.h).status_code < 500
    assert env.staff_header() == "fd-0002;studio_designer,supervisor;"
    roles = {x["role"] for x in env.audit.rows if x["action"].startswith("studio") and "role" in x}
    assert roles == {"flow_designer,supervisor"}


@pytest.mark.parametrize("value,want", [
    ("fd-0002;studio_designer,supervisor;", ("studio_designer", {"studio_designer", "supervisor"})),
    ("adm-0001;admin;", ("admin", {"admin"})),
    ("adm-0002;studio_designer,,supervisor;", None), ("adm-0002;,admin;", None), ("adm-0002;admin,;", None), ("adm-0002;Admin;", None),
])
def test_the_studio_reads_a_role_list_and_the_first_is_the_primary(value, want):
    from starlette.requests import Request
    req = Request({"type": "http", "headers": [(b"x-synapse-staff", value.encode())], "state": {"peer": "staff-gateway"}})
    s = staff.GatewayStaff().subject(req)
    assert (s and (s.role, set(s.roles))) == want


def test_a_single_role_still_sends_one_role(env, alice):
    env.send(alice, "GET", f"{A}/blocks")
    assert env.staff_header() == "adm-0001;admin;"
    dee = env.login("dee")
    env.send(dee, "GET", f"{A}/blocks")
    assert env.staff_header() == "fd-0001;studio_designer;"


def _to_test(env, c):
    put = env.send(c, "PUT", f"{G}/draft", {"body": GUARD}, headers={"If-None-Match": "*"})
    assert put.status_code == 201, put.text
    pub = env.send(c, "POST", f"{G}/publish", headers={"If-Match": put.headers["etag"]})
    assert pub.status_code == 201, pub.text
    v, sha = pub.json()["version"], pub.json()["sha256"]
    assert env.send(c, "POST", f"{G}/versions/{v}/gate", {"confirm": True}).status_code == 200
    assert env.send(c, "POST", f"{G}/versions/{v}/promote/test", headers={"If-Match": f'"{sha}"'}).status_code == 200
    return v, {"If-Match": f'"{sha}"'}


def test_a_supervisor_and_flow_designer_publishes_then_disables_through_the_real_studio(tmp_path):
    env, store, _, _ = real_studio(tmp_path)
    d = env.login("dana")
    v, h = _to_test(env, d)
    live = stepped(env, d, "POST", f"{G}/versions/{v}/promote/live", headers=h)
    assert live.status_code == 200, live.text
    assert store.active_version("guardrail", "g_one").version == v
    off = stepped(env, d, "POST", f"{G}/versions/{v}/disable", {"reason_code": "incident"}, headers=h)
    assert off.status_code == 200, off.text
    store.close()


def test_a_flow_designer_alone_publishes_but_cannot_disable_or_kill_through_the_real_studio(tmp_path):
    env, store, _, _ = real_studio(tmp_path)
    env.app.state.ctx.users.add_user("dee", PW, "flow_designer")
    d = env.login("dee")
    v, h = _to_test(env, d)
    assert stepped(env, d, "POST", f"{G}/versions/{v}/promote/live", headers=h).status_code == 200
    err(stepped(env, d, "POST", f"{G}/versions/{v}/disable", {"reason_code": "incident"}, headers=h), 403, "forbidden")
    err(stepped(env, d, "PUT", f"{A}/kill-switch", {"on": True, "reason_code": "incident"}), 403, "forbidden")
    store.close()


@pytest.mark.parametrize("step, body", [("live", None), ("canary", {"share": 10})])  # a canary sends real calls too
@pytest.mark.parametrize("missed, tagged, status", [(True, False, 409), (True, True, 200), (False, False, 200)])
def test_a_missed_blocking_target_holds_the_next_agent_release(tmp_path, monkeypatch, missed, tagged, status, step, body):
    from synapse.console import performance

    async def measured(self, name, targets):
        return {"versions": [{"version": "v001", "measures": [{"id": "loop_rate", "missed": missed, "blocks": True}]}]}

    monkeypatch.setattr(performance.Reader, "__call__", measured)
    sent = []

    def studio(request):
        path = request.url.path.removeprefix(studio_api.LC_BASE)
        sent.append(f"{request.method} {path}")
        if path == "/blocks/agent/a_one":
            return httpx.Response(200, json={"live": {"version": "v001"}})
        if path.endswith("/v001"):
            return httpx.Response(200, json={"body": {"performance": {"measures": [{"id": "loop_rate", "target": 0, "blocks": True}]}}})
        if path.endswith("/v002"):
            return httpx.Response(200, json={"body": {"scenarios": [{"id": "s", "measures": ["loop_rate"] if tagged else []}]}})
        if path.endswith("/gate"):
            return httpx.Response(200, json={"report": {"scenarios": [{"id": "s", "pass3": True}]}})
        return httpx.Response(200, json={"ok": True})

    env = Env(tmp_path, httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(studio)))
    r = env.send(env.login("alice"), "POST", f"{A}/blocks/agent/a_one/versions/v002/promote/{step}", body)
    assert r.status_code == status, r.text
    assert (f"POST /blocks/agent/a_one/versions/v002/promote/{step}" in sent) is (status == 200)
    if step == "canary":  # stopping a split (share 0) is never held
        assert env.send(env.login("alice"), "POST", f"{A}/blocks/agent/a_one/versions/v002/promote/canary", {"share": 0}).status_code == 200


@pytest.mark.parametrize("rollback, status", [(True, 200), (False, 409)])
def test_a_missed_blocking_target_holds_a_new_candidate_but_never_a_rollback(tmp_path, monkeypatch, rollback, status):
    from synapse.console import performance
    seen = []

    async def measured(self, agent, targets):
        return {"versions": [{"version": "v004", "measures": [{"id": "tokens_per_call", "missed": True, "blocks": True}]}]}

    def studio(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        tail = request.url.path.removeprefix("/internal/studio/v1/blocks/agent/a_one")
        return httpx.Response(200, json={
            "": {"live": {"version": "v004"}},
            "/versions/v004": {"body": {"performance": {"measures": [{"id": "tokens_per_call", "blocks": True}]}}},
            "/versions/v005": {"body": {"scenarios": []}, "rollback": rollback},
            "/versions/v005/gate": {"report": {"scenarios": []}},
        }.get(tail, {"ok": True}))

    monkeypatch.setattr(performance.Reader, "__call__", measured)
    env = Env(tmp_path, httpx.AsyncClient(base_url="http://studio:8804", transport=httpx.MockTransport(studio)))
    alice = env.login("alice")
    r = env.send(alice, "POST", f"{A}/blocks/agent/a_one/versions/v005/promote/live")
    assert r.status_code == status, r.text
    assert (("POST", "/internal/studio/v1/blocks/agent/a_one/versions/v005/promote/live") in seen) is rollback
    if not rollback:
        assert r.json()["error"]["code"] == "release_blocked"


@pytest.mark.parametrize("status, studio_code, want", [(410, "proposal_expired", "proposal_expired"), (413, "too_large", "body_too_large")])
def test_chat_proxy_passes_an_expired_proposal_and_a_too_large_message(env, alice, status, studio_code, want):
    env.fake.reply = (status, {"error": {"code": studio_code}}, {})
    sid, pid = "s" + "0" * 16, "p" + "0" * 16
    r = env.send(alice, "POST", f"/api/studio/chat/sessions/{sid}/proposals/{pid}/accept", {"change_ids": ["c1"], "if_match_rev": 0})
    err(r, status, want)

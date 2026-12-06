"""Plan 36 Task 2: the API foundation, on test routes (the real routes arrive in Tasks 3 to 6)."""
import asyncio
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from synapse.audit import reasons
from synapse.audit.chain import AuditUnavailable
from synapse.policy.service import check_routes
from synapse.studio import routes as R
from synapse.studio.api import errors, page, staff
from synapse.studio.api.errors import ApiError
from synapse.studio.api.headers import require_if_match
from synapse.studio.routes import Call, Reply, Route
from synapse.studio.store import Store

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=timezone.utc).timestamp()
ADMIN = f"ann;admin;{NOW}"


class Chain:
    def __init__(self):
        self.rows, self.fail = [], False

    def write(self, event):
        if self.fail:
            raise AuditUnavailable("down")
        assert reasons.registered(event.reason), event.reason
        self.rows.append(event)


class Doc(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = ""


class Out(BaseModel):
    ok: bool


effects: list = []
H = {}


def h(name):
    def reg(fn):
        H[name] = fn
        return fn
    return reg


H["health"] = R.HANDLERS["health"]


@h("note")
def _note(call: Call):
    call.authorize()
    effects.append(call.body.title)
    return Reply({"ok": True}, 201)


@h("approve")
def _approve(call: Call):
    call.authorize({"risk": "R0", "author": "x", "pool": frozenset({"x", "ann"}), "mode": "auto", "kind": "block"})
    sha = require_if_match(call.request, kind="sha")
    return call.once(lambda: Reply({"sha": sha, "n": len(effects.append(1) or effects)}))


@h("skip")
def _skip(call: Call):  # never asks the policy
    return Reply({"ok": True})


@h("rev")
def _rev(call: Call):
    call.authorize()
    rev = require_if_match(call.request, kind="rev")
    if rev != "3":
        raise ApiError(412, "stale_revision", current_rev=3)
    return Reply({"ok": True})


@h("page")
def _page(call: Call):
    call.authorize()
    p = call.page()
    return Reply(page.page_of([f"k{i:02d}" for i in range(7)], p, key=lambda x: x))


@h("boom")
def _boom(call: Call):
    call.authorize()
    raise RuntimeError("secret sql text SELECT * FROM x")


@h("status")
def _status(call: Call):
    call.authorize()
    raise ApiError(int(call.request.query_params["s"]), call.request.query_params["c"])


@h("studio_read")
def _read(call: Call):
    call.authorize()
    return Reply({"ok": True})


TEST_ROUTES = (
    Route("GET", "/healthz", "health.read", "health", principal="machine"),
    Route("POST", "/n", "studio.draft", "note", request=Doc, response=Out),
    Route("POST", "/approve", "studio.approve", "approve", idempotent=True),
    Route("POST", "/skip", "studio.read", "skip"),
    Route("PUT", "/rev", "studio.draft", "rev"),
    Route("GET", "/page", "studio.read", "page"),
    Route("GET", "/boom", "studio.read", "boom"),
    Route("GET", "/status", "studio.read", "status"),
    Route("GET", "/read", "studio.read", "studio_read"),
)


class Peer:
    """Sets the mTLS peer identity from a test header, as piece 15's layer does."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            peer = dict(scope["headers"]).get(b"x-peer")
            scope.setdefault("state", {})["peer"] = peer.decode() if peer else None
        await self.app(scope, receive, send)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    effects.clear()
    chain = Chain()
    studio = SimpleNamespace(store=Store(tmp_path / "s.db"), clock=lambda: NOW)
    decider = R.studio_decider(chain, wall=lambda: datetime.fromtimestamp(NOW, timezone.utc))
    app = R.build_app(studio, None, staff.TestStaff(), decider=decider, routes=TEST_ROUTES, handlers=H, ports={80: "internal"})
    client = TestClient(Peer(app), raise_server_exceptions=False, headers={"x-peer": "staff-gateway", "x-test-staff": ADMIN})
    client.app_obj, client.chain, client.store = app, chain, studio.store
    yield client
    studio.store.close()


def shaped(r, status):
    assert r.status_code == status, r.text
    e = r.json()["error"]
    assert set(e) >= {"code", "message", "issues", "request_id"} and len(e["request_id"]) == 32
    assert e["message"] == errors.MESSAGES[e["code"]]
    return e


def test_every_route_has_action_handler_and_models():
    for r in R.ROUTES:
        assert r.action and r.handler in R.HANDLERS
        assert r.method in {"GET", "POST", "PUT", "DELETE"} and r.path.startswith(("/healthz", R.BASE))


def test_check_routes_accepts_the_app_and_refuses_a_route_without_spec(env):
    specs = R._specs(TEST_ROUTES)
    check_routes(env.app_obj, specs)
    with pytest.raises(ValueError):
        check_routes(env.app_obj, {k: v for k, v in specs.items() if k != "GET /read"})


def test_route_with_unknown_action_or_handler_refuses_to_start(env, tmp_path):
    decider = R.studio_decider(None)
    bad = (Route("GET", "/x", "studio.nope", "health"),)
    with pytest.raises(ValueError):
        R.build_app(SimpleNamespace(store=env.store, clock=time.time), None, None, decider=decider, routes=bad)


def test_no_docs_routes(env):
    for p in ("/docs", "/redoc", "/openapi.json"):
        shaped(env.get(p), 404)


def test_error_shape_everywhere(env):
    for status, code in [(400, "bad_cursor"), (409, "state_conflict"), (412, "stale_hash"), (429, "rate_limited"),
                         (503, "publish_pending")]:
        assert shaped(env.get("/status", params={"s": status, "c": code}), status)["code"] == code
    assert shaped(env.get("/read", headers={"x-test-staff": ""}), 401)["code"] == "no_staff"
    assert shaped(env.get("/read", headers={"x-test-staff": "eve;auditor_x;"}), 403)["code"] == "forbidden"
    assert shaped(env.get("/nothing"), 404)["code"] == "not_found"
    assert shaped(env.post("/n", content=b"{}"), 415)["code"] == "unsupported_media_type"
    assert shaped(env.post("/n", content=b"x" * 9000, headers={"content-type": "application/json"}), 413)["code"] == "too_large"
    assert shaped(env.put("/rev"), 428)["code"] == "precondition_required"
    assert shaped(env.post("/n", json={"title": 5}), 422)["code"] == "bad_request"
    assert shaped(env.get("/boom"), 500)["code"] == "internal_error"


def test_403_names_rule_and_reason(env):
    e = shaped(env.get("/read", headers={"x-test-staff": "eve;knowledge_reviewer;"}), 403)
    assert (e["rule_id"], e["reason"]) == ("P29", "role not allowed")


def test_unexpected_error_leaks_nothing(env):
    assert "secret" not in env.get("/boom").text and "SELECT" not in env.get("/boom").text


def test_422_never_echoes_input(env):
    r = env.post("/n", json={"title": 5, "x" * 200: "y" * 200})
    shaped(r, 422)
    assert "x" * 41 not in r.text and "y" * 41 not in r.text
    r = env.post("/n", content=("z" * 200).encode(), headers={"content-type": "application/json"})
    shaped(r, 422)
    assert "z" * 41 not in r.text


def test_body_over_cap_413_before_parse(env):
    r = env.post("/n", content=b'{"title": "' + b"a" * 9000 + b'"}', headers={"content-type": "application/json"})
    shaped(r, 413)
    assert effects == []


def test_wrong_media_type_415(env):
    shaped(env.post("/n", content=b'{"title": "a"}', headers={"content-type": "text/plain"}), 415)


def test_extra_field_422(env):
    shaped(env.post("/n", json={"title": "a", "more": 1}), 422)


@pytest.mark.parametrize("field", ["state", "sha256", "version", "created_by", "locks", "origin"])
def test_server_owned_field_in_body_422(env, field):
    shaped(env.post("/n", json={"title": "a", field: "x"}), 422)
    assert effects == []


def test_valid_body_reaches_the_handler_and_the_response_model(env):
    r = env.post("/n", json={"title": "a"})
    assert (r.status_code, r.json()) == (201, {"ok": True}) and effects == ["a"]


def test_if_match_missing_428_stale_412(env):
    shaped(env.put("/rev"), 428)
    e = shaped(env.put("/rev", headers={"if-match": '"2"'}), 412)
    assert (e["code"], e["current_rev"]) == ("stale_revision", 3)
    assert env.put("/rev", headers={"if-match": '"3"'}).status_code == 200


def test_if_match_pattern_checked(env):
    for bad in ('"abc"', '"1 OR 1"', '"' + "9" * 30 + '"'):
        shaped(env.put("/rev", headers={"if-match": bad}), 422)
    shaped(env.post("/approve", headers={"if-match": '"12"'}), 422)  # a sha is 64 hex


def test_page_limit_clamped_and_cursor_checked(env):
    assert len(env.get("/page", params={"limit": 1000}).json()["items"]) == 7
    assert len(env.get("/page", params={"limit": 0}).json()["items"]) == 1
    shaped(env.get("/page", params={"after": "!!notbase64!!"}), 400)
    shaped(env.get("/page", params={"after": "a" * 300}), 400)
    shaped(env.get("/page", params={"limit": "x"}), 422)
    assert page.page_params(500, None).limit == 100 and page.page_params(-3).limit == 1


def test_page_is_stable_across_pages(env):
    seen, after = [], None
    while True:
        r = env.get("/page", params={"limit": 3, **({"after": after} if after else {})}).json()
        seen += r["items"]
        after = r["next"]
        if after is None:
            break
    assert seen == [f"k{i:02d}" for i in range(7)]


SHA = "a" * 64


def test_idempotent_replay_returns_first_result(env):
    k = {"idempotency-key": "6f1c1b8e-0000-4000-8000-000000000001", "if-match": f'"{SHA}"'}
    first = env.post("/approve", headers=k, content=b"{}")
    again = env.post("/approve", headers=k, content=b"{}")
    assert first.status_code == again.status_code == 200 and first.json() == again.json() and effects == [1]
    assert again.headers["idempotent-replay"] == "true" and "idempotent-replay" not in first.headers


def test_idempotency_key_reused_with_other_body_422(env):
    k = {"idempotency-key": "6f1c1b8e-0000-4000-8000-000000000002", "if-match": f'"{SHA}"'}
    assert env.post("/approve", headers=k, content=b"{}").status_code == 200
    shaped(env.post("/approve", headers=k, content=b'{"a": 1}'), 422)
    shaped(env.post("/approve", headers={**k, "idempotency-key": "nope"}, content=b"{}"), 422)


def test_idempotency_is_per_user(env):
    k = {"idempotency-key": "6f1c1b8e-0000-4000-8000-000000000003", "if-match": f'"{SHA}"'}
    env.post("/approve", headers=k, content=b"{}")
    r = env.post("/approve", headers={**k, "x-test-staff": f"bob;admin;{NOW}"}, content=b"{}")
    assert "idempotent-replay" not in r.headers and effects == [1, 1]


def test_staff_header_from_non_gateway_peer_ignored_401(env):
    for peer in ("studio-runner", "browser", ""):
        r = env.get("/read", headers={"x-peer": peer})
        assert r.status_code in (401, 403, 404)
    e = shaped(env.get("/read", headers={"x-peer": "studio-runner"}), 401)
    assert e["code"] == "no_staff"
    denied = [x for x in env.chain.rows if x.decision == "deny" and x.action == "studio.read"]
    assert denied and denied[-1].subject.identity == "studio-runner"  # audited as a denied decision


def test_test_staff_refuses_unless_enabled(monkeypatch):
    monkeypatch.setattr(staff, "TEST_ENABLED", False)
    with pytest.raises(RuntimeError):
        staff.TestStaff()


def test_machine_route_without_peer_identity_is_401(env):
    shaped(env.get("/healthz", headers={"x-peer": ""}), 401)
    assert env.get("/healthz", headers={"x-peer": "studio-runner"}).json() == {"status": "ok"}


def test_no_2xx_without_a_decision_row(env):
    r = env.post("/skip")
    assert r.status_code == 500 and r.json() == {"detail": "no policy decision"}


def test_request_id_header_present(env):
    r1, r2 = env.get("/read"), env.get("/nothing")
    assert len(r1.headers["x-request-id"]) == 32 and r1.headers["x-request-id"] != r2.headers["x-request-id"]
    assert r2.json()["error"]["request_id"] == r2.headers["x-request-id"]


def test_state_changing_request_writes_attempt_and_outcome(env):
    assert env.post("/n", json={"title": "a"}).status_code == 201
    kinds = [(x.kind, x.decision, x.rule_id) for x in env.chain.rows if x.action == "studio.draft"]
    assert kinds == [("attempt", "allow", "P51"), ("outcome", "ok", "P51")]


def test_audit_unavailable_gives_503_and_no_change(env):
    env.chain.fail = True
    e = shaped(env.post("/n", json={"title": "a"}), 503)
    assert e["code"] == "studio_unavailable" and effects == []


@pytest.mark.parametrize("method,path,kw,blocks", [
    ("post", "/n", {"json": {"title": "a"}}, lambda e: e.kind == "outcome"),
    ("get", "/read", {"headers": {"x-test-staff": ""}}, lambda e: e.rule_id == "P29"),  # no staff subject
    ("get", "/healthz", {"headers": {"x-peer": ""}}, lambda e: e.rule_id == "P29"),  # strict machine subject
])
def test_a_blocked_audit_write_never_stalls_the_event_loop(env, method, path, kw, blocks):
    entered, release, waited = threading.Event(), threading.Event(), []
    write = env.chain.write

    def slow(event):
        if blocks(event):
            entered.set()
            waited.append(release.wait(5))  # bound only: False means nothing released it, so the loop was stuck
        write(event)
    env.chain.write = slow

    async def app(scope, receive, send):
        scope["server"] = ("testserver", 80)  # ASGITransport gives no port; the gate needs the listener's
        await Peer(env.app_obj)(scope, receive, send)

    async def run():
        h = {"x-peer": "staff-gateway", "x-test-staff": ADMIN}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=h) as c:
            async def cheap():
                assert await asyncio.to_thread(entered.wait, 5)
                try:
                    return (await asyncio.wait_for(c.get("/read"), 5)).status_code
                finally:
                    release.set()
            return await asyncio.gather(getattr(c, method)(path, **kw), cheap())
    _, cheap_status = asyncio.run(run())
    assert cheap_status == 200 and waited == [True]

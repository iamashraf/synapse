"""Answers routes through the real app: roles, exact bodies, masking, dropped keys, audit, fixed 503s, no oracle."""
import json

import httpx
import pytest

from console_fixtures import PW, Env
from synapse.console.answers_api import AnswersConfig
from synapse.console.routes_table import ROLE_PERMISSIONS

AID = "a" * 32
ITEM = {"answer_id": AID, "call_id": "c" * 32, "created_at": "2026-11-17T10:00:00Z", "agent": "products_loans", "question": "how much is a swift payment",
        "status": "cited", "gate_score": 0.62, "cited": ["fees-x#1"], "tags": ["fees"], "review": None}
DETAIL = {**ITEM, "trace_id": "ab" * 16, "spoken": "A SWIFT payment costs fifteen pounds.", "failures": [],
          "checks": {"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"},
          "passages": [{"passage_id": "fees-x#1", "n": 1, "document": "Fees", "tags": ["fees"]}]}


class Upstream:
    """A fake knowledge service: records the requests, answers from `routes`."""

    def __init__(self):
        self.seen, self.routes, self.boom = [], {}, None
        self.client = httpx.AsyncClient(base_url="http://knowledge", transport=httpx.MockTransport(self))

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        if self.boom:
            raise self.boom
        status, body = self.routes.get(req.url.path, (404, {"detail": "not found"}))
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body))


@pytest.fixture
def up():
    u = Upstream()
    u.routes = {"/answers": (200, {"answers": [ITEM]}), f"/answers/{AID}": (200, DETAIL)}
    return u


@pytest.fixture
def env(tmp_path, up):
    e = Env(tmp_path, answers=AnswersConfig(up.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    e.root_client = e.session("root")
    return e


PATHS = ("/api/answers", f"/api/answers/{AID}")


# ---- who may read -----------------------------------------------------------------------------------------------

def test_the_grant_is_supervisor_and_admin_only():
    assert {r for r, perms in ROLE_PERMISSIONS.items() if "answer.read" in perms} == {"supervisor", "admin"}


@pytest.mark.parametrize("path", PATHS)
def test_supervisor_and_admin_read_agent_superuser_and_anonymous_do_not(env, up, path):
    for who in (env.sup, env.admin):
        assert who.get(path).status_code == 200
    n = len(up.seen)
    for who in (env.agent, env.root_client):
        r = who.get(path)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get(path).status_code == 401
    assert len(up.seen) == n   # a refused request never reaches the knowledge service


def test_nav_entry_follows_the_grant(env):
    for who, has in ((env.sup, True), (env.admin, True), (env.agent, False), (env.root_client, False)):
        me = who.get("/api/me").json()
        assert ("answer.read" in me["permissions"]) is has
        assert any(n["id"] == "answers" and n["path"] == "/knowledge/answers" for n in me["nav"]) is has


# ---- bodies -----------------------------------------------------------------------------------------------------

def test_list_exact_body_and_upstream_request(env, up):
    r = env.sup.get("/api/answers?call_id=" + "c" * 32 + "&unreviewed=true&limit=20")
    assert r.status_code == 200 and r.json() == {"answers": [ITEM]}
    q = dict(up.seen[-1].url.params)
    assert up.seen[-1].method == "GET" and up.seen[-1].url.path == "/answers" and q == {"call_id": "c" * 32, "unreviewed": "true", "limit": "20"}
    assert not up.seen[-1].content and "authorization" not in up.seen[-1].headers and "cookie" not in up.seen[-1].headers


def test_detail_exact_body(env):
    r = env.sup.get(f"/api/answers/{AID}")
    assert r.status_code == 200 and r.json() == DETAIL


def test_unknown_upstream_keys_are_dropped(env, up):
    up.routes[f"/answers/{AID}"] = (200, {**DETAIL, "token": "secret-tok", "escalation_eid": "e1", "review": {"verdict": "correct", "reviewed_at": "2026-11-17T10:00:00Z",
                                                                                                       "reviewer": "bob.x", "note": "n"}})
    d = env.sup.get(f"/api/answers/{AID}").json()
    assert set(d) == set(DETAIL) and d["review"] == {"verdict": "correct", "reviewed_at": "2026-11-17T10:00:00Z"}
    assert "secret-tok" not in json.dumps(d)


def test_numbers_and_pins_are_masked_again_here(env, up):
    up.routes[f"/answers/{AID}"] = (200, {**DETAIL, "question": "my card 4111 1111 1111 1111 pin 4821", "spoken": "account 40118823 and pin 4821",
                                          "failures": ["figure 4821 missing"], "passages": [{"passage_id": "fees-x#1", "n": 1, "document": "Doc 4111111111111111", "tags": None}]})
    up.routes["/answers"] = (200, {"answers": [{**ITEM, "question": "pin 4821 card 4111 1111 1111 1111"}]})
    for path in PATHS:
        t = env.sup.get(path).text
        for secret in ("4111 1111 1111 1111", "4111111111111111", "4821", "40118823"):
            assert secret not in t, (path, secret)


# ---- audit ------------------------------------------------------------------------------------------------------

def test_detail_writes_one_audit_row_without_body_and_list_none(env):
    env.sup.get("/api/answers")
    assert [r for r in env.audit.rows if r["action"] == "answer.read"] == []
    env.sup.get(f"/api/answers/{AID}")
    rows = [r for r in env.audit.rows if r["action"] == "answer.read"]
    assert len(rows) == 1 and rows[0]["resource"] == f"answer:{AID}" and rows[0]["outcome"] == "success"
    assert "how much" not in json.dumps(rows) and "SWIFT" not in json.dumps(rows)


def test_audit_failure_fails_closed_with_no_body(env):
    env.audit.fail = True
    r = env.sup.get(f"/api/answers/{AID}")
    assert r.status_code == 503 and "SWIFT" not in r.text and "swift" not in r.text


# ---- errors, no oracle ------------------------------------------------------------------------------------------

def test_missing_and_malformed_ids_look_the_same_and_malformed_never_goes_upstream(env, up):
    n = len(up.seen)
    a = env.sup.get("/api/answers/" + "f" * 32)
    b = env.sup.get("/api/answers/not-an-id")
    c = env.sup.get("/api/answers/" + "A" * 32)
    assert a.status_code == b.status_code == c.status_code == 404 and a.json()["error"]["message"] == b.json()["error"]["message"] == c.json()["error"]["message"]
    assert a.json()["error"]["code"] == b.json()["error"]["code"] == c.json()["error"]["code"] == "not_found"
    assert len(up.seen) == n + 1   # only the well-formed one asked upstream
    assert not [r for r in env.audit.rows if r["action"] == "answer.read"]


def test_upstream_failures_are_one_fixed_503(env, up):
    expect = {"error": {"code": "dependency_down", "message": "Answers are not available right now."}}
    cases = [("boom", None), ("500", (500, {"detail": "/secret/db/path"})), ("403", (403, {"detail": "identity not allowed"})),
             ("html", (200, b"<html>")), ("shape", (200, {"answers": [{"answer_id": "zz"}]})), ("big", (200, b" " * (600 * 1024)))]
    for name, route in cases:
        up.boom = httpx.ConnectError("/secret/host") if name == "boom" else None
        if route:
            up.routes["/answers"] = up.routes[f"/answers/{AID}"] = route
        for path in PATHS:
            r = env.sup.get(path)
            assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down", (name, path)
            assert r.json()["error"]["message"] == expect["error"]["message"] and "secret" not in r.text


def test_wrong_record_from_upstream_is_never_shown(env, up):
    up.routes[f"/answers/{AID}"] = (200, {**DETAIL, "answer_id": "b" * 32})
    r = env.sup.get(f"/api/answers/{AID}")
    assert r.status_code == 503 and "SWIFT" not in r.text


def test_not_configured_is_503(tmp_path):
    e = Env(tmp_path)
    for path in PATHS:
        r = e.sup.get(path)
        assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured"


def test_limit_cap_and_bad_params_are_422_before_upstream(env, up):
    n = len(up.seen)
    for q in ("limit=101", "limit=0", "limit=x", "call_id=" + "x" * 65, "call_id=a%20b"):
        assert env.sup.get("/api/answers?" + q).status_code == 422, q
    assert env.sup.get("/api/answers?limit=100").status_code == 200
    assert len(up.seen) == n + 1


def test_the_routes_are_read_only(env):
    for who in (env.sup, env.admin):
        for m in ("post", "put", "patch", "delete"):
            for path in PATHS:
                assert getattr(who, m)(path, headers=who.h).status_code in (404, 405)


# ---- the knowledge client carries the read bearer ----------------------------------------------------------------

def test_client_sends_the_bearer_from_the_token_file_and_needs_it(tmp_path):
    from synapse.console.__main__ import answers_config
    from synapse.providers.secrets import SecretFileError
    f = tmp_path / "tok"
    f.write_text("k" * 48 + "\n")
    f.chmod(0o600)
    env = {"CONSOLE_KNOWLEDGE_URL": "http://knowledge:8802", "CONSOLE_KNOWLEDGE_TOKEN_FILE": str(f)}
    cfg = answers_config(env)
    assert cfg.client.headers["authorization"] == "Bearer " + "k" * 48 and str(cfg.client.base_url) == "http://knowledge:8802"
    assert answers_config({"CONSOLE_KNOWLEDGE_URL": "http://knowledge:8802"}).client is None   # no token file: not configured, 503
    assert answers_config({}).client is None
    f.chmod(0o644)
    with pytest.raises(SecretFileError):
        answers_config(env)   # a group-readable token stops startup

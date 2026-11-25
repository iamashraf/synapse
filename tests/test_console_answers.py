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

def test_the_grant_is_supervisor_only():
    assert {r for r, perms in ROLE_PERMISSIONS.items() if "answer.read" in perms} == {"supervisor"}


@pytest.mark.parametrize("path", PATHS)
def test_supervisor_reads_admin_agent_superuser_and_anonymous_do_not(env, up, path):
    assert env.sup.get(path).status_code == 200
    n = len(up.seen)
    for who in (env.admin, env.agent, env.root_client):
        r = who.get(path)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    anon = env.session("alice")
    anon.cookies.clear()
    assert anon.get(path).status_code == 401
    assert len(up.seen) == n   # a refused request never reaches the knowledge service


def test_nav_entry_follows_the_grant(env):
    for who, has in ((env.sup, True), (env.admin, False), (env.agent, False), (env.root_client, False)):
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


# ---- the review write (answer.review, supervisor only) --------------------------------------------------------------

RPATH = f"/api/answers/{AID}/review"
REVIEWED = {"answer_id": AID, "review": {"verdict": "correct", "reviewed_at": "2026-11-24T09:00:00Z"}}
NOTE = "card 4111 1111 1111 1111 pin 4821 was wrong"
NOT_SAVED = "Nothing was changed."   # the web banner supplies its own title "The review was not saved."
UNKNOWN = "The service did not answer in time. Check the answer before trying again."   # the web banner supplies its own title


@pytest.fixture
def wr():
    w = Upstream()
    w.routes = {f"/answers/{AID}/review": (200, REVIEWED)}
    return w


@pytest.fixture
def renv(tmp_path, up, wr):
    e = Env(tmp_path, answers=AnswersConfig(up.client, writer=wr.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    e.root_client = e.session("root")
    return e


def review(c, body=None, path=RPATH, headers=True):
    return c.post(path, json={"verdict": "correct"} if body is None else body, headers=c.h if headers else {})


def rrows(e):
    return [r for r in e.audit.rows if r["action"] == "answer.review"]


def test_the_review_grant_is_supervisor_only():
    assert {r for r, perms in ROLE_PERMISSIONS.items() if "answer.review" in perms} == {"supervisor"}


def test_review_gating_supervisor_only_and_csrf_required(renv, wr):
    assert review(renv.sup).status_code == 200
    n = len(wr.seen)
    for who in (renv.admin, renv.agent, renv.root_client):
        r = review(who)
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert review(renv.sup, headers=False).status_code == 403
    assert len(wr.seen) == n   # a refused request never reaches the knowledge service


def test_review_forwards_the_session_reviewer_and_stripped_note(renv, wr):
    r = review(renv.sup, {"verdict": "incorrect", "note": "  " + NOTE + "  "})
    assert r.status_code == 200 and r.json() == REVIEWED
    req = wr.seen[-1]
    assert req.method == "POST" and req.url.path == f"/answers/{AID}/review"
    assert json.loads(req.content) == {"verdict": "incorrect", "reviewer": "sam", "note": NOTE}
    assert "cookie" not in req.headers
    for secret in ("4111", "4821"):
        assert secret not in r.text   # the note is never echoed


def test_review_reviewer_cannot_be_set_by_the_caller(renv, wr):
    assert review(renv.sup, {"verdict": "correct", "reviewer": "alice"}).status_code == 422
    assert wr.seen == []


@pytest.mark.parametrize("bad", [{"verdict": "correct", "extra": 1}, {"verdict": "maybe"}, {"verdict": "correct", "note": "x" * 501},
                                 {"verdict": "correct", "note": "  " + "x" * 501 + "  "}, {"verdict": "correct", "note": 5},
                                 {"verdict": "correct", "note": True}, {}])
def test_review_body_is_refused(renv, wr, bad):
    r = review(renv.sup, bad)
    assert r.status_code == 422 and wr.seen == [] and rrows(renv) == []


def test_review_note_length_counts_after_strip(renv, wr):
    assert review(renv.sup, {"verdict": "correct", "note": "   " + "x" * 500 + "   "}).status_code == 200
    assert json.loads(wr.seen[-1].content)["note"] == "x" * 500


def test_review_malformed_id_is_404_before_upstream(renv, wr):
    for bad in ("not-an-id", "A" * 32, "a" * 31):
        assert review(renv.sup, path=f"/api/answers/{bad}/review").status_code == 404
    assert wr.seen == [] and rrows(renv) == []


def test_review_uses_the_writer_client_not_the_reader(renv, up, wr):
    n = len(up.seen)
    assert review(renv.sup).status_code == 200
    assert len(up.seen) == n and len(wr.seen) == 1


def test_review_audit_rows_have_no_note_or_verdict(renv):
    review(renv.sup, {"verdict": "incorrect", "note": NOTE})
    rs = rrows(renv)
    assert [(x["outcome"], x["reason"], x["resource"]) for x in rs] == [("attempt", "ok", f"answer:{AID}"), ("success", "reviewed", f"answer:{AID}")]
    t = json.dumps(rs)
    assert "4111" not in t and "4821" not in t and "wrong" not in t and "incorrect" not in t


def test_review_rate_limit(renv, wr):
    for _ in range(10):
        assert review(renv.sup).status_code == 200
    r = review(renv.sup)
    assert r.status_code == 429 and r.json()["error"]["message"] == "Too many reviews. Try again in a minute."
    assert len(wr.seen) == 10 and rrows(renv)[-1]["outcome"] == "denied" and rrows(renv)[-1]["reason"] == "rate_limit"


def test_review_upstream_404_is_404(renv, wr):
    wr.routes = {}
    r = review(renv.sup)
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert rrows(renv)[-1]["outcome"] == "failure" and rrows(renv)[-1]["reason"] == "not found"


def test_review_timeout_is_outcome_unknown(renv, wr):
    wr.boom = httpx.ReadTimeout("/secret/host")
    r = review(renv.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and r.json()["error"]["message"] == UNKNOWN and "secret" not in r.text
    assert rrows(renv)[-1]["outcome"] == "failure" and rrows(renv)[-1]["reason"] == "outcome unknown"


@pytest.mark.parametrize("route", [None, (500, {"detail": "/secret/db"}), (422, {"detail": "invalid request"})])
def test_review_upstream_failure_is_fixed_503_write_failed(renv, wr, route):
    if route:
        wr.routes[f"/answers/{AID}/review"] = route
    else:
        wr.boom = httpx.ConnectError("/secret/host")
    r = review(renv.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and r.json()["error"]["message"] == NOT_SAVED and "secret" not in r.text
    assert rrows(renv)[-1]["reason"] == "write failed"


@pytest.mark.parametrize("body", [b"<html>", {"answer_id": AID, "review": {"verdict": "maybe"}}, b" " * (600 * 1024)])
def test_review_bad_200_is_outcome_unknown(renv, wr, body):
    wr.routes[f"/answers/{AID}/review"] = (200, body)
    r = review(renv.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and r.json()["error"]["message"] == UNKNOWN
    assert rrows(renv)[-1]["outcome"] == "failure" and rrows(renv)[-1]["reason"] == "outcome unknown"


def test_review_mismatched_id_503(renv, wr):
    wr.routes[f"/answers/{AID}/review"] = (200, {**REVIEWED, "answer_id": "b" * 32})
    r = review(renv.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and r.json()["error"]["message"] == UNKNOWN and "b" * 32 not in r.text
    assert rrows(renv)[-1]["outcome"] == "failure" and rrows(renv)[-1]["reason"] == "outcome unknown"


def test_review_not_configured_503(tmp_path, up):
    e = Env(tmp_path, answers=AnswersConfig(up.client))
    r = review(e.sup)
    assert r.status_code == 503 and r.json()["error"]["code"] == "not_configured" and r.json()["error"]["message"] == "Reviews are not configured on this server."
    assert up.seen == []


def test_writer_client_uses_the_write_token_file(tmp_path):
    from synapse.console.__main__ import answers_config
    read, write = tmp_path / "r", tmp_path / "w"
    for f, c in ((read, "r"), (write, "w")):
        f.write_text(c * 48)
        f.chmod(0o600)
    env = {"CONSOLE_KNOWLEDGE_URL": "http://knowledge:8802", "CONSOLE_KNOWLEDGE_TOKEN_FILE": str(read), "CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE": str(write)}
    cfg = answers_config(env)
    assert cfg.writer.headers["authorization"] == "Bearer " + "w" * 48 and cfg.client.headers["authorization"] == "Bearer " + "r" * 48
    assert answers_config({**env, "CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE": ""}).writer is None


def test_review_note_never_in_a_422_or_the_logs(renv, wr, caplog):
    marker = "zqxnotemarker"
    caplog.set_level("DEBUG")
    for bad in ({"verdict": "correct", "note": marker + "x" * 500}, {"verdict": "correct", "note": marker, "extra": 1}, {"verdict": "maybe", "note": marker}):
        r = review(renv.sup, bad)
        assert r.status_code == 422 and marker not in r.text
    assert review(renv.sup, {"verdict": "correct", "note": marker}).status_code == 200
    wr.boom = httpx.ConnectError("x")
    assert review(renv.sup, {"verdict": "correct", "note": marker}).status_code == 503
    assert marker not in caplog.text

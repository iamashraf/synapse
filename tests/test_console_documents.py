"""Documents routes through the real app: admin only, CSRF, confirm, audit (attempt + result, no text), masking, dropped keys, fixed 503s."""
import base64
import json
import types

import httpx
import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Env
from synapse.console.documents_api import UNKNOWN, DocumentsConfig
from synapse.console.routes_table import ROLE_PERMISSIONS

SHA = "a" * 64
ITEM = {"id": "wire-fees", "title": "Wire fees", "audience": "verified", "effective_date": "2026-11-17", "chars": 60, "sha256": SHA, "status": "draft", "builtin": False, "tags": []}
DETAIL = {**ITEM, "approved_by": "draft", "sections": 1, "preview": "An outbound wire costs forty two pounds.", "withdrawn_by": None, "withdrawn_at": None, "superseded_by": None}
UPLOADED = {**DETAIL, "upload_sha256": "b" * 64, "upload_bytes": 55}
BODY = {"filename": "wire-fees.md", "content_b64": base64.b64encode(b"# Wire fees\n\ntext").decode(), "audience": "verified"}


class Upstream:
    def __init__(self):
        self.seen, self.routes, self.boom = [], {}, None
        self.client = httpx.AsyncClient(base_url="http://knowledge", transport=httpx.MockTransport(self))

    def __call__(self, req):
        self.seen.append(req)
        if self.boom:
            raise self.boom
        status, body = self.routes.get((req.method, req.url.path), (404, {"detail": "not found"}))
        return httpx.Response(status, content=body if isinstance(body, bytes) else json.dumps(body))


@pytest.fixture
def up():
    u = Upstream()
    u.routes = {("GET", "/documents"): (200, {"documents": [ITEM]}), ("GET", "/documents/wire-fees"): (200, DETAIL),
                ("POST", "/documents"): (200, UPLOADED), ("POST", "/documents/wire-fees/approve"): (200, {**DETAIL, "status": "approved", "approved_by": "ad"}),
                ("DELETE", "/documents/wire-fees"): (200, {"rejected": True})}
    return u


@pytest.fixture
def env(tmp_path, up):
    e = Env(tmp_path, documents=DocumentsConfig(up.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    e.root_client = e.session("root")
    return e


def rows(e):
    return [r for r in e.audit.rows if r["action"].startswith("document.")]


def post(c, path="/api/documents", body=BODY, headers=True):
    return c.post(path, json=body, headers=c.h if headers else {})


APPROVE = {"confirm": True, "confirm_id": "wire-fees"}
WD = "/api/documents/wire-fees/withdraw"
WITHDRAWN = {**DETAIL, "status": "approved", "approved_by": "ad"} | {"status": "withdrawn", "withdrawn_by": "alice", "withdrawn_at": "2026-11-25T10:00:00Z"}


# ---- grants -------------------------------------------------------------------------------------------------------

def test_the_grants_are_admin_only():
    assert [r for r, p in ROLE_PERMISSIONS.items() if "document.approve" in p] == ["admin"]
    assert [r for r, p in ROLE_PERMISSIONS.items() if "document.withdraw" in p] == ["admin"]
    assert [r for r, p in ROLE_PERMISSIONS.items() if "document.read" in p] == ["admin"]


def test_every_other_role_is_refused_before_knowledge_is_called(env, up):
    n = len(up.seen)
    for c in (env.sup, env.agent, env.root_client):
        assert c.get("/api/documents").status_code == 403 and c.get("/api/documents/wire-fees").status_code == 403
        assert post(c).status_code == 403 and post(c, "/api/documents/wire-fees/approve", APPROVE).status_code == 403
        assert c.delete("/api/documents/wire-fees", headers=c.h).status_code == 403
        assert post(c, WD, APPROVE).status_code == 403
    anon = TestClient(env.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    assert anon.get("/api/documents").status_code == 401 and anon.post("/api/documents", json=BODY).status_code == 401
    assert anon.post(WD, json=APPROVE).status_code == 401
    gone = env.session("alice")
    old, h = dict(gone.cookies), gone.h
    assert gone.post("/api/logout", headers=h).status_code == 204
    stale = TestClient(env.app, base_url=ORIGIN, headers={"Origin": ORIGIN}, raise_server_exceptions=False)
    stale.cookies.update(old)
    assert stale.post(WD, json=APPROVE, headers=h).status_code == 401   # an ended session
    assert len(up.seen) == n and {r["outcome"] for r in rows(env)} == {"denied"}


def test_nav_follows_the_grant(env):
    for who, has in ((env.admin, True), (env.sup, False), (env.agent, False), (env.root_client, False)):
        me = who.get("/api/me").json()
        assert ("document.read" in me["permissions"]) is has
        assert any(n["id"] == "documents" and n["path"] == "/knowledge/documents" for n in me["nav"]) is has


def test_csrf_is_required_on_every_write(env, up):
    n = len(up.seen)
    assert post(env.admin, headers=False).status_code == 403
    assert post(env.admin, "/api/documents/wire-fees/approve", APPROVE, headers=False).status_code == 403
    assert env.admin.delete("/api/documents/wire-fees").status_code == 403
    assert post(env.admin, WD, APPROVE, headers=False).status_code == 403
    assert len(up.seen) == n


# ---- reads --------------------------------------------------------------------------------------------------------

def test_list_and_detail_exact(env, up):
    assert env.admin.get("/api/documents").json() == {"documents": [ITEM]}
    assert env.admin.get("/api/documents/wire-fees").json() == DETAIL
    assert not up.seen[-1].content and "authorization" not in up.seen[-1].headers and "cookie" not in up.seen[-1].headers
    assert rows(env) == []   # reads write no row


def test_unknown_keys_dropped_and_text_masked(env, up):
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "token": "secret-tok", "preview": "card 4111 1111 1111 1111 pin 4821", "title": "Doc 4111111111111111"})
    t = env.admin.get("/api/documents/wire-fees").text
    for s in ("secret-tok", "4111 1111 1111 1111", "4111111111111111", "4821"):
        assert s not in t


def test_a_year_in_a_title_or_preview_stays_readable_and_secrets_around_it_do_not(env, up):
    up.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "title": "Card fees (2025 edition, superseded)"}]})
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "title": "Card fees (PIN 2025)", "preview": "replace the 2025 edition.\ncard ending 1985, 4111 1111 1111 1111\nthe 2024 card ending 2023"})
    assert env.admin.get("/api/documents").json()["documents"][0]["title"] == "Card fees (2025 edition, superseded)"
    d = env.admin.get("/api/documents/wire-fees").json()
    assert d["title"] == "Card fees (PIN [number withheld])"
    assert d["preview"].startswith("replace the 2025 edition.\n") and "1985" not in d["preview"] and "4111" not in d["preview"]
    assert "2024" not in d["preview"] and "2023" not in d["preview"]  # a line with a card run keeps every number withheld (failing safe)


def test_bad_ids_are_404_without_calling_upstream(env, up):
    n = len(up.seen)
    for bad in ("..%2Fx", "A", "x" * 60, "a.b", "%00"):
        assert env.admin.get(f"/api/documents/{bad}").status_code in (404, 422)
    assert len(up.seen) == n


def test_answer_for_another_document_is_never_shown(env, up):
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "id": "other-doc"})
    assert env.admin.get("/api/documents/wire-fees").status_code == 503


# ---- upload --------------------------------------------------------------------------------------------------------

def test_upload_forwards_and_audits_hash_not_text(env, up):
    r = post(env.admin)
    assert r.status_code == 200 and r.json() == UPLOADED
    sent = json.loads(up.seen[-1].content)
    assert sent == BODY and up.seen[-1].url.path == "/documents"
    rs = rows(env)
    assert [(x["action"], x["outcome"]) for x in rs] == [("document.upload", "attempt"), ("document.upload", "success")]
    assert rs[1]["resource"] == "document:wire-fees:" + "b" * 16 and "Wire fees" not in json.dumps(rs) and BODY["content_b64"] not in json.dumps(rs)


@pytest.mark.parametrize("bad", [{**BODY, "filename": n} for n in ("../x.md", "a/b.md", "Wire.md", "x.exe", "x\x00.md", "a" * 70 + ".md", "x.md ")]
                         + [{**BODY, "audience": "all"}, {**BODY, "extra": 1}, {**BODY, "content_b64": ""}, {"filename": "a.md"}])
def test_upload_validation_is_422_before_upstream(env, up, bad):
    n = len(up.seen)
    r = post(env.admin, body=bad)
    assert r.status_code == 422 and len(up.seen) == n
    assert "x.exe" not in r.text and "secret" not in r.text


def test_refusals_map_to_fixed_messages_and_registered_reasons(env, up):
    for reason in ("invalid name", "too large", "encrypted", "corrupt", "invalid document", "already exists", "timeout", "weird new reason with secret 4821"):
        up.routes[("POST", "/documents")] = (422, {"detail": reason})
        r = post(env.admin)
        assert r.status_code == 422 and r.json()["error"]["code"] == "document_refused" and "4821" not in r.text
    assert rows(env)[-1]["outcome"] == "failure" and rows(env)[-1]["reason"] == "refused"


def test_upload_is_rate_limited(env, up):
    codes = [post(env.admin).status_code for _ in range(12)]
    assert codes[:10] == [200] * 10 and codes[10:] == [429, 429]
    assert rows(env)[-1]["reason"] == "rate_limit" and len(up.seen) == 10


def test_big_upload_passes_the_body_cap_but_not_beyond(env):
    from synapse.console.documents_api import MAX_BODY
    big = {**BODY, "content_b64": "A" * 1_500_000}   # over the console's general 1 MiB cap
    assert post(env.admin, body=big).status_code == 200
    huge = {**BODY, "content_b64": "A" * (MAX_BODY + 10)}
    assert post(env.admin, body=huge).status_code in (413, 422)
    other = post(env.admin, "/api/documents/wire-fees/approve", {**APPROVE, "confirm_id": "A" * 1_200_000})
    assert other.status_code == 413   # no other route got the wider cap


# ---- approve / reject ---------------------------------------------------------------------------------------------

def test_approve_needs_the_typed_name(env, up):
    n = len(up.seen)
    for body in ({"confirm": True, "confirm_id": "other"}, {"confirm": False, "confirm_id": "wire-fees"}, {"confirm": 1, "confirm_id": "wire-fees"},
                 {"confirm": "true", "confirm_id": "wire-fees"}, {"confirm": True}, {}):
        assert post(env.admin, "/api/documents/wire-fees/approve", body).status_code == 422
    assert len(up.seen) == n and rows(env) == []


def test_approve_sends_the_session_user_as_approver_and_audits(env, up):
    r = post(env.admin, "/api/documents/wire-fees/approve", APPROVE)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    sent = json.loads(up.seen[-1].content)
    assert sent == {"approved_by": "alice"}   # the session user's name, lowercased
    assert [(x["action"], x["outcome"]) for x in rows(env)] == [("document.approve", "attempt"), ("document.approve", "success")]
    assert rows(env)[-1]["reason"] == "approved"


def test_approver_is_never_taken_from_the_request(env, up):
    r = post(env.admin, "/api/documents/wire-fees/approve", {**APPROVE, "approved_by": "someone"})
    assert r.status_code == 422


def test_approve_unknown_is_404_and_audited(env, up):
    up.routes[("POST", "/documents/wire-fees/approve")] = (404, {"detail": "not found"})
    r = post(env.admin, "/api/documents/wire-fees/approve", APPROVE)
    assert r.status_code == 404 and rows(env)[-1]["outcome"] == "failure" and rows(env)[-1]["reason"] == "not found"


def test_reject(env, up):
    r = env.admin.delete("/api/documents/wire-fees", headers=env.admin.h)
    assert r.status_code == 200 and r.json() == {"rejected": True} and up.seen[-1].method == "DELETE"
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env)] == [("document.reject", "attempt", "ok"), ("document.reject", "success", "rejected")]


# ---- failures -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fail", ["boom", "status", "shape", "big"])
def test_upstream_failure_is_one_fixed_503(env, up, fail):
    if fail == "boom":
        up.boom = httpx.ConnectError("secret-host")
    elif fail == "status":
        up.routes = {k: (500, {"detail": "secret-internals"}) for k in up.routes}
    elif fail == "shape":
        up.routes = {k: (200, {"unexpected": "secret-internals"}) for k in up.routes}
    else:
        up.routes = {k: (200, b"x" * 600_000) for k in up.routes}
    assert env.admin.get("/api/documents").json()["error"]["code"] == "dependency_down"
    for r in (post(env.admin), post(env.admin, "/api/documents/wire-fees/approve", APPROVE),
              env.admin.delete("/api/documents/wire-fees", headers=env.admin.h)):
        code = "outcome_unknown" if fail in ("shape", "big") else "dependency_down"   # a 200 says the write probably happened
        assert r.status_code == 503 and "secret" not in r.text and r.json()["error"]["code"] == code


def test_not_configured_is_503(tmp_path):
    e = Env(tmp_path)
    assert e.admin.get("/api/documents").status_code == 503 and post(e.admin).status_code == 503
    assert all(x["outcome"] != "success" for x in rows(e))


def test_audit_failure_stops_the_write_before_upstream(env, up):
    env.audit.fail = True
    n = len(up.seen)
    assert post(env.admin).status_code == 503 and post(env.admin, "/api/documents/wire-fees/approve", APPROVE).status_code == 503
    assert len(up.seen) == n


def test_documents_config_needs_both_url_and_token_file(tmp_path):
    from synapse.console.__main__ import documents_config
    assert documents_config({}).client is None and documents_config({"CONSOLE_KNOWLEDGE_URL": "http://k"}).client is None
    f = tmp_path / "t"
    f.write_text("k" * 40)
    f.chmod(0o600)
    c = documents_config({"CONSOLE_KNOWLEDGE_URL": "http://k:1", "CONSOLE_KNOWLEDGE_WRITE_TOKEN_FILE": str(f)}).client
    assert c.headers["authorization"] == "Bearer " + "k" * 40


def test_a_timeout_on_a_write_is_outcome_unknown_never_nothing_changed(env, up):
    up.boom = httpx.ReadTimeout("slow")
    for r in (post(env.admin), post(env.admin, "/api/documents/wire-fees/approve", APPROVE), env.admin.delete("/api/documents/wire-fees", headers=env.admin.h)):
        assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown"
        assert "not known" in r.text and "Nothing was changed" not in r.text
    assert {x["reason"] for x in rows(env) if x["outcome"] == "failure"} == {"outcome unknown"}
    assert env.admin.get("/api/documents").json()["error"]["code"] == "dependency_down"   # a read timeout is just down


def test_reject_is_rate_limited(env, up):
    codes = [env.admin.delete("/api/documents/wire-fees", headers=env.admin.h).status_code for _ in range(12)]
    assert codes[10:] == [429, 429]


# ---- withdraw -----------------------------------------------------------------------------------------------------

def test_list_accepts_withdrawn_rows(env, up):   # knowledge may send `withdrawn` before the console knows it: never a 503 list
    up.routes[("GET", "/documents")] = (200, {"documents": [ITEM, {**ITEM, "id": "old-fees", "status": "withdrawn"}]})
    up.routes[("GET", "/documents/wire-fees")] = (200, WITHDRAWN)
    r = env.admin.get("/api/documents")
    assert r.status_code == 200 and [d["status"] for d in r.json()["documents"]] == ["draft", "withdrawn"]
    assert env.admin.get("/api/documents/wire-fees").json() == WITHDRAWN
    up.routes[("GET", "/documents/wire-fees")] = (200, {**WITHDRAWN, "withdrawn_by": None, "withdrawn_at": None})   # sidecar unreadable
    r = env.admin.get("/api/documents/wire-fees")
    assert r.status_code == 200 and r.json()["withdrawn_by"] is None and r.json()["withdrawn_at"] is None


@pytest.fixture
def wup(up):
    up.routes[("POST", "/documents/wire-fees/withdraw")] = (200, WITHDRAWN)
    return up


def test_withdraw_needs_typed_name(env, wup):
    n = len(wup.seen)
    for body in ({"confirm": True, "confirm_id": "other"}, {"confirm": False, "confirm_id": "wire-fees"}, {"confirm": 1, "confirm_id": "wire-fees"},
                 {"confirm": "true", "confirm_id": "wire-fees"}, {"confirm": True}, {}, {**APPROVE, "withdrawn_by": "someone"}):
        assert post(env.admin, WD, body).status_code == 422
    r = post(env.admin, WD, {"confirm": False, "confirm_id": "wire-fees"})
    assert r.json()["error"] == {**r.json()["error"], "code": "not_confirmed", "message": "Type the document name to confirm."}
    for bad in ("A", "a.b", "x" * 60):
        assert post(env.admin, f"/api/documents/{bad}/withdraw", {"confirm": True, "confirm_id": bad}).status_code == 404
    assert len(wup.seen) == n and rows(env) == []


def test_withdraw_audit_rows(env, wup, caplog):
    caplog.set_level("DEBUG")
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 200 and r.json() == WITHDRAWN
    assert wup.seen[-1].url.path == "/documents/wire-fees/withdraw" and json.loads(wup.seen[-1].content) == {"withdrawn_by": "alice"}
    rs = rows(env)
    assert [(x["action"], x["outcome"], x["reason"]) for x in rs] == [("document.withdraw", "attempt", "ok"), ("document.withdraw", "success", "withdrawn")]
    assert rs[0]["resource"] == "document:wire-fees" and rs[1]["resource"] == "document:wire-fees:" + "a" * 16
    for s in ("Wire fees", "forty two pounds"):
        assert s not in json.dumps(rs) and s not in caplog.text


def test_withdraw_in_use_message_and_audit_reason(env, wup):
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (422, {"detail": "in use"})
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 422 and r.json()["error"]["code"] == "document_refused"
    assert r.json()["error"]["message"] == "Another document points to this one as its replacement. Withdraw or change that document first."
    assert (rows(env)[-1]["outcome"], rows(env)[-1]["reason"]) == ("failure", "in use")
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (404, {"detail": "not found"})   # a draft, a bank document and an unknown id
    assert post(env.admin, WD, APPROVE).status_code == 404 and rows(env)[-1]["reason"] == "not found"


@pytest.mark.parametrize("body", [{**WITHDRAWN, "status": "approved"}, {**WITHDRAWN, "id": "other-doc"}, {"unexpected": "secret"}, [1]])
def test_withdraw_wrong_status_from_upstream_503(env, wup, body):   # knowledge said 200: the withdraw probably happened
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (200, body)
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and "secret" not in r.text
    assert (rows(env)[-1]["outcome"], rows(env)[-1]["reason"]) == ("failure", "outcome unknown")


def test_withdraw_rollback_failed_says_withdrawn_and_shows_after_refresh(env, wup, caplog):
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (503, {"detail": "rollback failed"})
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "withdrawn_needs_attention"
    assert r.json()["error"]["message"] == "The document is withdrawn, but the service needs attention."
    assert [(x["outcome"], x["reason"]) for x in rows(env)] == [("attempt", "ok"), ("failure", "rollback failed")]
    assert rows(env)[-1]["resource"] == "document:wire-fees"
    wup.routes[("GET", "/documents/wire-fees")] = (200, WITHDRAWN)
    wup.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "status": "withdrawn"}]})
    assert env.admin.get("/api/documents/wire-fees").json()["status"] == "withdrawn"
    assert env.admin.get("/api/documents").json()["documents"][0]["status"] == "withdrawn"
    assert "Wire fees" not in caplog.text


@pytest.mark.parametrize("body", [{"detail": "write failed"}, {"detail": "not configured"}, {"detail": "secret-internals"}, b"secret not json", [1],
                                  {"detail": "rollback failed", "x": 1}, {"detail": "not rollback failed"}])
def test_withdraw_other_503_is_down_and_write_failed(env, wup, body):
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (503, body)
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and "secret" not in r.text
    assert rows(env)[-1]["reason"] == "write failed"


def test_withdraw_500_is_down(env, wup):
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (500, {"detail": "rollback failed"})   # only a 503 says it
    r = post(env.admin, WD, APPROVE)
    assert r.json()["error"]["code"] == "dependency_down" and rows(env)[-1]["reason"] == "write failed"


def test_withdraw_timeout_outcome_unknown(env, wup):
    wup.boom = httpx.ReadTimeout("slow")
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and "Nothing was changed" not in r.text
    assert rows(env)[-1]["reason"] == "outcome unknown"


def test_withdraw_rate_limit_shared(env, wup):
    assert [post(env.admin, "/api/documents/wire-fees/approve", APPROVE).status_code for _ in range(10)] == [200] * 10
    n = len(wup.seen)
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 429 and r.json()["error"]["message"] == "Too many document actions. Try again in a minute."
    assert len(wup.seen) == n and (rows(env)[-1]["action"], rows(env)[-1]["outcome"], rows(env)[-1]["reason"]) == ("document.withdraw", "denied", "rate_limit")


def test_withdraw_audit_failure_stops_before_upstream(env, wup):
    env.audit.fail = True
    n = len(wup.seen)
    assert post(env.admin, WD, APPROVE).status_code == 503 and len(wup.seen) == n


BAD_200 = [b"x" * 600_000, b"secret not json", {"unexpected": "secret"}]


def unknown(e, r, action):
    assert r.status_code == 503 and r.json()["error"] == {**r.json()["error"], "code": "outcome_unknown", "message": UNKNOWN} and "secret" not in r.text
    assert (rows(e)[-1]["action"], rows(e)[-1]["outcome"], rows(e)[-1]["reason"]) == (action, "failure", "outcome unknown")


@pytest.mark.parametrize("body", BAD_200)
def test_upload_bad_200_is_outcome_unknown(env, up, body):
    up.routes[("POST", "/documents")] = (200, body)
    unknown(env, post(env.admin), "document.upload")


@pytest.mark.parametrize("body", BAD_200)
def test_approve_bad_200_is_outcome_unknown(env, up, body):
    up.routes[("POST", "/documents/wire-fees/approve")] = (200, body)
    unknown(env, post(env.admin, "/api/documents/wire-fees/approve", APPROVE), "document.approve")


@pytest.mark.parametrize("body", BAD_200 + [{"rejected": False}])
def test_reject_bad_200_is_outcome_unknown(env, up, body):
    up.routes[("DELETE", "/documents/wire-fees")] = (200, body)
    unknown(env, env.admin.delete("/api/documents/wire-fees", headers=env.admin.h), "document.reject")


@pytest.mark.parametrize("body", BAD_200)
def test_withdraw_bad_200_is_outcome_unknown(env, wup, body):
    wup.routes[("POST", "/documents/wire-fees/withdraw")] = (200, body)
    unknown(env, post(env.admin, WD, APPROVE), "document.withdraw")


def test_withdraw_has_its_own_limit_of_3(env, wup):
    assert [post(env.admin, WD, APPROVE).status_code for _ in range(3)] == [200] * 3
    n = len(wup.seen)
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 429 and r.json()["error"]["message"] == "Too many withdrawals. Try again in a minute."
    assert len(wup.seen) == n and (rows(env)[-1]["action"], rows(env)[-1]["outcome"], rows(env)[-1]["reason"]) == ("document.withdraw", "denied", "rate_limit")
    assert post(env.admin, "/api/documents/wire-fees/approve", APPROVE).status_code == 200   # the other document actions still answer


def test_withdraw_refused_by_the_shared_limit_spends_none_of_the_3(wup, monkeypatch, tmp_path):
    now = [1000.0]
    monkeypatch.setattr("synapse.console.documents_api.time", types.SimpleNamespace(time=lambda: now[0]))
    admin = Env(tmp_path, documents=DocumentsConfig(wup.client)).admin
    assert [post(admin, "/api/documents/wire-fees/approve", APPROVE).status_code for _ in range(10)] == [200] * 10
    now[0] += 40
    assert [post(admin, WD, APPROVE).status_code for _ in range(5)] == [429] * 5   # the shared limit refuses these
    now[0] += 21   # the approves have aged out, the refused withdrawals have not
    assert [post(admin, WD, APPROVE).status_code for _ in range(3)] == [200] * 3   # all 3 withdrawals are still there


def test_withdraw_limit_is_per_session(env, wup):
    other = env.session("alice")   # the same user, a second session: only a per-session key passes
    assert [post(env.admin, WD, APPROVE).status_code for _ in range(4)] == [200] * 3 + [429]
    assert [post(other, WD, APPROVE).status_code for _ in range(4)] == [200] * 3 + [429]   # a constant or per-user key would refuse the second session


def test_withdraw_needs_its_own_action_not_approve(env, wup, monkeypatch):
    monkeypatch.setitem(ROLE_PERMISSIONS, "admin", tuple(p for p in ROLE_PERMISSIONS["admin"] if p != "document.withdraw"))
    n = len(wup.seen)
    assert post(env.admin, WD, APPROVE).status_code == 403 and len(wup.seen) == n
    assert post(env.admin, "/api/documents/wire-fees/approve", APPROVE).status_code == 200

"""The documents API with the sync fields: what the console says about a document's trip to the providers, the audit rows for it, and the
refusals a provider's dry run adds. The text is fixed words and codes; a provider's own words never pass."""
import json

import pytest
from console_fixtures import PW, Env
from test_console_documents import APPROVE, DETAIL, ITEM, WD, WITHDRAWN, Upstream, post, rows

from synapse.console.documents_api import DocumentsConfig

SYNCED = {"state": "synced", "providers": [{"provider": "citetrail", "state": "synced", "code": None, "index_version": "v7"}]}
PENDING = {"state": "pending", "providers": [{"provider": "citetrail", "state": "pending", "code": "timeout", "index_version": None}]}
FAILED = {"state": "failed", "providers": [{"provider": "citetrail", "state": "failed", "code": "too_large", "index_version": None}]}
READ_ONLY = {"state": "read_only", "providers": [{"provider": "citetrail", "state": "read_only", "code": None, "index_version": None}]}


@pytest.fixture
def up():
    u = Upstream()
    u.routes = {("GET", "/documents"): (200, {"documents": [ITEM]}), ("GET", "/documents/wire-fees"): (200, DETAIL),
                ("POST", "/documents/wire-fees/approve"): (200, {**DETAIL, "status": "approved", "approved_by": "ad", "sync": SYNCED}),
                ("POST", "/documents/wire-fees/withdraw"): (200, {**WITHDRAWN, "sync": SYNCED})}
    return u


@pytest.fixture
def env(tmp_path, up):
    e = Env(tmp_path, documents=DocumentsConfig(up.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    return e


def sync_rows(e):
    return [(r["resource"], r["outcome"], r["reason"]) for r in rows(e) if r["action"] == "document.sync"]


@pytest.mark.parametrize("sync,outcome,reason", [(SYNCED, "success", "synced"), (PENDING, "pending", "sync_pending"), (FAILED, "failure", "sync_failed"), (READ_ONLY, "success", "read_only")])
def test_approve_returns_the_sync_and_audits_one_row_per_provider(env, up, sync, outcome, reason):
    up.routes[("POST", "/documents/wire-fees/approve")] = (200, {**DETAIL, "status": "approved", "approved_by": "ad", "sync": sync})
    r = post(env.admin, "/api/documents/wire-fees/approve", APPROVE)
    assert r.status_code == 200 and r.json()["sync"] == sync
    assert sync_rows(env) == [("document:wire-fees:citetrail", outcome, reason)]


def test_withdraw_returns_the_sync_and_audits_it(env, up):
    r = post(env.admin, WD, APPROVE)
    assert r.status_code == 200 and r.json()["sync"] == SYNCED and sync_rows(env) == [("document:wire-fees:citetrail", "success", "synced")]


def test_the_audit_rows_hold_ids_and_codes_never_text(env, up):
    post(env.admin, "/api/documents/wire-fees/approve", APPROVE)
    text = json.dumps(rows(env))
    assert "forty two pounds" not in text and "Wire fees" not in text


def test_the_list_and_the_detail_carry_the_sync(env, up):
    up.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "status": "approved", "sync": PENDING}]})
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "status": "approved", "sync": FAILED})
    assert env.admin.get("/api/documents").json()["documents"][0]["sync"] == PENDING
    assert env.admin.get("/api/documents/wire-fees").json()["sync"] == FAILED


def test_an_older_knowledge_service_with_no_sync_field_reads_as_none(env, up):
    plain = {k: v for k, v in ITEM.items() if k != "sync"}
    up.routes[("GET", "/documents")] = (200, {"documents": [plain]})
    assert env.admin.get("/api/documents").json()["documents"][0]["sync"] == {"state": "none", "providers": []}


@pytest.mark.parametrize("bad", [
    {"state": "synced", "providers": [{"provider": "x", "state": "synced", "code": "Bearer secret-tok 4111", "index_version": None}]},
    {"state": "synced", "providers": [{"provider": "has space", "state": "synced"}]},
    {"state": "synced", "providers": [{"provider": "x", "state": "synced", "index_version": "v1 \n injected"}]},
    {"state": "maybe", "providers": []},
    {"state": "synced", "providers": [{"provider": "p%d" % i, "state": "synced"} for i in range(9)]},
])
def test_a_provider_word_that_is_not_a_fixed_code_never_reaches_the_page(env, up, bad):
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "sync": bad})
    r = env.admin.get("/api/documents/wire-fees")
    assert r.status_code == 503 and "secret-tok" not in r.text and "4111" not in r.text


@pytest.mark.parametrize("detail,message,audit", [
    ("provider refused", "document provider would not accept", "refused"),
    ("provider too large", "limits how long", "too large"),
    ("provider label", "does not accept this audience", "refused"),
])
def test_an_upload_a_provider_would_refuse_is_a_422_with_its_own_words_and_an_audit_row(env, up, detail, message, audit):
    up.routes[("POST", "/documents")] = (422, {"detail": detail})
    r = post(env.admin)
    err = r.json()["error"]
    assert r.status_code == 422 and err["code"] == "document_refused" and message in err["message"]
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env)] == [("document.upload", "attempt", "ok"), ("document.upload", "failure", audit)]


def test_every_sync_reason_is_a_closed_console_code_and_a_registered_chain_reason():
    from synapse.audit.reasons import registered
    from synapse.console.audit import REASONS
    from synapse.console.documents_sync import EVENT_REASONS, SYNC_REASONS
    assert all(r in REASONS and registered(r) for r in SYNC_REASONS.values())
    assert all(r in REASONS for r in EVENT_REASONS.values())   # the drain's rows go to the console audit file, whose set is this one

"""The console's purge route: admin only, a dry run first, the typed name for the real one, a fixed refusal for each knowledge answer, audit rows with ids only."""
import json

import pytest
from console_fixtures import PW, Env
from test_console_documents import DETAIL, ITEM, Upstream, post, rows

from synapse.console.documents_api import DocumentsConfig
from synapse.console.routes_table import ROLE_PERMISSIONS

PURGE = "/api/documents/wire-fees/purge"
DRY = {"id": "wire-fees", "ready": True, "manual": ["citesearch"], "host": {"files": 1, "answers": 2, "answers_scrubbed": False},
       "providers": [{"provider": "citetrail", "state": "pending", "purge_complete_days": 3, "artifacts": [{"store": "index", "count": 4}], "editions": ["wire-fees"],
                      "caches": [{"store": "query_cache", "count": 2}], "backup_retention_days": 35, "error": None}]}
DONE = {"id": "wire-fees", "purged": True, "purge_request_id": "pr-00000001", "reason": "retention", "purged_at": "2026-12-23T10:00:00Z", "manual": [],
        "providers": [{"provider": "citetrail", "state": "complete", "code": None, "stores": {"index": "erased", "backups": "hidden"}, "backups_expire_on": "2027-01-27"}]}
REAL = {"reason": "retention", "confirm": True, "confirm_id": "wire-fees", "purge_request_id": "pr-00000001"}


@pytest.fixture
def up():
    u = Upstream()
    u.routes = {("GET", "/documents/wire-fees"): (200, DETAIL), ("POST", "/documents/wire-fees/purge"): (200, DONE)}
    return u


@pytest.fixture
def env(tmp_path, up):
    e = Env(tmp_path, documents=DocumentsConfig(up.client))
    e.app.state.ctx.users.add_user("root", PW, "superuser")
    return e


def purge_rows(e):
    return [(r["resource"], r["outcome"], r["reason"]) for r in rows(e) if r["action"] == "document.purge"]


def test_only_the_admin_holds_document_purge():
    assert [r for r, p in ROLE_PERMISSIONS.items() if "document.purge" in p] == ["admin"]


def test_every_other_role_is_refused_before_knowledge_is_called(env, up):
    n = len(up.seen)
    for c in (env.sup, env.agent):
        assert post(c, PURGE, REAL).status_code == 403
    assert len(up.seen) == n


def test_a_dry_run_needs_no_confirm_calls_knowledge_with_dry_run_and_returns_the_counts(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, DRY)
    r = post(env.admin, PURGE, {"reason": "erasure", "dry_run": True})
    assert r.status_code == 200 and r.json()["providers"][0]["artifacts"] == [{"store": "index", "count": 4}] and r.json()["manual"] == ["citesearch"]
    sent = json.loads(up.seen[-1].content)
    assert sent["dry_run"] is True and sent["reason"] == "erasure" and sent["approved_by"]
    assert purge_rows(env) == [("document:wire-fees:dry_run", "attempt", "ok"), ("document:wire-fees:dry_run", "success", "ok")]


@pytest.mark.parametrize("bad", [{"confirm": False}, {"confirm_id": "other"}, {"purge_request_id": None}])
def test_the_real_purge_needs_the_typed_name_and_a_request_id(env, up, bad):
    n = len(up.seen)
    r = post(env.admin, PURGE, {**REAL, **bad})
    assert r.status_code == 422 and len(up.seen) == n and purge_rows(env) == []


def test_a_real_purge_returns_each_providers_state_and_audits_attempt_and_result_with_ids_only(env, up):
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == 200 and r.json()["purged"] and r.json()["providers"][0]["stores"]["backups"] == "hidden"
    sent = json.loads(up.seen[-1].content)
    assert sent["purge_request_id"] == sent["audit_id"] == "pr-00000001" and sent["dry_run"] is False and sent["approved_by"]
    assert purge_rows(env) == [("document:wire-fees", "attempt", "ok"), ("document:wire-fees:pr-00000001", "success", "purged")]
    assert "forty two pounds" not in json.dumps(rows(env))


@pytest.mark.parametrize(("status", "detail", "http", "text"), [(409, "current", 409, "Withdraw it first"), (409, "withdraw_pending", 409, "confirmed the withdrawal"),
                                                              (409, "already_purged", 409, "already purged"), (503, "provider_unreachable", 503, "could not be reached"),
                                                              (404, "not_found", 404, "Nothing was found")])
def test_each_refusal_is_a_fixed_sentence_and_an_audit_failure(env, up, status, detail, http, text):
    up.routes[("POST", "/documents/wire-fees/purge")] = (status, {"detail": detail})
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == http and text in r.json()["error"]["message"] and purge_rows(env)[-1][1] == "failure"


def test_a_reply_off_the_schema_is_never_shown(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, {**DONE, "providers": [{**DONE["providers"][0], "stores": {"index": "this is a leaked line of text"}}]})
    assert post(env.admin, PURGE, REAL).status_code == 503


def test_the_list_and_detail_carry_purged_and_its_date(env, up):
    up.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "status": "purged", "purged_at": "2026-12-23T10:00:00Z"}]})
    assert env.admin.get("/api/documents").json()["documents"][0]["status"] == "purged"
    up.routes[("GET", "/documents/wire-fees/purge")] = (200, DONE)
    assert env.admin.get(PURGE).json()["purge_request_id"] == "pr-00000001"

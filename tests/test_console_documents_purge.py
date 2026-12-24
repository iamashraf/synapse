"""The console's purge route: admin only, a dry run first, the typed name for the real one, a fixed refusal for each knowledge answer, audit rows with ids only."""
import json
from pathlib import Path

import httpx
import pytest
from console_fixtures import PW, Env
from test_console_documents import DETAIL, ITEM, Upstream, post, rows

from synapse.console.documents_api import DocumentsConfig
from synapse.console.documents_purge import DryRunOut, PurgeOut
from synapse.console.routes_table import ROLE_PERMISSIONS

PURGE = "/api/documents/wire-fees/purge"
WIRE = json.loads((Path(__file__).parent.parent / "synapse/console/web/src/features/documents/purgeWire.json").read_text())   # the screen's parser test reads the same file
DRY, DONE = WIRE["dry"], WIRE["done"]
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
    assert purge_rows(env) == [("document:wire-fees", "attempt", "ok"), ("document:wire-fees:pr-00000001", "success", "purged_retention")]
    assert "forty two pounds" not in json.dumps(rows(env))


@pytest.mark.parametrize(("status", "detail", "http", "text"), [(409, "current", 409, "Withdraw it first"), (409, "withdraw_pending", 409, "confirmed the withdrawal"),
                                                              (409, "already_purged", 409, "already purged"), (503, "provider_unreachable", 503, "could not be reached"),
                                                              (404, "not_found", 404, "Nothing was found"), (409, "sync_conflict", 409, "sync conflict")])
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


def test_a_replayed_purge_writes_no_second_success_row(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, {**DONE, "replayed": True})
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == 200 and r.json()["replayed"] is True
    assert purge_rows(env) == [("document:wire-fees", "attempt", "ok")]


def test_the_wire_file_the_screen_parses_is_exactly_what_the_models_send():
    assert DryRunOut.model_validate(DRY).model_dump() == DRY and PurgeOut.model_validate(DONE).model_dump() == DONE


def test_overdue_and_the_newer_requested_at_name_pass_through(env, up):
    sent = {**DONE, "requested_at": DONE["purged_at"], "providers": [{**DONE["providers"][0], "overdue": True}]}
    del sent["purged_at"]
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, sent)
    out = post(env.admin, PURGE, REAL).json()
    assert out["providers"][0]["overdue"] is True and out["purged_at"] == "2026-12-23T10:00:00Z"


def test_a_window_up_to_36500_days_is_shown_for_both_numbers(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, DRY | {"providers": [{**DRY["providers"][0], "purge_complete_days": 36500, "backup_retention_days": 36500}]})
    assert post(env.admin, PURGE, {"reason": "retention", "dry_run": True}).status_code == 200


def test_a_real_purge_whose_answer_is_off_is_outcome_unknown_and_audited(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, {**DONE, "providers": [{**DONE["providers"][0], "stores": {"index": "leaked text"}}]})
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and "Nothing was changed" not in r.json()["error"]["message"]
    assert purge_rows(env)[-1] == ("document:wire-fees", "failure", "outcome unknown")


@pytest.mark.parametrize("wrong", [{"id": "other-doc"}, {"purged": False}])
def test_a_real_purge_answer_for_another_document_or_not_purged_is_outcome_unknown(env, up, wrong):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, {**DONE, **wrong})
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and purge_rows(env)[-1][1:] == ("failure", "outcome unknown")


def test_a_timeout_is_audited_as_outcome_unknown(env, up):
    up.boom = httpx.ReadTimeout("slow")
    r = post(env.admin, PURGE, REAL)
    assert r.json()["error"]["code"] == "outcome_unknown" and purge_rows(env)[-1] == ("document:wire-fees", "failure", "outcome unknown")


def test_a_validation_422_with_a_list_detail_is_a_refusal_not_a_crash(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (422, {"detail": [{"loc": ["body"], "msg": "x"}]})
    r = post(env.admin, PURGE, REAL)
    assert r.status_code == 422 and r.json()["error"]["code"] == "purge_refused" and purge_rows(env)[-1][1] == "failure"


@pytest.mark.parametrize(("status", "detail", "why"), [(404, "not_found", "not found"), (503, "provider_unreachable", "provider_unreachable"), (409, "current", "purge_refused")])
def test_refusals_are_audited_by_kind(env, up, status, detail, why):
    up.routes[("POST", "/documents/wire-fees/purge")] = (status, {"detail": detail})
    post(env.admin, PURGE, REAL)
    assert purge_rows(env)[-1] == ("document:wire-fees", "failure", why)


@pytest.mark.parametrize("reason", ["retention", "erasure", "legal", "mistake"])
def test_the_audit_row_carries_the_purge_reason(env, up, reason):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, DONE | {"reason": reason})
    post(env.admin, PURGE, REAL | {"reason": reason})
    assert purge_rows(env)[-1][2] == f"purged_{reason}"


def test_dry_runs_do_not_spend_the_real_purges_budget(env, up):
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, DRY)
    assert all(post(env.admin, PURGE, {"reason": "retention", "dry_run": True}).status_code == 200 for _ in range(12))
    up.routes[("POST", "/documents/wire-fees/purge")] = (200, DONE)
    assert post(env.admin, PURGE, REAL).status_code == 200


def test_the_purge_status_for_another_document_is_never_shown(env, up):
    up.routes[("GET", "/documents/wire-fees/purge")] = (200, DONE | {"id": "other-doc"})
    assert env.admin.get(PURGE).status_code == 503


def test_a_confirm_name_over_the_id_limit_is_refused_by_the_model(env):
    assert post(env.admin, PURGE, REAL | {"confirm_id": "x" * 42}).status_code == 422

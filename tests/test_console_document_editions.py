"""Console side of K1 (new edition, ADR 0112) and K2 (tags on upload, ADR 0111)."""
import json

import pytest
from test_console_documents import APPROVE, BODY, DETAIL, ITEM, UPLOADED, env, post, rows, up  # noqa: F401  (fixtures)

from synapse.console.routes_table import ROLE_PERMISSIONS
from synapse.knowledge.passages import DOMAIN_TAGS

AP = "/api/documents/wire-fees/approve"
EDITION = {**APPROVE, "supersedes": "old-fees"}
APPROVED = {**DETAIL, "status": "approved", "approved_by": "alice"}


@pytest.fixture
def eup(up):  # noqa: F811
    up.routes[("POST", "/documents/wire-fees/approve")] = (200, APPROVED)
    return up


# ---- K2 tags -------------------------------------------------------------------------------------------------------

def test_the_console_tag_set_is_the_knowledge_set():
    from synapse.console.documents_api import TAGS
    assert set(TAGS) == DOMAIN_TAGS


def test_upload_forwards_tags_and_shows_them(env, up):  # noqa: F811
    up.routes[("POST", "/documents")] = (200, {**UPLOADED, "tags": ["lending", "mortgages"]})
    up.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "tags": ["lending"]}]})
    r = post(env.admin, body={**BODY, "tags": ["mortgages", "lending"]})
    assert r.status_code == 200 and r.json()["tags"] == ["lending", "mortgages"]
    assert json.loads(up.seen[-1].content) == {**BODY, "tags": ["mortgages", "lending"]}
    assert env.admin.get("/api/documents").json()["documents"][0]["tags"] == ["lending"]


def test_an_upload_without_tags_sends_none_and_an_older_service_reads_as_untagged(env, up):  # noqa: F811
    up.routes[("GET", "/documents")] = (200, {"documents": [{k: v for k, v in ITEM.items() if k != "tags"}]})
    assert post(env.admin).status_code == 200
    assert "tags" not in json.loads(up.seen[-1].content)   # a service without the field still accepts it (extra=forbid)
    assert env.admin.get("/api/documents").json()["documents"][0]["tags"] == []


@pytest.mark.parametrize("tags", [["loans"], ["Lending"], "lending", [1], ["lending\nscope: x"], ["lending"] * 11, None])
def test_a_tag_outside_the_set_is_422_before_upstream(env, up, tags):  # noqa: F811
    n = len(up.seen)
    assert post(env.admin, body={**BODY, "tags": tags}).status_code == 422 and len(up.seen) == n and rows(env) == []


def test_an_unknown_tag_from_upstream_is_never_shown(env, up):  # noqa: F811
    up.routes[("GET", "/documents")] = (200, {"documents": [{**ITEM, "tags": ["secret-4821"]}]})
    r = env.admin.get("/api/documents")
    assert r.status_code == 503 and "4821" not in r.text


# ---- K1 new edition ------------------------------------------------------------------------------------------------

def test_an_edition_forwards_supersedes_and_audits_both_documents(env, eup):
    r = post(env.admin, AP, EDITION)
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert json.loads(eup.seen[-1].content) == {"approved_by": "alice", "supersedes": "old-fees"}
    got = [(x["action"], x["resource"].split(":")[1], x["outcome"], x["reason"]) for x in rows(env)]
    assert got == [("document.approve", "wire-fees", "attempt", "ok"), ("document.withdraw", "old-fees", "attempt", "ok"),
                   ("document.approve", "wire-fees", "success", "approved"), ("document.withdraw", "old-fees", "success", "superseded")]


def test_a_plain_approve_sends_no_supersedes_and_writes_no_withdraw_row(env, eup):
    assert post(env.admin, AP, APPROVE).status_code == 200
    assert json.loads(eup.seen[-1].content) == {"approved_by": "alice"}
    assert {x["action"] for x in rows(env)} == {"document.approve"}


@pytest.mark.parametrize("bad", ["../x", "Old", "", "a" * 60, 7, ["old-fees"], "wire-fees"])
def test_a_malformed_or_self_supersedes_is_422_before_upstream(env, eup, bad):
    n = len(eup.seen)
    assert post(env.admin, AP, {**APPROVE, "supersedes": bad}).status_code == 422
    assert len(eup.seen) == n and rows(env) == []


def test_an_edition_needs_the_withdraw_action_too(env, eup, monkeypatch):
    monkeypatch.setitem(ROLE_PERMISSIONS, "admin", tuple(p for p in ROLE_PERMISSIONS["admin"] if p != "document.withdraw"))
    n = len(eup.seen)
    r = post(env.admin, AP, EDITION)
    assert r.status_code == 403 and len(eup.seen) == n
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env)] == [("document.withdraw", "denied", "denied")]
    assert post(env.admin, AP, APPROVE).status_code == 200   # a plain approve needs approve only


def test_an_edition_spends_a_withdraw_slot(env, eup):
    eup.routes[("POST", "/documents/wire-fees/withdraw")] = (200, {**APPROVED, "status": "withdrawn", "withdrawn_by": "alice", "withdrawn_at": "2026-11-25T10:00:00Z"})
    assert [post(env.admin, AP, EDITION).status_code for _ in range(4)] == [200] * 3 + [429]
    assert post(env.admin, "/api/documents/wire-fees/withdraw", APPROVE).status_code == 429
    assert post(env.admin, AP, APPROVE).status_code == 200   # a plain approve is not an irreversible withdraw
    assert rows(env)[-3]["reason"] == "rate_limit"


def test_an_edition_whose_move_back_failed_says_so(env, eup):
    eup.routes[("POST", "/documents/wire-fees/approve")] = (503, {"detail": "rollback failed"})
    r = post(env.admin, AP, EDITION)
    assert r.status_code == 503 and r.json()["error"]["code"] == "edition_needs_attention"
    assert r.json()["error"]["message"] == "Needs attention: the new edition is approved but not live until the index rebuilds. The old one is withdrawn."
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env)][2:] == [("document.approve", "failure", "rollback failed"),
                                                                              ("document.withdraw", "failure", "rollback failed")]


def test_a_plain_approve_503_is_still_down(env, eup):
    eup.routes[("POST", "/documents/wire-fees/approve")] = (503, {"detail": "rollback failed"})
    r = post(env.admin, AP, APPROVE)
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"


def test_an_edition_refusal_is_audited_on_both_rows(env, eup):
    eup.routes[("POST", "/documents/wire-fees/approve")] = (422, {"detail": "in use"})
    r = post(env.admin, AP, EDITION)
    assert r.status_code == 422 and r.json()["error"]["message"].startswith("Another document points to")
    assert [(x["action"], x["outcome"], x["reason"]) for x in rows(env)][2:] == [("document.approve", "failure", "in use"), ("document.withdraw", "failure", "in use")]


def test_detail_shows_the_edition_that_replaced_it(env, up):  # noqa: F811
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "status": "withdrawn", "superseded_by": "wire-fees-v2"})
    assert env.admin.get("/api/documents/wire-fees").json()["superseded_by"] == "wire-fees-v2"
    up.routes[("GET", "/documents/wire-fees")] = (200, {**DETAIL, "superseded_by": "../etc"})
    assert env.admin.get("/api/documents/wire-fees").status_code == 503


@pytest.mark.parametrize("body", [{**APPROVED, "id": "other-doc"}, {**APPROVED, "status": "draft"}, {**APPROVED, "status": "withdrawn"}])
@pytest.mark.parametrize("req", [APPROVE, EDITION])
def test_an_approve_200_for_another_document_or_status_is_outcome_unknown(env, eup, body, req):
    eup.routes[("POST", "/documents/wire-fees/approve")] = (200, body)
    r = post(env.admin, AP, req)
    assert r.status_code == 503 and r.json()["error"]["code"] == "outcome_unknown" and "other-doc" not in r.text
    assert {(x["outcome"], x["reason"]) for x in rows(env)[1 if req is APPROVE else 2:]} == {("failure", "outcome unknown")}

"""A new edition of a document (K1, ADR 0112): approving a draft with `supersedes` withdraws the old upload in the same step.

The old file moves unchanged into withdrawn/; its sidecar records who, when and the edition that replaced it.
"""
import json
import os
from pathlib import Path

import pytest
from knowledge_fakes import write
from test_knowledge_documents import OLD, READ, TOKEN, State, _ModelFree, _prod_app, b64, build, cited

from synapse.knowledge import docstore
from synapse.knowledge.app import create_app

NEW = "# Wire fees\n\nAn outbound wire now costs fifty pounds exactly.\n"
OLD_Q, NEW_Q = "outbound wire forty two pounds", "outbound wire fifty pounds"


@pytest.fixture
def env(tmp_path):
    e = build(tmp_path)
    assert e.up().status_code == 200
    assert e("POST", "/documents/wire-fees/approve", json_body={"approved_by": "admin.one"}).status_code == 200
    assert e.up(name="wire-fees-v2.md", content=NEW).status_code == 200
    return e


def approve(env, doc_id="wire-fees-v2", supersedes="wire-fees", **kw):
    body = {"approved_by": "admin.two"} | ({} if supersedes is None else {"supersedes": supersedes})
    return env("POST", f"/documents/{doc_id}/approve", json_body=body, **kw)


def unchanged(env):
    """Nothing moved: the old upload is approved and cited, the edition is still a draft, no sidecar."""
    assert (env.approved / "wire-fees.md").exists() and (env.drafts / "wire-fees-v2.md").exists()
    assert not (env.approved / "wire-fees-v2.md").exists()
    assert not env.withdrawn.exists() or list(env.withdrawn.iterdir()) == []
    assert cited(env, OLD_Q, "wire-fees") and not cited(env, NEW_Q, "wire-fees-v2")


def test_an_edition_replaces_the_old_document_in_one_step(env):
    old_bytes = (env.approved / "wire-fees.md").read_bytes()
    r = approve(env)
    assert r.status_code == 200, r.text
    assert r.json()["id"] == "wire-fees-v2" and r.json()["status"] == "approved" and r.json()["approved_by"] == "admin.two"
    assert cited(env, NEW_Q, "wire-fees-v2") and not cited(env, OLD_Q, "wire-fees")
    assert (env.withdrawn / "wire-fees.md").read_bytes() == old_bytes   # moved unchanged
    assert not (env.drafts / "wire-fees-v2.md").exists() and not (env.approved / "wire-fees.md").exists()
    side = json.loads((env.withdrawn / "wire-fees.withdrawn.json").read_text())
    assert side["withdrawn_by"] == "admin.two" and side["superseded_by"] == "wire-fees-v2"
    assert oct((env.withdrawn / "wire-fees.withdrawn.json").stat().st_mode & 0o777) == "0o600"
    g = env("GET", "/documents/wire-fees").json()
    assert g["status"] == "withdrawn" and g["withdrawn_by"] == "admin.two" and g["superseded_by"] == "wire-fees-v2"
    assert env("GET", "/documents/wire-fees-v2").json()["superseded_by"] is None


def test_a_plain_approve_and_a_plain_withdraw_record_no_edition(env):
    assert approve(env, supersedes=None).status_code == 200
    assert env("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one"}).status_code == 200
    assert env("GET", "/documents/wire-fees").json()["superseded_by"] is None
    assert "superseded_by" not in json.loads((env.withdrawn / "wire-fees.withdrawn.json").read_text())


def test_only_an_approved_upload_can_be_replaced(env):
    env("POST", "/documents/wire-fees/withdraw", json_body={"withdrawn_by": "admin.one"})   # now withdrawn
    assert env.up(name="other-draft.md", content="# Other\n\nThe zebra surcharge is nine pounds.\n").status_code == 200
    for target in ("bank-doc", "other-draft", "wire-fees", "nothing-here", "wire-fees-v2"):   # built-in, draft, withdrawn, missing, itself
        r = approve(env, supersedes=target)
        assert r.status_code == 404 and r.json() == {"detail": "not found"}, target
        assert (env.drafts / "wire-fees-v2.md").exists() and not (env.approved / "wire-fees-v2.md").exists()
    assert (env.bank / "bank-doc.md").exists() and (env.drafts / "other-draft.md").exists()


@pytest.mark.parametrize("target", ["../wire-fees", "Wire-Fees", "", "a" * 60, 7, ["wire-fees"]])
def test_a_malformed_supersedes_is_refused_at_the_route(env, target):
    r = approve(env, supersedes=target)
    assert r.status_code == 422 and r.json() == {"detail": "invalid request"}
    unchanged(env)


def test_the_store_checks_the_target_name_itself(env):
    for target in ("../approved/wire-fees", "wire-fees.md", "wire-fees\n"):
        with pytest.raises(docstore.DocRefused) as x:
            env.store.approve("wire-fees-v2", "admin.two", lambda: None, supersedes=target)
        assert x.value.reason == "not found"
    unchanged(env)


def test_an_edition_of_a_document_in_use_is_refused_before_anything_moves(env):
    (env.bank / "old-fees.md").write_text(OLD, encoding="utf-8")   # a built-in names wire-fees as its replacement
    calls = []
    with pytest.raises(docstore.DocRefused) as x:
        env.store.approve("wire-fees-v2", "admin.two", lambda: calls.append(1), supersedes="wire-fees")
    assert x.value.reason == "in use" and calls == []
    assert approve(env).json() == {"detail": "in use"}
    (env.bank / "old-fees.md").unlink()
    unchanged(env)


def test_a_failed_rebuild_undoes_both_moves(env):
    env.broken.append(1)
    r = approve(env)
    env.broken.clear()
    assert r.status_code == 503 and r.json() == {"detail": "write failed"}
    unchanged(env)
    assert env("GET", "/documents/wire-fees").json()["status"] == "approved"


def test_a_failed_sidecar_write_moves_nothing(env, monkeypatch):
    real = docstore._write_synced

    def fail(path, text, mode):
        if path.parent == env.withdrawn:
            raise OSError("disk full")
        return real(path, text, mode)
    monkeypatch.setattr(docstore, "_write_synced", fail)
    assert approve(env).json() == {"detail": "write failed"}
    unchanged(env)


def test_a_rebuild_and_move_back_double_fault_keeps_the_edition_and_never_cites_the_old_one(env, monkeypatch, caplog):
    real = os.replace

    def replace(src, dst):
        if Path(dst) == env.approved / "wire-fees.md":
            raise PermissionError("no")   # the move back fails
        return real(src, dst)
    env.broken.append(lambda: monkeypatch.setattr(docstore.os, "replace", replace))
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        r = approve(env)
    env.broken.clear()
    assert r.status_code == 503 and r.json() == {"detail": "rollback failed"}
    assert not cited(env, OLD_Q, "wire-fees")   # dropped from the live index at once
    assert cited(env, "monthly fee five pounds", "bank-doc")
    assert not cited(env, NEW_Q, "wire-fees-v2")   # not live until the index rebuilds
    # on disk the edition is complete: a restart loads the new edition and never the old one
    assert (env.approved / "wire-fees-v2.md").exists() and (env.withdrawn / "wire-fees.md").exists()
    assert json.loads((env.withdrawn / "wire-fees.withdrawn.json").read_text())["superseded_by"] == "wire-fees-v2"
    assert [r.getMessage() for r in caplog.records if r.levelname == "ERROR"] == ["document edition rollback failed id=wire-fees-v2 supersedes=wire-fees"]
    # the edition reads as approved once, never also as a draft
    assert not (env.drafts / "wire-fees-v2.md").exists()
    assert env("GET", "/documents/wire-fees-v2").json()["status"] == "approved"
    assert [d["status"] for d in env("GET", "/documents").json()["documents"] if d["id"] == "wire-fees-v2"] == ["approved"]
    # the console's refresh (GET /documents) retried the rebuild: the edition is live without a restart
    assert cited(env, NEW_Q, "wire-fees-v2") and not cited(env, OLD_Q, "wire-fees")


def _double_fault(env, monkeypatch):
    real = os.replace
    monkeypatch.setattr(docstore.os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("no")) if Path(b) == env.approved / "wire-fees.md" else real(a, b))
    env.broken.append(1)
    assert approve(env).json() == {"detail": "rollback failed"}


def test_the_rebuild_is_retried_once_on_the_next_documents_request(env, monkeypatch, caplog):
    _double_fault(env, monkeypatch)   # broken stays: the retry fails too
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        assert env("GET", "/documents").status_code == 200   # the list still answers
    assert "index rebuild retry failed" in caplog.text
    env.broken.clear()
    env("GET", "/documents")
    assert not cited(env, NEW_Q, "wire-fees-v2")   # once only: a failing rebuild is not hammered on every request


def test_a_plain_document_request_never_rebuilds(env, monkeypatch):
    calls = []
    env.broken.append(lambda: calls.append(1))   # any rebuild would record a call
    env("GET", "/documents")
    env("GET", "/documents/wire-fees")
    assert calls == []


def test_refusals_never_log_the_caller_text(env, caplog):
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        approve(env, supersedes="secret-name")
    assert "secret-name" not in caplog.text
    with caplog.at_level("INFO", logger="synapse.knowledge"):
        approve(env)
    assert "document approved id=wire-fees-v2 by=admin.two supersedes=wire-fees" in caplog.text


# ---- crash points: the startup index runs after recover() -----------------------------------------------------------

def _crash_state(tmp_path, new_approved: bool, old_moved: bool):
    """The folders as a crash leaves them: the sidecar is written first, then the new edition, then the old file moves."""
    approved, withdrawn, drafts = tmp_path / "data" / "approved", tmp_path / "data" / "withdrawn", tmp_path / "data" / "drafts"
    approved.mkdir(parents=True)
    withdrawn.mkdir()
    drafts.mkdir()
    (drafts / "giraffe-fees-v2.md").write_text("---\naudience: public\napproved_by: draft\neffective_date: 2026-11-27\n---\n# Giraffe fees\n\nten pounds\n")
    write(withdrawn if old_moved else approved, "giraffe-fees", "public", "# Giraffe fees\n\nThe giraffe surcharge is eight pounds.\n")
    if new_approved:
        write(approved, "giraffe-fees-v2", "public", "# Giraffe fees\n\nThe giraffe surcharge is now ten pounds.\n")
    (withdrawn / "giraffe-fees.withdrawn.json").write_text(
        '{"withdrawn_by": "admin.two", "withdrawn_at": "2026-11-27T10:00:00Z", "superseded_by": "giraffe-fees-v2"}')
    return approved, withdrawn


def _restart(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from synapse.knowledge import embed
    for name in ("BgeEmbedder", "TokenCounter"):
        monkeypatch.setattr(embed, name, _ModelFree)
    monkeypatch.setattr(embed, "model_dir", lambda: tmp_path)
    client = TestClient(_prod_app(tmp_path, monkeypatch))
    ids = lambda q: [p["passage_id"] for p in client.post("/search", headers={"Authorization": "Bearer c"},
                                                          json={"call_id": "c1", "query": q, "tier": "verified"}).json()["passages"]]
    return client, ids


def test_a_crash_after_the_new_edition_before_the_old_move_is_finished_at_startup(tmp_path, monkeypatch):
    approved, withdrawn = _crash_state(tmp_path, new_approved=True, old_moved=False)
    client, ids = _restart(tmp_path, monkeypatch)
    assert (withdrawn / "giraffe-fees.md").exists() and not (approved / "giraffe-fees.md").exists()
    assert not (tmp_path / "data" / "drafts" / "giraffe-fees-v2.md").exists()   # the crash's leftover draft goes too
    assert not any(i.startswith("giraffe-fees#") for i in ids("giraffe surcharge eight pounds"))   # never in the startup index
    assert client.get("/healthz").json()["passages"] == 2   # the bank's and the new edition
    g = client.get("/documents/giraffe-fees", headers={"Authorization": f"Bearer {TOKEN}"}).json()
    assert g["status"] == "withdrawn" and g["superseded_by"] == "giraffe-fees-v2"


def test_a_crash_before_the_new_edition_leaves_the_old_one_approved(tmp_path, monkeypatch):
    approved, withdrawn = _crash_state(tmp_path, new_approved=False, old_moved=False)
    client, ids = _restart(tmp_path, monkeypatch)
    assert (approved / "giraffe-fees.md").exists() and list(withdrawn.iterdir()) == []
    assert (tmp_path / "data" / "drafts" / "giraffe-fees-v2.md").exists()   # not approved yet: the draft stays
    assert "giraffe-fees#0" in ids("giraffe surcharge eight pounds")


def test_a_crash_after_both_moves_loads_the_new_edition_only(tmp_path, monkeypatch):
    _crash_state(tmp_path, new_approved=True, old_moved=True)
    client, ids = _restart(tmp_path, monkeypatch)
    assert client.get("/healthz").json()["passages"] == 2
    assert not any(i.startswith("giraffe-fees#") for i in ids("giraffe surcharge eight pounds"))
    # the edition's draft, left because the crash came before its unlink, is gone: the edition is listed once, as approved
    assert not (tmp_path / "data" / "drafts" / "giraffe-fees-v2.md").exists()
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/documents/giraffe-fees-v2", headers=auth).json()["status"] == "approved"
    assert [d["status"] for d in client.get("/documents", headers=auth).json()["documents"] if d["id"] == "giraffe-fees-v2"] == ["approved"]


def test_recovery_ignores_a_sidecar_whose_edition_link_is_not_a_name(tmp_path):
    approved, withdrawn = _crash_state(tmp_path, new_approved=True, old_moved=False)
    (withdrawn / "giraffe-fees.withdrawn.json").write_text('{"superseded_by": "../approved/giraffe-fees-v2"}')
    build(tmp_path)   # create_app runs the recovery
    assert (approved / "giraffe-fees.md").exists() and list(withdrawn.iterdir()) == []


def test_restart_after_an_edition_through_the_real_wiring(tmp_path, monkeypatch):
    client, ids = _restart(tmp_path, monkeypatch)
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for name, text in (("giraffe-fees", "eight"), ("giraffe-fees-v2", "ten")):
        assert client.post("/documents", headers=auth, json={"filename": f"{name}.md", "content_b64": b64(f"# Giraffe fees\n\nThe giraffe surcharge is {text} pounds.\n"),
                                                             "audience": "public"}).status_code == 200
    assert client.post("/documents/giraffe-fees/approve", headers=auth, json={"approved_by": "admin.one"}).status_code == 200
    assert client.post("/documents/giraffe-fees-v2/approve", headers=auth, json={"approved_by": "admin.one", "supersedes": "giraffe-fees"}).status_code == 200
    from fastapi.testclient import TestClient
    fresh = TestClient(create_app(callstate=State(), write_token=TOKEN, read_token=READ))
    q = lambda c, s: [p["passage_id"] for p in c.post("/search", headers={"Authorization": "Bearer c"}, json={"call_id": "c1", "query": s, "tier": "verified"}).json()["passages"]]
    assert fresh.get("/healthz").json()["passages"] == 2
    assert not any(i.startswith("giraffe-fees#") for i in q(fresh, "giraffe surcharge eight pounds"))


def test_the_sidecar_is_synced_before_the_edition_is_committed(env, monkeypatch):
    """A power loss after the edition's rename must not lose the sidecar, or recover() could not finish the move."""
    trace, real_replace, real_sync = [], os.replace, docstore._sync_dirs
    monkeypatch.setattr(docstore.os, "replace", lambda a, b: (trace.append(("replace", Path(b).name)), real_replace(a, b))[1])
    monkeypatch.setattr(docstore, "_sync_dirs", lambda *d: (trace.append(("sync", tuple(x.name for x in d))), real_sync(*d))[1])
    assert approve(env).status_code == 200
    side, edition = trace.index(("replace", "wire-fees.withdrawn.json")), trace.index(("replace", "wire-fees-v2.md"))
    assert ("sync", ("withdrawn",)) in trace[side:edition]


def test_a_stale_sidecar_never_withdraws_the_old_document_when_its_draft_is_approved_plainly(env):
    """A rollback whose sidecar cleanup failed leaves {superseded_by: wire-fees-v2} beside an approved wire-fees.
    A later plain approve of wire-fees-v2 must not make the next startup finish that abandoned edition."""
    env.withdrawn.mkdir(exist_ok=True)
    side = env.withdrawn / "wire-fees.withdrawn.json"
    side.write_text('{"withdrawn_by": "admin.two", "withdrawn_at": "2026-11-27T10:00:00Z", "superseded_by": "wire-fees-v2"}')
    assert approve(env, supersedes=None).status_code == 200
    assert not side.exists()
    docstore.DocStore(env.bank, env.drafts, env.approved, env.withdrawn).recover()   # the next startup
    assert (env.approved / "wire-fees.md").exists() and cited(env, OLD_Q, "wire-fees")


def test_a_stale_sidecar_that_cannot_be_removed_refuses_the_approve(env, monkeypatch):
    env.withdrawn.mkdir(exist_ok=True)
    (env.withdrawn / "wire-fees.withdrawn.json").write_text('{"superseded_by": "wire-fees-v2"}')
    real = Path.unlink
    monkeypatch.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("no")) if self.name.endswith(".withdrawn.json") else real(self, missing_ok=missing_ok))
    assert approve(env, supersedes=None).json() == {"detail": "write failed"}
    assert (env.drafts / "wire-fees-v2.md").exists() and not (env.approved / "wire-fees-v2.md").exists()

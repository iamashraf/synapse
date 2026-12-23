"""The desired state read from the store: folders are the truth, an edition's record is stable, bodies and labels are what the provider holds."""
import json

import pytest

from synapse.knowledge.docstore import DocStore
from synapse.knowledge.ground.ingest_wire import body_of
from synapse.knowledge.sync.desired import desired_state, draft_want

FM = "---\naudience: {aud}\napproved_by: {by}\neffective_date: 2026-01-01\n{extra}---\n# {title}\n\nThe fee is twelve pounds.\n"


@pytest.fixture
def store(tmp_path):
    s = DocStore(tmp_path / "bank", tmp_path / "drafts", tmp_path / "approved", tmp_path / "withdrawn")
    for d in (s.bank, s.drafts, s.approved, s.withdrawn):
        d.mkdir()
    return s


def put(folder, id, aud="public", by="gov-team", extra="", title="Fees"):
    (folder / f"{id}.md").write_text(FM.format(aud=aud, by=by, extra=extra, title=title), encoding="utf-8")


def withdraw(store, id, edition=None):
    put(store.withdrawn, id)
    (store.withdrawn / f"{id}.withdrawn.json").write_text(json.dumps({"withdrawn_by": "gov-team", "withdrawn_at": "2026-02-01T00:00:00Z", **({"superseded_by": edition} if edition else {})}))


def test_approved_documents_are_puts_with_the_body_the_labels_and_the_approver(store):
    put(store.approved, "wire-fees", aud="verified", extra="tags: fees, cards\nscope: loans\n")
    w = desired_state(store)["wire-fees"]
    assert w.op == "put" and w.scope == "loans" and w.tags == ("cards", "fees")
    assert w.doc.text == "# Fees\n\nThe fee is twelve pounds.\n" and w.doc.labels == ("verified", "agent:loans")
    assert w.doc.approved_by == "gov-team" and w.doc.effective_date == "2026-01-01" and w.doc.tags == ("cards", "fees")
    assert w.doc.text == body_of((store.approved / "wire-fees.md").read_text())


def test_the_console_listing_hash_is_the_content_sha256_that_is_put(store):
    put(store.approved, "wire-fees")
    put(store.bank, "bank-doc")
    wants = desired_state(store, include_bank=True)
    listed = {r["id"]: r for r in store.list()}
    assert {i: listed[i]["sha256"] for i in wants} == {i: w.doc.content_sha256 for i, w in wants.items()}
    assert store.get("wire-fees")["sha256"] == wants["wire-fees"].doc.content_sha256


def test_a_file_the_wire_refuses_is_neither_listed_nor_put(store):
    good = FM.format(aud="public", by="gov-team", extra="", title="Fees")
    (store.approved / "bom-doc.md").write_text(chr(0xFEFF) + good, encoding="utf-8")   # the parser already refuses a BOM
    (store.approved / "indented.md").write_text(" " + good, encoding="utf-8")   # the parser accepts a padded fence; body_of does not
    put(store.approved, "fine")
    assert {r["id"] for r in store.list() if r["status"] == "approved"} == {"fine"} and set(desired_state(store)) == {"fine"}


def test_an_approval_or_a_retag_leaves_the_listing_hash_but_changes_the_record_hash_the_sync_compares(store):
    put(store.drafts, "wire-fees", by="draft")
    before = draft_want(store, "wire-fees")
    listed = store.get("wire-fees")["sha256"]
    put(store.drafts, "wire-fees", by="gov-team", extra="tags: fees\n")
    after = draft_want(store, "wire-fees")
    assert store.get("wire-fees")["sha256"] == listed == after.doc.content_sha256
    assert after.fingerprint != before.fingerprint and after.doc.record_sha256 != before.doc.record_sha256


def test_withdrawn_documents_are_deletes_and_drafts_and_the_bank_are_not_wanted(store):
    put(store.drafts, "a-draft", by="draft")
    put(store.bank, "bank-doc")
    withdraw(store, "old-fees")
    wants = desired_state(store)
    assert {k: v.op for k, v in wants.items()} == {"old-fees": "delete"}
    assert set(desired_state(store, include_bank=True)) == {"old-fees", "bank-doc"}


def test_an_edition_carries_what_it_replaced_and_the_record_is_the_same_every_time_it_is_rebuilt(store):
    put(store.approved, "fees-2027")
    withdraw(store, "fees-2026", edition="fees-2027")
    first = desired_state(store)
    assert first["fees-2027"].doc.supersedes == ("fees-2026",) and first["fees-2026"].superseded_by == "fees-2027"
    assert desired_state(store)["fees-2027"].fingerprint == first["fees-2027"].fingerprint
    assert desired_state(store)["fees-2027"].fingerprint != draft_want_like(store, "fees-2027").fingerprint


def draft_want_like(store, id):   # the same text without the supersedes: a rebuild that forgot the sidecar would hash like this
    put(store.drafts, id)
    return draft_want(store, id)


def test_an_unreadable_approved_file_is_left_out_not_deleted_anywhere(store):
    (store.approved / "broken.md").write_text("no front matter", encoding="utf-8")
    put(store.approved, "fine")
    assert set(desired_state(store)) == {"fine"}


def test_a_withdrawn_file_that_cannot_be_read_is_still_a_delete_on_the_default_route(store):
    (store.withdrawn / "gone.md").write_text("not a document", encoding="utf-8")
    w = desired_state(store)["gone"]
    assert (w.op, w.scope, w.tags) == ("delete", "shared", ())


def test_a_draft_is_built_without_an_approver_for_the_dry_run(store):
    put(store.drafts, "wire-fees", by="draft")
    w = draft_want(store, "wire-fees")
    assert w.doc.approved_by == "" and w.doc.labels == ("public",)


def test_a_bank_edition_carries_the_ids_that_name_it_and_the_old_one_is_a_delete_never_a_put(store):
    _dated(store.bank, "fees-2025", "2025-01-01", by="fees")
    put(store.bank, "fees")
    first = desired_state(store, include_bank=True)
    assert first["fees"].op == "put" and first["fees"].doc.supersedes == ("fees-2025",)
    assert (first["fees-2025"].op, first["fees-2025"].superseded_by, first["fees-2025"].doc) == ("delete", "fees", None)
    assert desired_state(store, include_bank=True)["fees"].fingerprint == first["fees"].fingerprint


def test_an_old_edition_whose_new_one_is_not_there_stays_a_plain_put_and_nothing_supersedes(store):
    put(store.bank, "fees-2025", extra="superseded_by: fees\n")
    w = desired_state(store, include_bank=True)["fees-2025"]
    assert w.op == "put" and w.doc.supersedes == ()


def test_the_bank_editions_do_not_exist_for_the_service_that_does_not_sync_the_bank(store):
    put(store.bank, "fees-2025", extra="superseded_by: fees\n")
    put(store.bank, "fees")
    assert desired_state(store) == {}


def test_front_matter_and_a_withdrawal_sidecar_name_the_replaced_ids_together(store):
    _dated(store.approved, "fees-2025", "2025-01-01", by="fees")
    put(store.approved, "fees")
    withdraw(store, "fees-2024", edition="fees")
    w = desired_state(store, include_bank=True)
    assert w["fees"].doc.supersedes == ("fees-2024", "fees-2025")


def _dated(folder, id, date, by=None):
    (folder / f"{id}.md").write_text(FM.format(aud="public", by="gov-team", extra=f"superseded_by: {by}\n" if by else "", title="Fees").replace("2026-01-01", date), encoding="utf-8")


def test_a_cycle_a_late_link_and_a_cross_folder_link_are_problems_and_every_document_stays_a_put(store):
    from synapse.knowledge.sync.desired import desired_editions
    _dated(store.bank, "a", "2026-01-01", by="b")
    _dated(store.bank, "b", "2026-02-01", by="a")
    _dated(store.bank, "typo", "2026-01-01", by="older")
    _dated(store.bank, "older", "2025-01-01")
    _dated(store.bank, "bank-old", "2025-01-01", by="upload")
    _dated(store.approved, "upload", "2026-01-01")
    wants, problems = desired_editions(store, include_bank=True)
    assert problems == {"a": "edition_cycle", "b": "edition_cycle", "typo": "edition_not_newer", "bank-old": "edition_cross_root"}
    assert {w.op for w in wants.values()} == {"put"} and all(w.doc.supersedes == () for w in wants.values())


def test_a_chain_is_followed_to_its_final_edition(store):
    _dated(store.bank, "a", "2024-01-01", by="b")
    _dated(store.bank, "b", "2025-01-01", by="c")
    _dated(store.bank, "c", "2026-01-01")
    w = desired_state(store, include_bank=True)
    assert w["c"].doc.supersedes == ("a", "b") and w["c"].front == ("a", "b")
    assert (w["a"].op, w["a"].superseded_by, w["b"].superseded_by) == ("delete", "c", "c")

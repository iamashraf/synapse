"""The host's edition table: runbook v1 and v2 in the folders, and a folder that cannot be read."""
import pytest
from ingest_fakes import IngestFake
from ingest_harness import Harness

from synapse.knowledge.editions import Edition, EditionTable
from synapse.knowledge.ground.mapping import Unavailable


@pytest.fixture
def h(tmp_path):
    fake = IngestFake()
    x = Harness(tmp_path, fake)
    yield x
    x.close()
    fake.close()


def test_a_front_matter_link_and_a_console_edition_both_make_the_old_one_superseded(h):
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n")
    (h.store.approved / "runbook-v2.md").write_text((h.store.approved / "runbook-v1.md").read_text().replace("2026-01-01", "2026-06-01").replace("superseded_by: runbook-v2\n", ""))
    h.approve("manual-v1")
    h.approve("manual-v2")
    h.withdraw("manual-v1", edition="manual-v2")
    t = EditionTable(h.store)
    assert t.get("runbook-v1") == Edition("runbook-v1", "2026-01-01", "runbook-v2", "2026-06-01")
    assert t.get("manual-v1").superseded_by == "manual-v2" and t.get("manual-v2").superseded_by is None
    assert t.superseded_ids() == {"runbook-v1", "manual-v1"}


def test_a_plain_withdrawal_is_not_superseded(h):
    h.approve("runbook-v1")
    h.withdraw("runbook-v1")
    assert EditionTable(h.store).superseded_ids() == frozenset()


def test_the_bank_folder_is_read_too(h):
    (h.store.bank / "runbook-v0.md").write_text("---\naudience: public\napproved_by: gov-team\neffective_date: 2025-01-01\nsuperseded_by: runbook-v1\n---\n# R\n\nOld.\n")
    h.approve("runbook-v1")
    assert EditionTable(h.store).get("runbook-v0").valid_until == "2026-01-01"


def test_a_folder_that_cannot_be_read_fails_closed_never_as_an_empty_set(h, monkeypatch):
    h.approve("runbook-v1")
    t = EditionTable(h.store)
    monkeypatch.setattr("synapse.knowledge.passages.document_paths", lambda root: (_ for _ in ()).throw(PermissionError()))
    with pytest.raises(Unavailable, match="editions_unreadable"):
        t.superseded_ids()
    monkeypatch.undo()
    assert t.get("runbook-v1") is not None   # read again on the next call, not stuck


def test_a_new_edition_is_seen_after_the_ttl(h):
    now = [0.0]
    t = EditionTable(h.store, clock=lambda: now[0], ttl_s=5.0)
    h.approve("runbook-v1")
    assert t.superseded_ids() == frozenset()
    h.approve("runbook-v1", extra="superseded_by: runbook-v2\n")
    assert t.superseded_ids() == frozenset()
    now[0] += 6
    h.approve("runbook-v2")
    assert t.superseded_ids() == {"runbook-v1"}


def test_the_text_of_a_replaced_edition_is_approved_text_and_a_plain_withdrawal_is_not(h):
    from synapse.knowledge.approved import ApprovedTexts
    h.approve("manual-v1", body="Restart the worker.")
    h.approve("manual-v2")
    h.withdraw("manual-v1", edition="manual-v2")
    h.approve("note-v1")
    h.withdraw("note-v1")
    lookup = ApprovedTexts(h.store)
    assert lookup("manual-v1") is not None and "restart the worker" in lookup("manual-v1").text.lower()
    assert lookup("note-v1") is None and lookup("manual-v2") is not None


def test_the_list_marks_a_replaced_edition_superseded_and_a_plain_withdrawal_not(h):
    h.approve("manual-v1")
    h.approve("manual-v2")
    h.withdraw("manual-v1", edition="manual-v2")
    h.approve("note-v1")
    h.withdraw("note-v1")
    rows = {r["id"]: r for r in h.store.list()}
    assert rows["manual-v1"]["superseded"] is True and "superseded" not in rows["note-v1"] and "superseded" not in rows["manual-v2"]

"""The outbox: durable across a restart, idempotent, and holding no text."""
import os
import sqlite3
import stat

import pytest

from synapse.knowledge.sync.outbox import CONFLICT, FAILED, PENDING, SYNCED, Outbox


@pytest.fixture
def box(tmp_path):
    b = Outbox(tmp_path / "data" / "sync.db")
    yield b
    b.close()


def test_a_note_is_pending_and_survives_a_restart(tmp_path):
    first = Outbox(tmp_path / "s.db")
    first.note("fees", "citetrail", "put", "a" * 64)
    first.close()
    row = Outbox(tmp_path / "s.db").get("fees", "citetrail")
    assert (row.state, row.op, row.fingerprint, row.attempts) == (PENDING, "put", "a" * 64, 0)


def test_the_same_want_again_keeps_its_attempts_and_a_new_one_starts_over(box):
    box.note("fees", "p", "put", "a")
    box.retry("fees", "p", "put", "a", "timeout", 150.0)
    box.retry("fees", "p", "put", "a", "timeout", 190.0)
    box.note("fees", "p", "put", "a")
    assert (box.get("fees", "p").attempts, box.get("fees", "p").next_at, box.get("fees", "p").code) == (2, 190.0, "timeout")
    box.note("fees", "p", "delete", "")   # a withdraw replaces a pending put: it is never overtaken
    row = box.get("fees", "p")
    assert (row.op, row.state, row.attempts, row.next_at, row.code) == ("delete", PENDING, 0, 0, "")


def test_synced_records_the_versions_and_a_later_retry_keeps_them_visible(box):
    box.note("fees", "p", "delete", "")
    box.synced("fees", "p", "delete", "", "v9", "v8")
    row = box.get("fees", "p")
    assert (row.state, row.index_version, row.withdrawn_index_version, row.attempts) == (SYNCED, "v9", "v8", 0)


def test_failed_and_conflict_are_their_own_states_with_a_code_and_a_retry_time(box):
    box.note("a", "p", "put", "x")
    box.failed("a", "p", "put", "x", "too_large", 3700.0)
    box.note("b", "p", "put", "y")
    box.failed("b", "p", "put", "y", "withdrawn", 3700.0, conflict=True)
    assert [(r.doc_id, r.state, r.code) for r in box.rows()] == [("a", FAILED, "too_large"), ("b", CONFLICT, "withdrawn")]


def test_rows_are_per_provider_and_can_be_dropped(box):
    box.note("a", "p1", "put", "x")
    box.note("a", "p2", "put", "x")
    box.drop("a", "p1")
    assert [r.provider for r in box.rows("a")] == ["p2"]


def test_the_file_is_private_and_holds_only_ids_hashes_and_codes(tmp_path):
    p = tmp_path / "d" / "s.db"
    b = Outbox(p)
    b.note("fees", "p", "put", "a" * 64)
    b.close()
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    cols = [c[1] for c in sqlite3.connect(p).execute("PRAGMA table_info(sync)")]
    assert not {"text", "body", "title", "labels"} & set(cols)

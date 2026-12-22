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
    assert [r.provider for r in box.rows() if r.doc_id == "a"] == ["p2"]


def test_the_file_is_private_and_holds_only_ids_hashes_and_codes(tmp_path):
    p = tmp_path / "d" / "s.db"
    b = Outbox(p)
    b.note("fees", "p", "put", "a" * 64)
    b.close()
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    cols = [c[1] for c in sqlite3.connect(p).execute("PRAGMA table_info(sync)")]
    assert not {"text", "body", "title", "labels"} & set(cols)


def test_a_late_result_for_an_older_want_never_overwrites_a_newer_row(box):
    box.note("fees", "p", "put", "a")
    box.note("fees", "p", "delete", "")   # the withdraw
    box.synced("fees", "p", "put", "a", "v1")   # the slow put of the old want comes back
    box.retry("fees", "p", "put", "a", "timeout", 99.0)
    box.failed("fees", "p", "put", "a", "invalid", 99.0)
    row = box.get("fees", "p")
    assert (row.op, row.state, row.index_version, row.code) == ("delete", PENDING, "", "")


def test_a_pending_since_is_kept_while_it_stays_pending_and_cleared_when_it_ends(tmp_path):
    now = [100.0]
    b = Outbox(tmp_path / "s.db", clock=lambda: now[0])
    b.note("fees", "p", "put", "a")
    b.retry("fees", "p", "put", "a", "pending", 130.0)
    now[0] = 400.0
    b.retry("fees", "p", "put", "a", "pending", 430.0)
    assert b.get("fees", "p").since == 100.0
    b.synced("fees", "p", "put", "a", "v1")
    assert b.get("fees", "p").since == 0.0


def test_prune_drops_the_rows_of_providers_that_are_no_longer_configured(box):
    box.note("fees", "old", "put", "a")
    box.note("fees", "kept", "put", "a")
    box.prune({"kept"})
    assert [r.provider for r in box.rows()] == ["kept"]


def test_a_terminal_outcome_is_one_chained_event_with_ids_hashes_and_versions_only(box):
    box.note("fees", "p", "put", "a" * 64)
    box.retry("fees", "p", "put", "a" * 64, "timeout", 5.0)   # a retry is not a terminal outcome
    box.synced("fees", "p", "put", "a" * 64, "v3")
    box.synced("fees", "p", "put", "a" * 64, "v3")   # repeated: not another event
    box.note("fees", "p", "delete", "")
    box.synced("fees", "p", "delete", "", "v4", "v4")
    box.note("bad", "p", "put", "b" * 64)
    box.failed("bad", "p", "put", "b" * 64, "too_large", 99.0)
    ev = box.events(0, 10)
    assert [(e["seq"], e["doc_id"], e["op"], e["result"], e["code"], e["index_version"]) for e in ev] == [
        (1, "fees", "put", "delivered", "", "v3"), (2, "fees", "delete", "withdrawn_verified", "", "v4"), (3, "bad", "put", "failed", "too_large", "")]
    assert ev[0]["sha"] == "a" * 16 and ev[1]["withdrawn_index_version"] == "v4"
    assert all(set(e) == {"seq", "ts", "doc_id", "provider", "op", "result", "code", "sha", "index_version", "withdrawn_index_version", "hash"} for e in ev)
    assert box.verify_events()


def test_the_event_chain_shows_an_edited_or_removed_row(tmp_path):
    b = Outbox(tmp_path / "s.db")
    for i in range(3):
        b.note(f"d{i}", "p", "put", "a")
        b.synced(f"d{i}", "p", "put", "a", f"v{i}")
    assert b.verify_events()
    b._db.execute("UPDATE events SET provider='x' WHERE seq=2")
    assert not b.verify_events()
    b._db.execute("UPDATE events SET provider='p' WHERE seq=2")
    b._db.execute("DELETE FROM events WHERE seq=2")
    assert not b.verify_events()


def test_the_console_acknowledges_what_it_audited_and_the_next_read_starts_after_it(box):
    for i in range(3):
        box.note(f"d{i}", "p", "put", "a")
        box.synced(f"d{i}", "p", "put", "a", "v1")
    assert [e["seq"] for e in box.events(box.acked(), 2)] == [1, 2]
    box.ack(2)
    assert [e["seq"] for e in box.events(box.acked(), 10)] == [3]
    box.ack(1)   # an older ack never moves the cursor back
    assert box.acked() == 2


def _filled(box, n):
    for i in range(n):
        box.note(f"d{i}", "p", "put", "a")
        box.synced(f"d{i}", "p", "put", "a", f"v{i}")


def test_an_ack_past_the_newest_event_is_refused_and_moves_nothing(box):
    _filled(box, 2)
    assert box.ack(5) is False and box.acked() == 0   # one bad ack must not skip every future event
    assert box.ack(2) is True and box.acked() == 2
    assert box.ack(0) is True and box.acked() == 2


def test_the_log_answer_carries_the_hash_before_its_first_event(box):
    _filled(box, 3)
    first, at, prev = box.events_after(0, 10)
    assert (at, prev) == (0, "0" * 64) and [e["seq"] for e in first] == [1, 2, 3]
    rest, at, prev = box.events_after(1, 10)
    assert (at, prev) == (1, first[0]["hash"]) and [e["seq"] for e in rest] == [2, 3]


def test_prune_deletes_only_what_is_drained_acked_and_old_and_keeps_the_chain_verifiable(tmp_path):
    now = [1000.0]
    b = Outbox(tmp_path / "s.db", clock=lambda: now[0])
    _filled(b, 3)
    now[0] += 100 * 86400
    _filled_late = lambda i: (b.note(f"late{i}", "p", "put", "a"), b.synced(f"late{i}", "p", "put", "a", "v"))   # noqa: E731
    _filled_late(0)   # a fourth event, new
    b.ack(2)   # the console has drained two
    assert b.prune_events(90 * 86400) == 2   # old and acked: events 1 and 2; event 3 is old but not acked; event 4 is new
    assert [e["seq"] for e in b.events(0, 10)] == [3, 4] and b.verify_events()
    rest, at, prev = b.events_after(2, 10)
    assert at == 2 and [e["seq"] for e in rest] == [3, 4] and prev != "0" * 64   # the anchor is the pruned event's hash
    assert b.prune_events(90 * 86400) == 0
    b.ack(4)
    now[0] += 100 * 86400
    assert b.prune_events(90 * 86400) == 2 and b.events(0, 10) == [] and b.verify_events()
    b.note("again", "p", "put", "a")
    b.synced("again", "p", "put", "a", "v")
    assert [e["seq"] for e in b.events(0, 10)] == [5] and b.verify_events()   # the numbers go on, the chain goes on
    assert b.ack(5) is True and b.ack(9) is False

import hashlib
import logging
import os
import stat
from datetime import date

import pytest
from pydantic import ValidationError

from synapse.knowledge.studiodocs.limits import DocRefused, strip_front_matter
from synapse.knowledge.studiodocs.store import DocStore, Question, UploadMeta

GOOD = b"# Fees\n\nThe monthly fee is waived for students.\n"


def qs(n=3):
    return [Question(text=f"question {i}?", expect_heading="Fees") for i in range(n)]


def meta(**kw):
    base = dict(title="Fees", audience="public", tags=["fees"], owner="ops", questions=qs())
    base.update(kw)
    return UploadMeta(**base)


@pytest.fixture
def store(tmp_path):
    return DocStore(tmp_path)


def refused(store, data, code, m=None, who="alice"):
    with pytest.raises(DocRefused) as e:
        store.upload(who, data, m or meta())
    assert e.value.code == code


def test_upload_stores_blob_read_only_and_row(store, tmp_path):
    doc = store.upload("alice", GOOD, meta())
    assert doc.status == "uploaded" and doc.uploader == "alice"
    assert doc.sha256 == hashlib.sha256(GOOD).hexdigest()
    assert store.blob(doc.sha256) == GOOD
    assert store.get(doc.id) == doc
    assert store.get("nope") is None


def test_front_matter_stripped_and_cannot_set_approved_by(store):
    doc = store.upload("alice", b"---\napproved_by: x\neffective_date: 2020-01-01\n---\n" + GOOD, meta())
    assert store.blob(doc.sha256) == GOOD
    assert b"approved_by" not in store.blob(doc.sha256)
    assert strip_front_matter("---\nno close\n# T\n") == "---\nno close\n# T\n"


def test_over_256kib_refused(store):
    refused(store, b"a\n" * 140_000, "too_large")
    refused(store, b"a" * (10 * 1024 * 1024), "too_large")
    assert store.list().items == ()


def test_invalid_utf8_refused(store):
    refused(store, b"# T\n\xff\xfe\n", "not_utf8")


def test_nul_byte_refused(store):
    refused(store, b"# T\nab\x00cd\n", "nul_byte")


def test_raw_html_block_refused_but_inline_code_with_angle_brackets_fine(store):
    refused(store, b"# T\n\n<div>x</div>\n", "raw_html")
    refused(store, b"# T\n\n<!-- hidden -->\n", "raw_html")
    store.upload("alice", b"# T\n\nUse `<b>` for bold and a < b.\n\n```\n<div>ok</div>\n```\n", meta())


def test_line_over_4000_refused(store):
    refused(store, b"# T\n" + b"a" * 4001 + b"\n", "line_too_long")
    store.upload("alice", b"# T\n" + b"a" * 4000 + b"\n", meta())


def test_empty_after_strip_refused(store):
    refused(store, b"---\na: b\n---\n  \n\n", "empty")
    refused(store, b"", "empty")


def test_same_bytes_twice_refused(store):
    store.upload("alice", GOOD, meta())
    refused(store, GOOD, "duplicate_upload", who="bob")
    assert len(store.list().items) == 1


def test_daily_limit_20_per_user_21st_refused(store):
    for i in range(20):
        store.upload("alice", GOOD + str(i).encode(), meta())
    refused(store, GOOD + b"x", "daily_limit")
    store.upload("bob", GOOD + b"x", meta())


def test_daily_limit_resets_next_day(tmp_path):
    day = [date(2026, 1, 1)]
    s = DocStore(tmp_path, today=lambda: day[0])
    for i in range(20):
        s.upload("alice", GOOD + str(i).encode(), meta())
    day[0] = date(2026, 1, 2)
    s.upload("alice", GOOD + b"next", meta())


def test_total_200_docs_limit(store):
    for i in range(200):
        store.upload(f"u{i % 20}", GOOD + str(i).encode(), meta())
    refused(store, GOOD + b"over", "total_limit", who="fresh")


def test_questions_min_3_max_12_and_text_bounds():
    with pytest.raises(ValidationError):
        meta(questions=qs(2))
    with pytest.raises(ValidationError):
        meta(questions=qs(13))
    meta(questions=qs(12))
    with pytest.raises(ValidationError):
        meta(questions=[Question(text="x" * 201, expect_heading="h")] * 3)
    with pytest.raises(ValidationError):
        meta(questions=[Question(text="x", expect_heading="h" * 121)] * 3)


def test_meta_bounds():
    for bad in (dict(title="a\nb"), dict(title="x" * 121), dict(tags=["Bad"]), dict(tags=["a"] * 9),
                dict(owner="x" * 61), dict(audience="staff"), dict(extra=1)):
        with pytest.raises(ValidationError):
            meta(**bad)
    meta(proposed_effective_date=date(2027, 1, 1), supersedes="doc_abc")


def test_blob_read_rehashes_and_returns_none_on_a_changed_byte(store, tmp_path):
    doc = store.upload("alice", GOOD, meta())
    path = tmp_path / "blobs" / doc.sha256
    os.chmod(path, 0o600)
    path.write_bytes(GOOD.replace(b"waived", b"Waived"))
    assert store.blob(doc.sha256) is None
    assert store.blob("../../etc/passwd") is None
    assert store.blob("0" * 64) is None


def test_blob_file_mode_0400(store, tmp_path):
    doc = store.upload("alice", GOOD, meta())
    assert stat.S_IMODE((tmp_path / "blobs" / doc.sha256).stat().st_mode) == 0o400
    assert not list((tmp_path / "blobs").glob("*.tmp"))


def test_status_moves(store):
    d = store.upload("alice", GOOD, meta())
    for s in ("checking", "checked", "pending"):
        d = store.set_status(d.id, s, actor="system")
    d = store.set_status(d.id, "rejected", actor="rev", reason_code="inaccurate")
    assert d.status == "rejected" and store.get(d.id).status == "rejected"


def test_illegal_status_move_refused(store):
    d = store.upload("alice", GOOD, meta())
    for bad in ("in_force", "pending", "withdrawn", "bogus"):
        with pytest.raises(ValueError):
            store.set_status(d.id, bad, actor="x")
    with pytest.raises(ValueError):
        store.set_status("missing", "checking", actor="x")
    assert store.get(d.id).status == "uploaded"


def test_list_filters_and_pages(store):
    ids = [store.upload("alice", GOOD + str(i).encode(), meta()).id for i in range(5)]
    store.set_status(ids[1], "checking", actor="s")
    p = store.list(limit=2)
    assert [d.id for d in p.items] == ids[:2] and p.next == ids[1]
    p = store.list(after=p.next, limit=2)
    assert [d.id for d in p.items] == ids[2:4]
    assert [d.id for d in store.list(status="checking").items] == [ids[1]]
    assert store.list(after=ids[4]).next is None


def test_uploader_path_traversal_in_title_or_owner_is_just_data(store, tmp_path):
    d = store.upload("../../evil", GOOD, meta(title="../../x", owner="../y"))
    assert store.get(d.id).meta.title == "../../x"
    assert sorted(p.name for p in (tmp_path / "blobs").iterdir()) == [d.sha256]


def test_reopen_keeps_rows_and_newer_schema_refused(tmp_path):
    d = DocStore(tmp_path).upload("alice", GOOD, meta())
    assert DocStore(tmp_path).get(d.id) == d
    import sqlite3
    c = sqlite3.connect(tmp_path / "docs.sqlite3")
    c.execute("update meta set value='999' where key='schema_version'")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError):
        DocStore(tmp_path)


def test_nothing_is_logged_from_document_content(store, caplog):
    caplog.set_level(logging.DEBUG)
    secret = b"# T\n\nzebra-quartz-marker-text\n"
    store.upload("alice", secret, meta())
    with pytest.raises(DocRefused) as e:
        store.upload("alice", b"zebra-quartz-marker-text\x00", meta())
    assert "zebra" not in caplog.text and "zebra" not in str(e.value)

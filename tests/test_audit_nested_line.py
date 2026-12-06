"""A deeply nested JSON line is damage the audit code reports, never a crash."""
from synapse.audit.chain import _last_row
from synapse.audit.verify import HEAD, read_head, walk_segment

NESTED = b"[" * 200000 + b"\n"


def test_walk_segment_reports_a_nested_line_as_malformed(tmp_path):
    seg = tmp_path / "audit-000000.jsonl"
    seg.write_bytes(NESTED)
    walk_segment(seg, None, None)  # must not raise: the line is reported as malformed


def test_read_head_treats_a_nested_head_as_unreadable(tmp_path):
    (tmp_path / HEAD).write_bytes(NESTED)
    assert read_head(tmp_path) == {"seq": -1, "mac": ""}


def test_last_row_of_a_nested_segment_is_none(tmp_path):
    seg = tmp_path / "audit-000000.jsonl"
    seg.write_bytes(NESTED)
    assert _last_row(seg) is None

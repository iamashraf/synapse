"""console-1 M3 and M4: the audit reads are rate limited per session, and a page says when older rows are left out."""
import json

from synapse.console import audit_api, tools_api
from test_console_audit_api import plain


def test_list_and_verify_are_limited_per_session_and_the_refusal_is_audited(tmp_path):
    e = plain(tmp_path)
    codes = [e.sup.get("/api/audit").status_code for _ in range(31)]
    assert codes[:30] == [200] * 30 and codes[30] == 429
    assert e.sup.get("/api/audit").headers["Retry-After"] == "60"
    assert e.sup.get("/api/audit/verify").status_code == 200  # its own bucket
    assert [e.sup.get("/api/audit/verify").status_code for _ in range(10)][-1] == 429
    assert e.admin.get("/api/audit").status_code == 200  # another session is not limited
    rows = [json.loads(x) for x in (tmp_path / "audit.jsonl").read_text().splitlines()]
    assert any(r["outcome"] == "denied" and r["reason"] == "rate_limit" and r["action"] == "audit.read" for r in rows)


def test_truncated_says_when_the_file_is_longer_than_the_tail_or_the_row_cap(tmp_path, monkeypatch):
    e = plain(tmp_path, 3)
    assert e.sup.get("/api/audit").json()["truncated"] is False
    monkeypatch.setattr(tools_api, "AUDIT_TAIL", 100)
    assert e.sup.get("/api/audit").json()["truncated"] is True
    monkeypatch.setattr(tools_api, "AUDIT_TAIL", 2_000_000)
    monkeypatch.setattr(audit_api, "MAX_ROWS", 2)
    body = e.admin.get("/api/audit").json()
    assert body["truncated"] is True and body["total"] == 2

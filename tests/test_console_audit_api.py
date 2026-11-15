"""GET /api/audit and /api/audit/verify: audit.read (admin + superuser only), masked, bounded, tamper-aware."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from console_fixtures import ORIGIN, PW, Env
from synapse.console import authz
from synapse.console.audit import JsonlAudit
from synapse.console.routes_table import NAV, ROLE_PERMISSIONS
from synapse.console.tools_api import ToolsConfig
from test_connector_tools import _fresh_chains, chain_world, move, put_canary, setup  # noqa: F401  (the autouse chain reset)


def client(env, role):
    if not hasattr(env, "su"):
        env.app.state.ctx.users.add_user("x-su", PW, role)
        env.su = env.session("x-su")
    return env.su


def plain(tmp_path, n=0):
    f = tmp_path / "audit.jsonl"
    e = Env(tmp_path, tools=ToolsConfig(audit_files=(f,)), audit=JsonlAudit(f, time.time))
    for i in range(n):
        e.app.state.ctx.audit.write(7, "tools.canary_set", f"tool:t{i}", "success", reason="ok")
    return e


def test_gating_per_role(tmp_path):  # mutants: audit.read granted to supervisor/agent; route left on tools.read
    e = plain(tmp_path)
    for path in ("/api/audit", "/api/audit/verify"):
        assert e.admin.get(path).status_code == 200
        assert client(e, "superuser").get(path).status_code == 200
        assert e.sup.get(path).status_code == 403 and e.agent.get(path).status_code == 403
        anon = TestClient(e.app, base_url=ORIGIN, raise_server_exceptions=False)
        assert anon.get(path).status_code == 401
    held = {r for r, p in ROLE_PERMISSIONS.items() if "audit.read" in p}
    assert held == {"admin", "superuser"}


def test_nav_row_only_for_admin_and_superuser():  # mutant: nav row with roles None for a role lacking the permission
    for role in ("agent", "supervisor"):
        assert "/audit" not in [n["path"] for n in authz.nav(role)]
    for role in ("admin", "superuser"):
        assert "/audit" in [n["path"] for n in authz.nav(role)]
    assert [n for n in NAV if n[5] == "/audit"][0][4] == "audit.read"


def test_rows_are_whitelisted_and_masked(tmp_path):  # mutant: mask_display dropped, extra fields passed through
    e = plain(tmp_path)
    with open(tmp_path / "audit.jsonl", "a") as f:
        f.write(json.dumps({"ts": "2026-01-01T00:00:00Z", "actor": "worker", "action": "tools.call", "resource": "customer:C1001",
                            "outcome": "success", "reason": "4111 1111 1111 1111", "call_id": "a" * 32,
                            "payload": "SECRET-PAYLOAD", "call_text": "my pin is 1234"}) + "\n")
    r = e.admin.get("/api/audit?actor=worker")
    assert r.status_code == 200
    (row,) = r.json()["items"]
    assert set(row) == {"ts", "actor", "action", "resource", "outcome", "reason", "call_id"}
    raw = r.text
    assert "C1001" not in raw and "4111" not in raw and "SECRET" not in raw and "1234" not in raw and "a" * 32 not in raw
    assert row["resource"] == "[customer]" and row["ts"] == "2026-01-01T00:00:00Z"


def test_page_size_is_capped_and_filters_apply(tmp_path):  # mutants: le=100 removed, filter ignored
    e = plain(tmp_path, 7)
    a = e.admin.get("/api/audit?limit=5").json()
    b = e.admin.get("/api/audit?limit=5&offset=5").json()
    assert len(a["items"]) == 5 and a["total"] >= 7 and len(b["items"]) == a["total"] - 5 and a["chain"] == "off"
    for q in ("limit=101", "limit=0", "offset=-1", "offset=10001", "limit=x"):
        assert e.admin.get(f"/api/audit?{q}").status_code == 422, q
    only = e.admin.get("/api/audit?resource=tool:t3").json()
    assert only["total"] == 1 and only["items"][0]["resource"] == "tool:t3"
    assert e.admin.get("/api/audit?outcome=nope").json()["items"] == []


def test_chain_rows_listed_and_verify_ok_then_broken_when_tampered(tmp_path, monkeypatch):  # mutants: verify skipped, broken reported ok
    _, env = chain_world(tmp_path, monkeypatch)
    j = env.admin.get("/api/audit?action=tools.call").json()
    assert j["chain"] == "ok" and j["total"] == 2 and {i["resource"] for i in j["items"]} == {"tool:lookup_crm"}
    v = env.admin.get("/api/audit/verify").json()
    assert v["status"] == "verified" and v["rows"] >= 2 and v["segments"] >= 1 and v["code"] is None
    seg = sorted((tmp_path / "chain").rglob("audit-*.jsonl"))[0]
    seg.write_text(seg.read_text().replace("tool_ok", "tool_cap"))
    v = env.admin.get("/api/audit/verify").json()
    assert v["status"] == "broken" and v["code"]
    j = env.admin.get("/api/audit").json()  # the broken chain is never shown; the console's own rows still are
    assert j["chain"] == "broken" and "tool_cap" not in json.dumps(j) and not [i for i in j["items"] if i["actor"] == "worker"]


def test_verify_without_a_chain(tmp_path):
    assert plain(tmp_path).admin.get("/api/audit/verify").json()["status"] == "not_configured"

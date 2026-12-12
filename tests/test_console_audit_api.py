"""GET /api/audit and /api/audit/verify: audit.read (supervisor + superuser only), masked, bounded, tamper-aware."""
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from synapse.audit.keys import keygen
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
        assert e.sup.get(path).status_code == 200
        assert client(e, "superuser").get(path).status_code == 200
        assert e.admin.get(path).status_code == 200 and e.agent.get(path).status_code == 403
        anon = TestClient(e.app, base_url=ORIGIN, raise_server_exceptions=False)
        assert anon.get(path).status_code == 401
    held = {r for r, p in ROLE_PERMISSIONS.items() if "audit.read" in p}
    assert held == {"supervisor", "admin", "superuser"}


def test_nav_row_only_for_supervisor_admin_and_superuser():  # mutant: nav row with roles None for a role lacking the permission
    for role in ("agent", "flow_designer"):
        assert "/audit" not in [n["path"] for n in authz.nav(role)]
    for role in ("supervisor", "admin", "superuser"):
        assert "/audit" in [n["path"] for n in authz.nav(role)]
    assert [n for n in NAV if n[5] == "/audit"][0][4] == "audit.read"


def test_rows_are_whitelisted_and_masked(tmp_path):  # mutant: mask_display dropped, extra fields passed through
    e = plain(tmp_path)
    with open(tmp_path / "audit.jsonl", "a") as f:
        f.write(json.dumps({"ts": "2026-01-01T00:00:00Z", "actor": "worker", "action": "tools.call", "resource": "customer:C1001",
                            "outcome": "success", "reason": "4111 1111 1111 1111", "call_id": "a" * 32,
                            "payload": "SECRET-PAYLOAD", "call_text": "my pin is 1234"}) + "\n")
    r = client(e, "superuser").get("/api/audit?actor=worker")  # no calls.watch: the call id stays masked
    assert r.status_code == 200
    (row,) = r.json()["items"]
    assert set(row) == {"ts", "actor", "actor_name", "action", "resource", "outcome", "reason", "call_id"}
    assert row["actor_name"] is None
    raw = r.text
    assert "C1001" not in raw and "4111" not in raw and "SECRET" not in raw and "1234" not in raw and "a" * 32 not in raw
    assert row["resource"] == "[customer]" and row["ts"] == "2026-01-01T00:00:00Z"


def test_a_call_id_is_shown_only_to_who_may_open_the_call(tmp_path):  # mutants: id shown to all, id always masked, a non-id string passed through
    e = plain(tmp_path)
    call = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
    with open(tmp_path / "audit.jsonl", "a") as f:
        for cid in (call, "not-a-call-id-1234567890123456"):
            f.write(json.dumps({"ts": "2026-01-01T00:00:00Z", "actor": "worker", "action": "turn.model", "resource": "agent:front_door",
                                "outcome": "error", "reason": "first_token_deadline", "call_id": cid}) + "\n")
    ids = lambda c: sorted(i["call_id"] for i in c.get("/api/audit?action=turn.model").json()["items"])  # noqa: E731
    assert ids(e.sup) == sorted([call, "[token]"])  # a supervisor opens any call, so the id is a reference, not a secret
    assert call not in ids(client(e, "superuser")) and "[token]" in ids(client(e, "superuser"))


def test_a_staff_actor_is_shown_by_name_and_found_by_id_or_name(tmp_path):  # mutants: name not resolved, filter on id only
    e = plain(tmp_path)
    su = client(e, "superuser")
    sid = e.app.state.ctx.users.get_any(e.admin.id).staff_id
    for i, actor in enumerate((sid, "adm-9999", str(e.admin.id))):  # a staff id, nobody, a numeric id (no person)
        e.app.state.ctx.audit.write(actor, "tools.canary_set", f"tool:t{i}", "success", reason="ok")
    rows = {i["resource"]: i for i in su.get("/api/audit?action=tools.canary_set").json()["items"]}
    assert [rows[f"tool:t{i}"]["actor_name"] for i in range(3)] == ["alice", None, None]
    assert rows["tool:t0"]["actor"] == sid  # the stored id is kept for developers
    by_name = su.get("/api/audit?action=tools.canary_set&actor=alice").json()
    by_id = su.get(f"/api/audit?action=tools.canary_set&actor={sid}").json()
    assert by_name["total"] == 1 and by_id["total"] == 1


def test_a_user_named_like_a_system_actor_keeps_their_id_beside_the_name(tmp_path):
    e = plain(tmp_path)
    e.app.state.ctx.users.add_user("worker", PW, "agent")
    sid = e.app.state.ctx.users.get_any(e.app.state.ctx.users.find("worker")).staff_id
    for i, actor in enumerate((sid, "worker")):
        e.app.state.ctx.audit.write(actor, "tools.canary_set", f"tool:t{i}", "success", reason="ok")
    rows = {i["resource"]: (i["actor"], i["actor_name"]) for i in client(e, "superuser").get("/api/audit?action=tools.canary_set").json()["items"]}
    assert rows == {"tool:t0": (sid, "worker"), "tool:t1": ("worker", None)}  # the page shows both, so they never read alike


def test_a_name_runs_through_the_masker(tmp_path):  # mutant: mask_display dropped on actor_name
    e = plain(tmp_path)
    users = e.app.state.ctx.users
    users.add_user("abc12345", PW, "agent")
    e.app.state.ctx.audit.write(users.get_any(users.find("abc12345")).staff_id, "tools.canary_set", "tool:t0", "success", reason="ok")
    (row,) = client(e, "superuser").get("/api/audit?action=tools.canary_set").json()["items"]
    assert row["actor_name"] and "12345" not in row["actor_name"]


def test_a_name_is_shown_only_to_a_viewer_who_may_see_that_user(tmp_path):  # mutant: every user named (no visibility filter)
    e = plain(tmp_path)
    users = e.app.state.ctx.users
    ann, sam = users.get_any(e.agent.id), users.get_any(e.sup.id)
    a, g, s = users.get_any(e.admin.id).staff_id, ann.staff_id, sam.staff_id
    for actor in (a, g, s):
        e.app.state.ctx.audit.write(actor, "tools.canary_set", f"tool:{actor}", "success", reason="ok")

    def names(c, q=""):
        return {i["actor"]: i["actor_name"] for i in c.get(f"/api/audit?action=tools.canary_set{q}").json()["items"]}
    # a supervisor with no team: only themself; not the admin, not an agent outside their team
    assert names(e.sup) == {a: None, g: None, s: "sam"}
    assert e.sup.get("/api/audit?action=tools.canary_set&actor=alice").json()["total"] == 0  # no search by a hidden name
    team = users.create_team("night", e.sup.id)
    users.assign_team(e.sup.id, team)
    users.assign_team(e.agent.id, team)
    assert names(e.sup) == {a: None, g: "ann", s: "sam"}  # the agents of their own team
    assert names(client(e, "superuser")) == {a: "alice", g: "ann", s: "sam"}
    assert ann.name == "ann" and sam.name == "sam"


def test_page_size_is_capped_and_filters_apply(tmp_path):  # mutants: le=100 removed, filter ignored
    e = plain(tmp_path, 7)
    a = e.sup.get("/api/audit?limit=5").json()
    b = e.sup.get("/api/audit?limit=5&offset=5").json()
    assert len(a["items"]) == 5 and a["total"] >= 7 and len(b["items"]) == a["total"] - 5 and a["chain"] == "off"
    for q in ("limit=101", "limit=0", "offset=-1", "offset=10001", "limit=x"):
        assert e.sup.get(f"/api/audit?{q}").status_code == 422, q
    only = e.sup.get("/api/audit?resource=tool:t3").json()
    assert only["total"] == 1 and only["items"][0]["resource"] == "tool:t3"
    assert e.sup.get("/api/audit?outcome=nope").json()["items"] == []


def test_chain_rows_listed_and_verify_ok_then_broken_when_tampered(tmp_path, monkeypatch):  # mutants: verify skipped, broken reported ok
    _, env = chain_world(tmp_path, monkeypatch)
    j = env.sup.get("/api/audit?action=tools.call").json()
    assert j["chain"] == "ok" and j["total"] == 2 and {i["resource"] for i in j["items"]} == {"tool:lookup_crm"}
    v = env.sup.get("/api/audit/verify").json()
    assert v["status"] == "verified" and v["rows"] >= 2 and v["segments"] >= 1 and v["code"] is None
    seg = sorted((tmp_path / "chain").rglob("audit-*.jsonl"))[0]
    seg.write_text(seg.read_text().replace("tool_ok", "tool_cap"))
    v = env.sup.get("/api/audit/verify").json()
    assert v["status"] == "broken" and v["code"]
    j = env.sup.get("/api/audit").json()  # the broken chain is never shown; the console's own rows still are
    assert j["chain"] == "broken" and "tool_cap" not in json.dumps(j) and not [i for i in j["items"] if i["actor"] == "worker"]


def test_verify_without_a_chain(tmp_path):
    assert plain(tmp_path).sup.get("/api/audit/verify").json()["status"] == "not_configured"


def rooted(tmp_path, root):
    keygen(tmp_path / "keys")
    f = tmp_path / "audit.jsonl"
    return Env(tmp_path, tools=ToolsConfig(audit_files=(f,), audit_chain=(root, tmp_path / "keys")), audit=JsonlAudit(f, time.time))


def test_verify_on_a_missing_root_is_empty(tmp_path):
    r = rooted(tmp_path, tmp_path / "nope").sup.get("/api/audit/verify")
    assert r.status_code == 200 and r.json() == {"status": "empty", "segments": 0, "rows": 0, "code": None}


def test_verify_on_a_root_with_no_chain_is_empty(tmp_path):
    (tmp_path / "chain").mkdir()
    r = rooted(tmp_path, tmp_path / "chain").sup.get("/api/audit/verify")
    assert r.status_code == 200 and r.json() == {"status": "empty", "segments": 0, "rows": 0, "code": None}


def test_list_with_a_missing_root_reports_chain_ok_and_no_chain_rows(tmp_path):
    e = rooted(tmp_path, tmp_path / "nope")
    e.app.state.ctx.audit.write(7, "tools.canary_set", "tool:t", "success", reason="ok")
    j = e.sup.get("/api/audit").json()
    assert j["chain"] == "ok" and j["items"] and not [i for i in j["items"] if i["actor"] == "worker"]


def locked_root(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("chmod(0) does not stop root from reading")
    (tmp_path / "up").mkdir()
    (tmp_path / "up" / "chain").mkdir()
    (tmp_path / "up").chmod(0)
    return tmp_path / "up" / "chain"


def test_an_unreadable_root_is_503_on_verify_and_unreadable_on_the_list(tmp_path):
    e = rooted(tmp_path, locked_root(tmp_path))
    try:
        r = e.sup.get("/api/audit/verify")
        assert r.status_code == 503 and "audit_chain_unreadable" in r.text
        assert e.sup.get("/api/audit").json()["chain"] == "unreadable"
    finally:
        (tmp_path / "up").chmod(0o700)


def test_a_missing_root_with_a_bad_key_folder_is_still_unreadable(tmp_path):
    e = rooted(tmp_path, tmp_path / "nope")
    for f in (tmp_path / "keys").iterdir():
        f.unlink()
    (tmp_path / "keys" / "junk").write_text("x")
    r = e.sup.get("/api/audit/verify")
    assert r.status_code == 503 and "audit_chain_unreadable" in r.text
    assert e.sup.get("/api/audit").json()["chain"] == "unreadable"


# ---- refused verification attempts from call-state, merged into the list ------------------------------------------
REFUSED = [{"at": "2026-11-23T10:00:02Z", "call_ref": "7e8f90", "action": "otp_verify", "outcome": "refused"},
           {"at": "2026-11-23T10:00:01Z", "call_ref": "123456", "action": "handoff", "outcome": "refused"}]


def with_callstate(tmp_path, rows=REFUSED):
    from console_fixtures import calls_env
    f = tmp_path / "audit.jsonl"
    e = calls_env(tmp_path, tools=ToolsConfig(audit_files=(f,)), audit=JsonlAudit(f, time.time))
    e.cs.refusal_rows = {"items": rows}
    e.app.state.ctx.audit.write(7, "tools.canary_set", "tool:t0", "success", reason="ok")
    return e


def test_refusal_rows_merged_and_filtered(tmp_path):
    e = with_callstate(tmp_path)
    j = e.sup.get("/api/audit").json()
    assert j["refusals"] == "ok" and j["chain"] == "off"
    mine = [i for i in j["items"] if i["actor"] == "callstate"]
    assert mine == [{"ts": "2026-11-23T10:00:02Z", "actor": "callstate", "action": "otp_verify", "resource": "call:~7e8f90",
                     "outcome": "refused", "reason": None, "call_id": None, "actor_name": None},
                    {"ts": "2026-11-23T10:00:01Z", "actor": "callstate", "action": "handoff", "resource": "call:~123456",
                     "outcome": "refused", "reason": None, "call_id": None, "actor_name": None}]
    only = e.sup.get("/api/audit?actor=callstate").json()
    assert only["total"] == 2 and [i["action"] for i in only["items"]] == ["otp_verify", "handoff"]
    assert ("refusals_all", 500) in e.cs.requests


def test_callstate_down_keeps_the_log(tmp_path):
    e = with_callstate(tmp_path)
    e.cs.down = True
    r = e.sup.get("/api/audit")
    assert r.status_code == 200 and r.json()["refusals"] == "unavailable" and "1234" not in r.text
    assert [i["action"] for i in r.json()["items"] if i["actor"] != "callstate"] and not [i for i in r.json()["items"] if i["actor"] == "callstate"]


def test_bad_shape_and_slow_callstate_are_unavailable(tmp_path, monkeypatch):
    e = with_callstate(tmp_path)
    for bad in ({"items": "nope"}, ["x"], None):
        e.cs.refusal_rows = bad
        r = e.sup.get("/api/audit")
        assert r.status_code == 200 and r.json()["refusals"] == "unavailable" and r.json()["items"], bad
    import asyncio
    from synapse.console import audit_api
    monkeypatch.setattr(audit_api, "REFUSALS_TIMEOUT", 0.05)

    async def slow(limit):
        await asyncio.sleep(1)
    e.cs.refusals = slow
    r = e.sup.get("/api/audit")
    assert r.status_code == 200 and r.json()["refusals"] == "unavailable" and r.json()["items"]


def test_no_client_is_off(tmp_path):
    j = plain(tmp_path, 1).sup.get("/api/audit").json()
    assert j["refusals"] == "off" and j["items"]


def test_call_ref_digits_not_masked(tmp_path):
    items = with_callstate(tmp_path).sup.get("/api/audit?actor=callstate").json()["items"]
    assert "call:~123456" in [i["resource"] for i in items]


def test_other_resources_still_masked(tmp_path):
    e = with_callstate(tmp_path, [])
    for res in ("call:~123456", "call:123456", "call:~1234567", "x call:~123456", "call:~12345678901234"):  # the first: a console writer, not call-state
        e.app.state.ctx.audit.write(7, "tools.canary_set", res, "success", reason="ok")
    got = {i["resource"] for i in e.sup.get("/api/audit?action=tools.canary_set").json()["items"]}
    assert not any("123456" in g for g in got), got


def test_bad_refusal_rows_dropped(tmp_path):
    bad = [{**REFUSED[0], "action": "freeze_card"}, {**REFUSED[0], "call_ref": "7e8f901"}, {**REFUSED[0], "outcome": "allowed"},
           {**REFUSED[0], "call_ref": "7E8F90"}, "row", {**REFUSED[0], "customer_id": "C0001", "reason": "no match"}]
    r = with_callstate(tmp_path, bad).sup.get("/api/audit?actor=callstate")
    j = r.json()
    assert j["refusals"] == "ok" and j["total"] == 1 and j["items"][0]["reason"] is None
    assert "C0001" not in r.text and "no match" not in r.text


def test_refusal_actions_match_callstate():
    from synapse.callstate.refusals import REFUSAL_ACTIONS as upstream
    from synapse.console.calls_api import REFUSAL_ACTIONS
    assert REFUSAL_ACTIONS == upstream


def test_superuser_sees_the_refusal_rows(tmp_path):
    e = with_callstate(tmp_path)
    j = client(e, "superuser").get("/api/audit?actor=callstate").json()
    assert j["refusals"] == "ok" and [i["resource"] for i in j["items"]] == ["call:~7e8f90", "call:~123456"]


def test_refusal_time_must_be_a_stamp(tmp_path):
    rows = [{**REFUSED[0], "at": "4111 1111 1111 1111"}, {**REFUSED[1], "at": 1732350000}]
    items = with_callstate(tmp_path, rows).sup.get("/api/audit?actor=callstate").json()["items"]
    assert [i["ts"] for i in items] == [None, None] and len(items) == 2


def test_files_and_callstate_are_read_at_once(tmp_path, monkeypatch):
    """Handshake, not timing: the file read waits until the refusals fetch has run, which only happens if both are in flight."""
    import asyncio
    import threading
    from synapse.console import audit_api
    e = with_callstate(tmp_path)
    read, started, fetched, seen = audit_api.tail_rows, threading.Event(), threading.Event(), []

    def tail_rows(files):
        started.set()
        seen.append(fetched.wait(2))  # read one after the other, the fetch has not started yet: False after 2 s
        return read(files)

    async def refusals(limit):
        await asyncio.to_thread(started.wait, 2)
        fetched.set()
        return {"items": REFUSED}
    monkeypatch.setattr(audit_api, "tail_rows", tail_rows)
    e.cs.refusals = refusals
    j = e.sup.get("/api/audit").json()
    assert seen == [True] and j["refusals"] == "ok" and j["items"]


def test_rows_filter_by_call_id_for_any_audit_reader_and_a_bad_id_is_refused(tmp_path):
    e = plain(tmp_path, 2)
    mine, other = "a" * 32, "b" * 32
    with open(tmp_path / "audit.jsonl", "a") as f:
        for cid in (mine, other, mine):
            f.write(json.dumps({"ts": "2026-01-01T00:00:00Z", "actor": "worker", "action": "tools.call", "resource": "tool:lookup_crm",
                                "outcome": "success", "reason": "tool_ok", "call_id": cid}) + "\n")
    body = e.sup.get(f"/api/audit?call_id={mine}").json()
    assert body["total"] == 2 and {i["call_id"] for i in body["items"]} == {mine}
    masked = client(e, "superuser").get(f"/api/audit?call_id={mine}").json()
    assert masked["total"] == 2 and mine not in json.dumps(masked)  # filtered on the stored id, still never shown to this role
    assert e.sup.get("/api/audit?call_id=nothex").status_code == 422


def test_a_denied_end_call_names_who_tried_to_a_viewer_who_may_see_them(tmp_path):
    e = plain(tmp_path)
    assert e.admin.post("/api/calls/" + "c" * 32 + "/end", headers=e.admin.h).status_code == 403
    for viewer in (client(e, "superuser"), e.admin):  # a superuser sees all; the admin sees themself
        (row,) = viewer.get("/api/audit?action=calls.end&outcome=denied").json()["items"]
        assert row["actor"] == e.app.state.ctx.users.get_any(e.admin.id).staff_id and row["actor_name"] == "alice"
    (row,) = e.sup.get("/api/audit?action=calls.end&outcome=denied").json()["items"]  # by design: a supervisor may not read an admin's name
    assert row["actor"] == e.app.state.ctx.users.get_any(e.admin.id).staff_id and row["actor_name"] is None

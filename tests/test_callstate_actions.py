import json

from synapse.callstate.actions import read_actions


def rows(tmp_path, *rs, tail=""):
    p = tmp_path / "audit.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rs) + tail)
    return p


def row(action="freeze_card", outcome="allowed", call_id="c1", ts="2026-11-22T10:01:02+00:00", **kw):
    return {"ts": ts, "call_id": call_id, "customer_id": "C0001", "action": action, "outcome": outcome, "reason": "", **kw}


def test_actions_allowlist_and_mapping(tmp_path):
    p = rows(tmp_path, row(), row("order_card", "refused"), row("handoff", "refused"), row("tool_refused", "refused"))
    assert read_actions(p, "c1")["items"] == [{"at": "2026-11-22T10:01:02Z", "action": "freeze_card", "outcome": "done"},
                                              {"at": "2026-11-22T10:01:02Z", "action": "order_card", "outcome": "refused"}]


def test_actions_only_this_call(tmp_path):
    p = rows(tmp_path, row(call_id="c2"), row(call_id=None), row(action="order_card"))
    assert [i["action"] for i in read_actions(p, "c1")["items"]] == ["order_card"]


def test_actions_time_is_utc_z(tmp_path):
    p = rows(tmp_path, row(ts="2026-11-22T11:01:02+01:00"), row(ts="garbage"))
    assert [i["at"] for i in read_actions(p, "c1")["items"]] == ["2026-11-22T10:01:02Z", None]


def test_actions_skip_a_cut_line(tmp_path):
    p = rows(tmp_path, row(), tail='{"ts": "2026')
    assert len(read_actions(p, "c1")["items"]) == 1


def test_actions_never_leaks(tmp_path):
    p = rows(tmp_path, row(card_id="CARD-0001-A", reason="already frozen", agent="lost_card", trace_id="t" * 32, step="s"))
    out = read_actions(p, "c1")
    assert all(set(i) == {"at", "action", "outcome"} for i in out["items"])
    text = json.dumps(out)
    assert not any(s in text for s in ("C0001", "CARD-0001-A", "already frozen", "lost_card"))


def test_actions_cap(tmp_path):
    p = rows(tmp_path, *[row(ts=f"2026-11-22T10:00:{i % 60:02d}+00:00") for i in range(150)])
    out = read_actions(p, "c1")
    assert len(out["items"]) == 100 and out["truncated"] is True


def test_actions_missing_file(tmp_path):
    assert read_actions(tmp_path / "none", "c1") == {"items": [], "truncated": False}


def test_actions_through_create_app(tmp_path, monkeypatch):
    from tests.test_callstate_staff_wiring import STAFF, build, new
    from synapse.audit.keys import keygen
    keygen(tmp_path / "keys")
    monkeypatch.setenv("AUDIT_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("AUDIT_DIR", str(tmp_path / "audit"))
    app, c, _ = build(tmp_path, monkeypatch)
    try:
        cid = new(c, app)["call_id"]
        with (tmp_path / "audit.jsonl").open("a") as f:
            f.write(json.dumps(row(call_id=cid)) + "\n")
        r = c.get(f"/staff/calls/{cid}/actions", headers={"X-Staff-Token": STAFF})
        assert r.status_code == 200 and "freeze_card" in [i["action"] for i in r.json()["items"]]
        assert app.state.chain.degraded is False
    finally:
        app.state.chain.close()


def test_actions_show_real_acts_only(tmp_path):
    p = rows(tmp_path, row("tool.write"), row("tool.confirm"), row("get_balance"), row("joined"), row("list_cards"), row("tool.check"),
             row("tool.event"), row("handoff", "refused"), row("pay_invoice", "refused"), row("bad name!"))
    assert [i["action"] for i in read_actions(p, "c1")["items"]] == ["tool.write", "tool.confirm"]


def test_a_runtime_tool_write_names_its_tool_only_when_the_row_carries_it(tmp_path):
    p = rows(tmp_path, row("tool.write", reason="crm_profile"), row("tool.confirm", reason="crm_profile"),
             row("tool.write", "refused", reason="not confirmed"), row("freeze_card", reason="C0001 secret"))
    assert [i.get("tool") for i in read_actions(p, "c1")["items"]] == ["crm_profile", "crm_profile", None, None]

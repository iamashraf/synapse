"""Per prompt version usage from call-state's audit file: closed counts only, no customer ids, reasons or text."""
import json

from registry_fixture import build_fixture_registry

from synapse.callstate.prompt_usage import read_prompt_usage, running

A, B = "a" * 32, "b" * 32


def rows(path, *items):
    path.write_text("".join(json.dumps(i) + "\n" for i in items) + '{"cut line')


def pin(cid, v="v001", **kw):
    return {"call_id": cid, "customer_id": "cust_48213", "prompt_id": "lost_card", "prompt_version": v, "reason": "caller said 4929",
            "action": "message", "outcome": "allowed", **kw}


def test_counts_per_version_and_examples(tmp_path):
    log = tmp_path / "audit.jsonl"
    rows(log, pin(A), pin(A, action="handoff"), pin(A, action="freeze_card", outcome="refused"),
         pin(B, action="guard_flag"), pin(B, v="v002"), {"call_id": A, "action": "verify", "outcome": "refused"},  # no pin: not counted
         pin("not-a-call-id"), {**pin(A), "prompt_version": "v1"})
    got = read_prompt_usage(log, build_fixture_registry(tmp_path / "p"), {A: "hangup", B: "closed"}.get, lambda c: c == B)
    v1 = next(i for i in got["items"] if i["version"] == "v001")
    assert (v1["calls"], v1["refused"], v1["handoffs"], v1["guard_flags"], v1["to_person"]) == (2, 1, 1, 1, 1)
    assert v1["ended"] == {"hangup": 1, "closed": 1, "expired": 0}
    assert v1["examples"] == [{"call_id": A, "marks": ["refused"]}, {"call_id": B, "marks": ["guard", "person"]}]
    assert [i["version"] for i in got["items"]] == ["v001", "v002"] and got["running"]["lost_card"] == "v001"
    assert "cust_48213" not in json.dumps(got) and "4929" not in json.dumps(got)


def test_missing_file_and_bad_registry_are_empty(tmp_path):
    assert read_prompt_usage(tmp_path / "none", tmp_path, lambda c: None, lambda c: False) == {"running": {}, "items": []}
    (tmp_path / "registry.json").write_text("[]")
    assert running(tmp_path) == {}


def test_call_id_filter_keeps_that_call_only(tmp_path):
    log = tmp_path / "audit.jsonl"
    rows(log, pin(A), pin(B, v="v002"))
    got = read_prompt_usage(log, tmp_path, lambda c: None, lambda c: False, B)
    assert [(i["agent"], i["version"], i["calls"]) for i in got["items"]] == [("lost_card", "v002", 1)]

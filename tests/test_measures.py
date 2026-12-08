"""P11: the measure catalogue, its scorers over one two-agent call, targets, and what an old definition keeps."""
import asyncio
import json

import pytest
from pydantic import ValidationError

from synapse import measures
from synapse.callstate.health_calls import read_call_health
from synapse.studio.blocks.agent import AgentDef, Performance, Target

CID = "a" * 32


def _line(seq, agent, version, **timings):
    return {"seq": seq, "at": f"2026-12-01T10:00:{seq:02d}Z", "who": "agent", "text": "x",
            "by": {"agent": agent, "version": version}, "timings": timings}


def _call(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_text("".join(json.dumps({"call_id": CID, **r}) + "\n" for r in (
        {"action": "guard_flag", "outcome": "allowed", "ts": "2026-12-01T10:00:01+00:00"},
        {"action": "escalation.raise", "outcome": "ok", "reason": "escalation queued", "ts": "2026-12-01T10:00:03+00:00"})))
    lines = [_line(1, "front_door", "v001", first_audio_s=1.0, input_tokens=100, output_tokens=20, cost_usd=0.01),
             _line(3, "lost_card", "v002", first_audio_s=4.0, input_tokens=10, cost_usd=0.02)]
    call = {"id": CID, "created_at": 1_764_547_200.0, "transcript": lines}
    (item,) = read_call_health(log, [call], lambda cid: ({3: "weak", 1: "ok"}, 5))["items"]
    return {**item, "errors": [("tool", "2026-12-01T10:00:02+00:00"), ("loop", "2026-12-01T10:00:02+00:00")]}


def _values(row):
    return {m["id"]: m["value"] for m in row["measures"]}


def test_each_turn_is_credited_to_its_version_and_every_measure_scores(tmp_path):
    c = _call(tmp_path)
    (front,) = measures.report("front_door", [c], [], {CID: 0.05})
    (card,) = measures.report("lost_card", [c], [], {CID: 0.05})
    f, k = _values(front), _values(card)
    assert set(f) == set(measures.CATALOGUE)
    assert (front["version"], f["guardrail_violations"], f["human_escalation"], f["latency_p95"]) == ("v001", 1.0, 0.0, 1.0)
    assert (f["tokens_per_call"], f["cost_per_call"], f["output_quality"]) == (120, 0.01, 1.0)
    assert (card["version"], k["human_escalation"], k["guardrail_violations"], k["output_quality"]) == ("v002", 1.0, 0.0, 0.0)
    assert (f["task_success"], f["tool_failure"], f["loop_rate"], f["recovery_rate"]) == (1.0, 1.0, 1.0, 0.0)  # it took a person
    alone = {**c, "agents": [{**a, "escalated": False} for a in c["agents"]]}
    assert _values(measures.report("lost_card", [alone], [], {})[0])["recovery_rate"] == 1.0
    assert card["cost_per_success_usd"] == 0.05


def test_a_target_is_missed_only_with_enough_calls(tmp_path):
    c = _call(tmp_path)
    want = [{"id": "latency_p95", "target": 3.0, "blocks": True}]
    missed = lambda n: next(m for m in measures.report("lost_card", [c] * n, want, {})[0]["measures"] if m["id"] == "latency_p95")["missed"]  # noqa: E731
    assert not missed(measures.MIN_CALLS - 1) and missed(measures.MIN_CALLS)


def test_a_target_sets_its_own_minimum_calls(tmp_path):
    """A demo shows the release hold with a few calls: the minimum is per measure, 20 when unset."""
    c = _call(tmp_path)
    want = [{"id": "latency_p95", "target": 3.0, "blocks": True, "min_calls": 3}]
    row = lambda n: next(m for m in measures.report("lost_card", [c] * n, want, {})[0]["measures"] if m["id"] == "latency_p95")  # noqa: E731
    assert not row(2)["missed"] and row(3)["missed"] and (row(3)["min_calls"], row(3)["enough"]) == (3, True)
    assert measures.report("lost_card", [c] * 3, want, {})[0]["enough"]  # the version has enough for its smallest minimum
    unset = next(m for m in measures.report("lost_card", [c] * 3, [], {})[0]["measures"] if m["id"] == "latency_p95")
    assert (unset["min_calls"], unset["enough"]) == (measures.MIN_CALLS, False)
    assert measures.min_calls(want) == 3 and measures.min_calls([]) == measures.MIN_CALLS
    assert Target(id="loop_rate", target=0).min_calls == measures.MIN_CALLS
    assert "min_calls" not in Target(id="loop_rate", target=0).model_dump()  # the default keeps an existing definition's sha
    assert Target(id="loop_rate", target=0, min_calls=5).model_dump()["min_calls"] == 5
    with pytest.raises(ValidationError):
        Target(id="loop_rate", target=0, min_calls=0)


def test_judged_measures_cannot_block_and_a_measure_is_listed_once():
    for mid, (kind, _, _) in measures.CATALOGUE.items():
        if kind == "judged":
            with pytest.raises(ValidationError):
                Target(id=mid, target=0.5, blocks=True)
    with pytest.raises(ValidationError):
        Performance(measures=[Target(id="loop_rate", target=0), Target(id="loop_rate", target=1)])
    with pytest.raises(ValidationError):
        Target(id="not_a_measure", target=1)


def test_an_unset_performance_leaves_the_definition_as_it_was():
    from synapse.studio.seed import seed_bodies
    for body in seed_bodies().values():
        assert "performance" not in body and all("measures" not in s for s in body["scenarios"])
        again = AgentDef.model_validate({**body, "performance": {"criteria": "The card is blocked."}})
        assert again.model_dump(mode="json")["performance"]["measures"] == []


def test_the_reader_joins_the_worker_rows_and_the_scorecards(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from synapse.console import performance, store, tools_api
    from synapse.console.calls_api import CallsConfig

    log = tmp_path / "worker.jsonl"
    log.write_text(json.dumps({"call_id": CID, "action": "tools.call", "outcome": "error", "ts": "2026-12-01T10:00:02+00:00"}) + "\n")
    item = {k: v for k, v in _call(tmp_path).items() if k != "errors"}
    item["day"] = "9999-01-01"  # always inside the window

    async def health_calls():
        return {"items": [item]}

    db = store.init(tmp_path / "console")
    with store.tx(db) as c:
        c.execute("INSERT INTO review_scores(call_id, scorecard, scored_by, scored_at, version) VALUES(?,?,?,?,?)",
                  (CID, json.dumps([{"item": "x", "score": "no"}]), "u", 0.0, 1))
    reader = performance.Reader(CallsConfig(client=SimpleNamespace(health_calls=health_calls)),
                                tools_api.ToolsConfig(audit_files=(log,)), db)
    got = asyncio.run(reader("lost_card", []))
    assert next(m for m in got["versions"][0]["measures"] if m["id"] == "tool_failure")["value"] == 1.0
    assert got["judge"] == {"agree": 0, "n": 1}

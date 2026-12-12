"""Fleet health: GET /api/health/fleet over a fake call-state, a usage file and tools audit rows."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from console_fixtures import CallsConfig, Env, FakeCallState, calls_env
from synapse.console.tools_api import ToolsConfig

A, B, C = "a" * 32, "b" * 32, "c" * 32
URL = "/api/health/fleet"
TODAY = datetime.now(timezone.utc).date()


def day(back=0):
    return (TODAY - timedelta(days=back)).isoformat()


def call(cid, d=0, agent="lost_card", version="v001", gaps=(), refused=0, handoffs=0, guard_flags=0):
    return {"call_id": cid, "day": day(d), "agent": agent, "version": version, "refused": refused, "handoffs": handoffs,
            "guard_flags": guard_flags, "turns": [{"seq": i, "at": f"{day(d)}T10:00:0{i}Z", "first_audio_s": g} for i, g in enumerate(gaps)]}


def usage(cid, cost, at=None):
    return json.dumps({"event": "usage_summary", "call_id": cid, "service": "agent", "at": at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "agents": {"voice": {"requests": 1, "input": 10, "cache_read": 0, "cache_creation": 0, "output": 1, "cost_usd": cost}}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    f = tmp_path / "usage.jsonl"
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    audit = tmp_path / "tools-audit.jsonl"
    cs = FakeCallState()
    e = Env(tmp_path, calls=CallsConfig(client=cs), tools=ToolsConfig(audit_files=(audit,)))
    e.cs, e.usage_file, e.audit_file = cs, f, audit
    return e


def deadline(cid):
    return json.dumps({"ts": "2026-01-01T00:00:00Z", "actor": "worker", "action": "turn.model", "resource": "agent:lost_card",
                       "outcome": "error", "reason": "first_token_deadline", "call_id": cid}) + "\n"


def test_buckets_percentiles_rates_cost_and_worst_turns(env):
    env.cs.health = {"items": [call(A, gaps=[1.0, 9.0], refused=2, handoffs=1), call(B, gaps=[3.0], guard_flags=1),
                               call(C, 1, version="v002", gaps=[2.0]), call("d" * 32, 1, agent=None, version=None)]}
    env.usage_file.write_text("\n".join([usage(A, 0.08), usage(B, 0.01), usage(C, 0.02)]) + "\n")
    env.audit_file.write_text(deadline(A) + deadline(A))
    d = env.sup.get(URL).json()
    assert d["evidence"] == {"calls": "ok", "cost": "ok", "deadlines": "ok"} and d["budget_usd"] == 0.05
    today, none, older = d["rows"]
    assert (today["agent"], today["version"], today["calls"], today["turns"]) == ("lost_card", "v001", 2, 3)
    assert today["cost_usd"] == pytest.approx(0.09) and today["cost_calls"] == 2 and today["budget_breaches"] == 1
    assert (today["first_audio_p50_s"], today["first_audio_p95_s"]) == (3.0, 9.0)
    assert (today["refusal_rate"], today["guard_rate"], today["handoff_rate"], today["deadline_rate"]) == (0.5, 0.5, 0.5, 0.5)
    assert older["version"] == "v002" and older["day"] == day(1) and older["budget_breaches"] == 0 and older["deadline_rate"] == 0.0
    assert none["agent"] is None and none["cost_usd"] is None and none["first_audio_p50_s"] is None and none["cost_calls"] == 0
    assert [(w["call_id"], w["seq"], w["first_audio_s"]) for w in d["worst_turns"]] == [(A, 1, 9.0), (B, 0, 3.0), (C, 0, 2.0), (A, 0, 1.0)]
    assert d["worst_turns"][0]["agent"] == "lost_card" and d["worst_turns"][0]["day"] == day()


def test_an_unpriced_call_makes_the_bucket_cost_null_not_zero(env):
    env.cs.health = {"items": [call(A), call(B)]}
    env.usage_file.write_text(usage(A, 0.01) + "\n" + usage(B, None) + "\n")
    (row,) = env.sup.get(URL).json()["rows"]
    assert row["cost_usd"] is None and row["cost_calls"] == 2 and row["budget_breaches"] == 0


def test_the_window_drops_older_days_and_validates_days(env):
    env.cs.health = {"items": [call(A), call(B, 3)]}
    assert [r["day"] for r in env.sup.get(URL + "?days=3").json()["rows"]] == [day()]
    assert [r["day"] for r in env.sup.get(URL + "?days=4").json()["rows"]] == [day(), day(3)]
    assert env.sup.get(URL + "?days=0").status_code == 422 and env.sup.get(URL + "?days=91").status_code == 422


def test_a_missing_source_nulls_its_columns_and_says_so(env, monkeypatch):
    env.cs.health = {"items": [call(A, gaps=[1.0])]}
    monkeypatch.delenv("USAGE_SUMMARY_FILE")
    d = env.sup.get(URL).json()
    assert d["evidence"]["cost"] == "off" and d["rows"][0]["cost_usd"] is None and d["rows"][0]["deadline_rate"] == 0.0
    env.cs.down = True
    d = env.sup.get(URL).json()
    assert d["evidence"]["calls"] == "unavailable" and d["rows"] == [] and d["worst_turns"] == []


def test_deadlines_are_null_without_audit_files(tmp_path, monkeypatch):
    monkeypatch.delenv("USAGE_SUMMARY_FILE", raising=False)
    e = calls_env(tmp_path)
    e.cs.health = {"items": [call(A)]}
    d = e.sup.get(URL).json()
    assert d["evidence"]["deadlines"] == "off" and d["rows"][0]["deadline_rate"] is None


def test_garbage_from_call_state_is_unavailable_not_a_500(tmp_path):
    e = calls_env(tmp_path)
    e.cs.health = {"items": "nope"}
    assert e.sup.get(URL).json()["evidence"]["calls"] == "unavailable"


def test_one_malformed_call_row_is_dropped_not_a_500(env):
    bad = {"call_id": B, "agent": "lost_card", "turns": "x"}  # no day: used to raise KeyError in the report
    worse = {**call(C, gaps=[1.0]), "turns": [{"seq": 0, "at": "t", "first_audio_s": "slow"}]}
    env.cs.health = {"items": [call(A, gaps=[2.0]), bad, worse]}
    r = env.sup.get(URL)
    assert r.status_code == 200 and [row["calls"] for row in r.json()["rows"]] == [1]


def test_only_cost_readers_see_it(env):
    assert env.sup.get(URL).status_code == 200
    assert env.agent.get(URL).status_code == 403 and env.admin.get(URL).status_code == 403


def test_performance_read_drops_a_malformed_call_row(env):
    import asyncio
    from synapse.console.performance import Reader
    good = {**call(A), "agents": [{"agent": "lost_card", "version": "v001"}]}
    env.cs.health = {"items": [good, {"call_id": B, "agents": [{"version": "v1"}]}, {**good, "call_id": C, "agents": [1]}, {**good, "call_id": "d" * 32, "day": None}]}
    got = asyncio.run(Reader(CallsConfig(client=env.cs), ToolsConfig(audit_files=(env.audit_file,)), env.audit_file.parent / "x.db").calls_for("lost_card"))
    assert [c["call_id"] for c in got] == [A]

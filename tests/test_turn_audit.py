"""A turn the caller did not hear as the model meant it (an output check failed, the first token missed its
deadline, the model call failed) writes a worker audit row with a closed reason; the memory ids a turn fetched ride on
its metrics line. Ids and codes only: never the reply, a fact's text or an error message."""
import asyncio
import json
import logging
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from synapse.audit.keys import KeyRing, keygen
from synapse.audit.verify import chain_dirs, segments, verify_dir
from synapse.workers.common import LlmFailures, audit_rows, MemoryClient, TurnEvidence, log_turn_metrics

CALL = uuid.uuid4().hex
ITEM = SimpleNamespace(role="assistant", metrics={})


@pytest.fixture
def jsonl(tmp_path, monkeypatch):
    monkeypatch.setenv("TOOLS_AUDIT_JSONL", "1")
    monkeypatch.setenv("TOOLS_AUDIT_FILE", str(tmp_path / "tools-audit.jsonl"))
    return tmp_path / "tools-audit.jsonl"


def rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def turn(**counts) -> dict:
    f = LlmFailures()
    for _ in range(counts.get("filtered", 0)):
        f.filtered_reply()
    f.deadlines = counts.get("deadlines", 0)
    f.codes, f.retries = counts.get("codes", []), counts.get("retries", 0)
    return f.take()


def test_a_clean_turn_writes_no_row(jsonl):
    log_turn_metrics(ITEM, CALL, "lost_card", turn(), {})
    assert rows(jsonl) == []


def test_a_filtered_reply_writes_one_refused_row(jsonl):
    log_turn_metrics(ITEM, CALL, "lost_card", turn(filtered=1), {})
    assert [(r["action"], r["resource"], r["outcome"], r["reason"], r["call_id"]) for r in rows(jsonl)] == [
        ("turn.output", "agent:lost_card", "refused", "output_filtered", CALL)]


def test_a_missed_deadline_and_a_failed_call_each_write_an_error_row(jsonl):
    log_turn_metrics(ITEM, CALL, "front_door", turn(deadlines=1, codes=["APIConnectionError"]), {})
    assert [(r["action"], r["outcome"], r["reason"]) for r in rows(jsonl)] == [
        ("turn.model", "error", "first_token_deadline"), ("turn.model", "error", "model_failed")]


def test_a_retry_that_then_answered_is_not_a_failure(jsonl):
    log_turn_metrics(ITEM, CALL, "front_door", turn(codes=["529"], retries=1), {})
    assert rows(jsonl) == []


def test_a_user_line_writes_no_row(jsonl):
    log_turn_metrics(SimpleNamespace(role="user", metrics={}), CALL, "front_door", None, None)
    assert rows(jsonl) == []


def test_no_audit_sink_never_stops_the_turn(monkeypatch, caplog):
    monkeypatch.delenv("TOOLS_AUDIT_JSONL", raising=False)
    monkeypatch.delenv("TOOLS_AUDIT_KEY_DIR", raising=False)
    with caplog.at_level(logging.INFO):
        log_turn_metrics(ITEM, CALL, "lost_card", turn(filtered=1), {})
    assert '"turn_metrics"' in caplog.text and "turn audit unavailable: ValueError" in caplog.text


def test_the_row_lands_on_the_verified_chain_under_its_own_rule(tmp_path, monkeypatch):
    keygen(tmp_path / "keys")
    monkeypatch.delenv("TOOLS_AUDIT_JSONL", raising=False)
    monkeypatch.setenv("TOOLS_AUDIT_DIR", str(tmp_path / "chain"))
    monkeypatch.setenv("TOOLS_AUDIT_KEY_DIR", str(tmp_path / "keys"))
    log_turn_metrics(ITEM, CALL, "lost_card", turn(deadlines=1), {})
    (d,) = [d for d in chain_dirs(tmp_path / "chain") if segments(d)]
    assert verify_dir(d, KeyRing(tmp_path / "keys")).ok
    (row,) = [json.loads(x) for s in segments(d) for x in s.read_text().splitlines() if '"turn.model"' in x]
    assert (row["rule_id"], row["decision"], row["reason"], row["resource"]) == ("P-TURN", "error", "first_token_deadline", "agent:lost_card")



CONTEXT_REASONS = ("context_budget", "context_overflow", "context_limit", "summary_failed", "summary_withheld")
WORKER_ROWS = [*(("turn.context", r) for r in CONTEXT_REASONS), ("flow.engine", "engine_direct"), ("flow.engine", "engine_langgraph"),
               ("flow.graph", "graph_mismatch"), ("flow.graph", "graph_failed"), ("turn.cost", "cost_limit"), ("turn.loop", "repeat_limit"),
               *(("route.caller_need", f"route_{c}") for c in ("unknown_target", "not_in_step", "busy", "finish_first", "provider_down",
                                                             "no_edge", "verify_first", "refused", "handed", "interrupted", "failed", "record_invalid"))]


def test_every_worker_reason_is_written_by_the_jsonl_sink(jsonl):
    """One row per reason, through the real sink, codes only."""
    audit_rows(CALL, "front_door", [(a, "error", r) for a, r in WORKER_ROWS])
    assert [(r["action"], r["reason"]) for r in rows(jsonl)] == WORKER_ROWS


def test_every_worker_reason_lands_on_the_verified_chain(tmp_path, monkeypatch):
    keygen(tmp_path / "keys")
    monkeypatch.delenv("TOOLS_AUDIT_JSONL", raising=False)
    monkeypatch.setenv("TOOLS_AUDIT_DIR", str(tmp_path / "chain"))
    monkeypatch.setenv("TOOLS_AUDIT_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("AUDIT_STRICT", "1")
    audit_rows(CALL, "front_door", [(a, "success", r) for a, r in WORKER_ROWS])
    (d,) = [d for d in chain_dirs(tmp_path / "chain") if segments(d)]
    assert verify_dir(d, KeyRing(tmp_path / "keys")).ok
    got = [json.loads(x) for s in segments(d) for x in s.read_text().splitlines() if CALL in x]
    assert [(r["action"], r["reason"]) for r in got] == WORKER_ROWS

def memory_client(evidence, body: dict) -> MemoryClient:
    return MemoryClient(CALL, "t", agent="lost_card", evidence=evidence,
                        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body)))


def test_recalled_ids_ride_on_the_next_metrics_line_and_never_the_text():
    e = TurnEvidence()
    asyncio.run(memory_client(e, {"entries": [{"id": 7, "kind": "summary", "ts": "x", "text": "Prefers email"},
                                              {"id": 3, "kind": "checkpoint", "ts": "x", "text": "freeze"}]}).recall("card"))
    asyncio.run(memory_client(e, {"episodes": [], "facts": [{"id": "f-1a2b", "ts": "x", "tier": "t", "text": "Lives in Leeds"}]})
                .recall_pack("card"))
    out = e.take(ITEM)
    assert out["memory_ids"] == ["summary:7", "checkpoint:3", "fact:f-1a2b"]
    assert "Leeds" not in json.dumps(out) and "email" not in json.dumps(out)
    assert e.take(ITEM)["memory_ids"] == []


def test_a_pack_without_ids_records_nothing():
    e = TurnEvidence()
    asyncio.run(memory_client(e, {"episodes": [], "facts": [{"ts": "x", "tier": "t", "text": "Lives in Leeds"}]}).recall_pack())
    assert e.take(ITEM)["memory_ids"] == []


def test_a_worker_audit_write_never_blocks_the_event_loop(monkeypatch):
    """A chain write fsyncs twice: it runs on the audit thread, in order, while the call's coroutines go on."""
    import threading
    from synapse.workers import connector_tools
    released, seen = threading.Event(), []

    class Slow:
        def write(self, actor, action, resource, outcome, call_id=None, reason=None, known=frozenset()):
            seen.append((reason, released.wait(2)))
    monkeypatch.setattr(connector_tools, "audit_sink", lambda env: Slow())

    async def go():
        async def other():
            released.set()
        audit_rows(CALL, "front_door", [("flow.graph", "error", "graph_mismatch"), ("flow.graph", "error", "graph_failed")])
        await other()
        await asyncio.get_running_loop().run_in_executor(connector_tools.audit_pool(), lambda: None)
    asyncio.run(go())
    assert seen == [("graph_mismatch", True), ("graph_failed", True)]


def test_a_builtin_tool_row_names_the_tool_as_its_resource(jsonl):
    audit_rows(CALL, "front_door", [("tools.call", "success", "tool_ok")], resource="tool:end_call")
    assert [(r["action"], r["resource"], r["reason"]) for r in rows(jsonl)] == [("tools.call", "tool:end_call", "tool_ok")]


def test_a_long_registered_agent_name_still_lands_on_the_chain(tmp_path, monkeypatch):
    """A 40-letter agent name looks like a token to the scan: the row names the agent the worker pinned, so it passes known."""
    keygen(tmp_path / "keys")
    monkeypatch.delenv("TOOLS_AUDIT_JSONL", raising=False)
    monkeypatch.setenv("TOOLS_AUDIT_DIR", str(tmp_path / "chain"))
    monkeypatch.setenv("TOOLS_AUDIT_KEY_DIR", str(tmp_path / "keys"))
    agent = "a_long_registered_agent_name_of_forty_"[:40]
    audit_rows(CALL, agent, [("turn.model", "error", "model_failed")])
    (d,) = [d for d in chain_dirs(tmp_path / "chain") if segments(d)]
    got = [json.loads(x) for s in segments(d) for x in s.read_text().splitlines() if CALL in x]
    assert [(r["resource"], r["reason"]) for r in got] == [(f"agent:{agent}", "model_failed")]

"""The Explain trail of one call: the policy rule behind each bank and connector decision rides on call-state's own row."""
import json
import re

from test_callstate import env, mk  # noqa: F401
from test_callstate_account import post, ready
from test_callstate_connector_gate import call, gate, on_flow

RULE = re.compile(r"P[0-9A-Za-z-]{1,8}")


def rows(audit, action):
    return [r for r in map(json.loads, audit.read_text().splitlines()) if r["action"] == action]


def test_a_bank_read_names_the_rule_that_allowed_or_refused_it(env):
    c, _, audit = env
    post(c, mk(c), "get_balance")  # unverified: refused by the policy
    post(c, ready(c), "get_balance")
    refused, allowed = rows(audit, "get_balance")
    assert refused["outcome"] == "refused" and RULE.fullmatch(refused["rule"])
    assert allowed["outcome"] == "allowed" and RULE.fullmatch(allowed["rule"])


def test_a_connector_gate_names_its_rule(tmp_path, monkeypatch):
    h = on_flow(tmp_path, monkeypatch)
    assert gate(h) == {"ok": True}
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"
    assert gate(h) == {"refused": "not in step"}
    allowed, refused = [r for r in h.audit() if r["action"] == "tool.connector_call"]
    assert RULE.fullmatch(allowed["rule"])
    assert "rule" not in refused  # the policy allowed it; the flow step refused it


# ---------- per-turn tool runs: latency and attempts, worker to call-state to the console

def test_each_tool_run_of_a_turn_carries_its_latency_and_attempts_to_call_state():
    from synapse.callstate.transcript_routes import Timings
    from synapse.workers.common import TurnEvidence, turn_timings
    ev = TurnEvidence()
    ev.tool("get_balance", 0.21)
    ev.tool("lookup_crm", 1.5, attempts=2)
    ev.tool("Bad Name", 0.1)  # never a shape call-state would refuse
    out = turn_timings(ev.take(None))
    assert out["tools"] == [{"name": "get_balance", "s": 0.21}, {"name": "lookup_crm", "s": 1.5, "attempts": 2}]
    Timings.model_validate(out)


def test_call_state_serves_the_tool_runs_on_the_turn_and_the_console_keeps_them():
    from synapse.callstate.transcript import turns
    from synapse.console.calls_api import TurnTiming
    runs = [{"name": "lookup_crm", "s": 1.5, "attempts": 2}]
    got = turns([{"seq": 3, "at": "2026-12-01T10:00:20Z", "who": "agent", "timings": {"stt_s": [], "tools": runs}}])
    assert got[0]["tools"] == runs
    assert TurnTiming.model_validate(got[0]).model_dump()["tools"] == runs


def test_a_connector_tool_run_lands_in_the_turns_evidence(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from test_connector_tools import active_crm
    from synapse.workers import connector_tools
    from synapse.workers.common import TurnEvidence
    active_crm(tmp_path / "a", monkeypatch)
    ev = TurnEvidence()
    rt = connector_tools.from_env(client=None)
    asyncio.run(rt.call("not_registered", "c" * 32, {}, SimpleNamespace(userdata=SimpleNamespace(evidence=ev))))
    assert [r["name"] for r in ev.tool_runs] == ["not_registered"] and ev.tool_runs[0]["s"] >= 0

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
    assert gate(h)["ok"] is True  # the grant also names the verified caller for a customer_data connector
    call(h)["flow"]["pos"]["step"] = "freeze_confirm"
    assert gate(h) == {"refused": "not in step", "code": "tool_not_in_step"}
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
    assert [{k: v for k, v in r.items() if k != "from_s"} for r in out["tools"]] == [{"name": "get_balance", "s": 0.21}, {"name": "lookup_crm", "s": 1.5, "attempts": 2}]
    Timings.model_validate(out)


def test_call_state_serves_the_tool_runs_on_the_turn_and_the_console_keeps_them():
    from synapse.callstate.transcript import turns
    from synapse.console.calls_api import TurnTiming
    runs = [{"name": "lookup_crm", "s": 1.5, "attempts": 2}]
    got = turns([{"seq": 3, "at": "2026-12-01T10:00:20Z", "who": "agent", "timings": {"stt_s": [], "tools": runs}}])
    assert got[0]["tools"] == runs
    assert TurnTiming.model_validate(got[0]).model_dump()["tools"] == [{**runs[0], "args": None, "public": None, "result": None, "outcome": None, "from_s": None}]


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


# ---------- per-turn model and tokens: input and output, worker to the console

def test_a_turn_carries_its_model_and_output_tokens():
    from types import SimpleNamespace
    from synapse.callstate.transcript_routes import Timings
    from synapse.workers.common import TurnEvidence, turn_timings
    ev = TurnEvidence()
    ev.model = "claude-sonnet-4-5"
    ev._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=1000, prompt_cached_tokens=200,
                               cache_creation_tokens=0, completion_tokens=120))
    out = turn_timings(ev.take(None))
    assert out["input_tokens"] == 800 and out["output_tokens"] == 120 and out["model"] == "claude-sonnet-4-5"
    Timings.model_validate(out)
    assert "model" not in turn_timings({**ev.take(None), "model": "x y"})  # a shape call-state would refuse is left out


def test_call_state_and_the_console_keep_model_and_output_tokens():
    from synapse.callstate.transcript import turns
    from synapse.console.calls_api import TurnTiming
    got = turns([{"seq": 3, "at": "2026-12-01T10:00:20Z", "who": "agent",
                  "timings": {"stt_s": [], "input_tokens": 9, "output_tokens": 40, "model": "ollama/qwen2.5:7b"}}])
    assert got[0]["output_tokens"] == 40 and got[0]["model"] == "ollama/qwen2.5:7b"
    dumped = TurnTiming.model_validate(got[0]).model_dump()
    assert dumped["output_tokens"] == 40 and dumped["model"] == "ollama/qwen2.5:7b"


# ---------- memory: what each turn read, what the call wrote

def test_a_turn_carries_how_many_memory_items_it_read_by_kind_never_the_ids():
    from synapse.callstate.transcript import turns
    from synapse.callstate.transcript_routes import Timings
    from synapse.console.calls_api import TurnTiming
    from synapse.workers.common import TurnEvidence, turn_timings
    ev = TurnEvidence()
    ev.memory("fact", [{"id": 1}, {"id": 2}])
    ev.memory("summary", [{"id": 9}])
    out = turn_timings(ev.take(None))
    assert out["memory_reads"] == {"fact": 2, "summary": 1}
    Timings.model_validate(out)
    got = turns([{"seq": 3, "at": "2026-12-01T10:00:20Z", "who": "agent", "timings": {"stt_s": [], "memory_reads": {"fact": 2}}}])
    assert got[0]["memory_reads"] == {"fact": 2}
    assert TurnTiming.model_validate(got[0]).model_dump()["memory_reads"] == {"fact": 2}


def test_the_hang_up_memory_writes_are_audited_for_the_call(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from synapse.workers import common
    rows = []
    monkeypatch.setattr(common, "audit_rows", lambda call_id, agent, r: rows.extend((call_id, *x) for x in r))
    monkeypatch.setattr(common, "summarise", lambda *a, **k: asyncio.sleep(0, "short summary"))

    class Mem:
        call_id = "c" * 32
        def __init__(self, fail=()):
            self.fail = fail
        async def save(self, kind, text):
            if kind in self.fail:
                raise RuntimeError
    msg = SimpleNamespace(role="user", text_content="hello")
    session = SimpleNamespace(userdata=SimpleNamespace(forgotten=False), history=SimpleNamespace(messages=lambda: [msg]))
    asyncio.run(common.save_call_memory(session, Mem()))
    asyncio.run(common.save_call_memory(session, Mem(fail=("summary",))))
    assert [r[1:] for r in rows] == [("memory.save", "success", "memory_transcript"), ("memory.save", "success", "memory_summary"),
                                     ("memory.save", "success", "memory_transcript"), ("memory.save", "error", "memory_summary")]
    assert {r[0] for r in rows} == {"c" * 32}


# ---------- tool arguments and results, under today's customer-data hiding

def test_a_tool_run_shows_handles_and_flags_withholds_every_other_argument_and_customer_data_results():
    from synapse.callstate.transcript_routes import Timings
    from synapse.workers.common import TurnEvidence, turn_timings
    ev = TurnEvidence()
    ev.tool("request_freeze", 0.3, args={"card": "card-2", "confirmed": True, "note": "John Smith 4111"}, result='{"last4": "1111"}')
    ev.tool("search_knowledge", 0.4, args={"query": "fees for John"}, result="Lost card fees: none for a first replacement.")
    ev.tool("lookup_crm", 1.1, attempts=1, outcome="ok")
    runs = turn_timings(ev.take(None))["tools"]
    assert runs[0]["args"] == {"card": "card-2", "confirmed": True, "note": "withheld"} and runs[0]["result"] == "withheld"
    assert runs[1]["args"] == {"query": "withheld"} and runs[1]["result"].startswith("Lost card fees")  # public: the knowledge text
    assert runs[2]["outcome"] == "ok" and "result" not in runs[2]
    assert "John" not in json.dumps(runs) and "4111" not in json.dumps(runs)
    Timings.model_validate({"tools": runs})


def test_timed_tool_records_the_arguments_and_result():
    import asyncio
    from types import SimpleNamespace
    from synapse.workers.base import timed_tool
    from synapse.workers.common import TurnEvidence
    ev = TurnEvidence()

    class A:
        @timed_tool
        async def list_cards(self, context, card="card-1"):
            return "cards"
    asyncio.run(A().list_cards(SimpleNamespace(userdata=SimpleNamespace(evidence=ev)), card="card-1"))
    assert ev.tool_runs[0]["args"] == {"card": "card-1"} and ev.tool_runs[0]["result"] == "withheld"


def test_the_console_masks_a_public_result_again_and_keeps_closed_arguments():
    from synapse.console.calls_api import TurnTiming
    t = TurnTiming.model_validate({"seq": 1, "stt_s": [], "llm_ttft_s": [], "tts_ttfb_s": [],
                                   "tools": [{"name": "search_knowledge", "s": 0.4, "args": {"query": "withheld"}, "result": "call 4111111111111111"}]})
    run = t.model_dump()["tools"][0]
    assert run["args"] == {"query": "withheld"} and "4111111111111111" not in run["result"]


def test_a_turn_names_the_kind_and_date_of_each_memory_item_it_read_never_its_text():
    from synapse.callstate.transcript import turns
    from synapse.callstate.transcript_routes import Timings
    from synapse.console.calls_api import TurnTiming
    from synapse.workers.common import TurnEvidence, turn_timings
    ev = TurnEvidence()
    ev.memory("fact", [{"id": "f1", "ts": "2026-11-30T10:00:00Z", "text": "prefers email, John"}])
    ev.memory("episode", [{"ts": "2026-11-28T09:00:00Z", "summary": "lost card"}])  # an episode has no id: still a source
    out = turn_timings(ev.take(None))
    assert out["memory_sources"] == [{"kind": "fact", "at": "2026-11-30"}, {"kind": "episode", "at": "2026-11-28"}]
    assert out["memory_reads"] == {"fact": 1, "episode": 1} and "John" not in json.dumps(out)
    Timings.model_validate(out)
    got = turns([{"seq": 3, "at": "x", "who": "agent", "timings": {"stt_s": [], "memory_sources": out["memory_sources"]}}])
    assert TurnTiming.model_validate(got[0]).model_dump()["memory_sources"] == out["memory_sources"]

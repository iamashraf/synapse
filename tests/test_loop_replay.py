"""The replay harness: a recorded call's masked caller turns, re-run in the in-process sandbox for the active and a
candidate version, then diffed. Fakes only: no model, no credit."""
import json
import re
import stat

import pytest
from fake_claude import FakeSDK
from fake_llm import FakeLLM, call, say

from synapse.evals.client import ClaudeClient
from synapse.loop import replay
from synapse.providers.config import ProvidersConfig
from synapse.providers.factory import make_livekit_llm
from synapse.providers.registry import Providers
from synapse.sim.llm import budgeted_llm
from synapse.sim.scenario import Keypad, Say

CARD = "4111 1111 1111 1234"


def recorded(*lines, agent="lost_card"):
    return {"id": "f" * 26 + "abc123", "agent": agent, "tier": "strong_verified",
            "transcript": [{"seq": i, "who": who, "text": text, "final": True} for i, (who, text) in enumerate(lines)]}


class Priced(FakeLLM):
    @property
    def model(self) -> str:
        return "claude-haiku-5-5"


def test_only_caller_turns_are_replayed_and_they_are_masked_again():
    src = replay.source_from(recorded(("agent", "Hello"), ("caller", f"my card is {CARD}"), ("caller", "  "),
                                      ("caller", "freeze it")))
    assert src.turns[1] == "freeze it" and len(src.turns) == 2
    assert "1111 1111" not in src.turns[0] and "4111" not in src.turns[0]


def test_a_long_turn_is_cut_after_masking_and_the_cut_is_reported():
    src = replay.source_from(recorded(("caller", "x" * 500)))
    assert len(src.turns[0]) == replay.MAX_TURN_CHARS and src.cut == [0]


def test_turns_past_the_step_cap_are_dropped_and_counted():
    lines = [("caller", f"turn {i}") for i in range(20)]
    sc, src = replay.scenario_for(replay.source_from(recorded(*lines)), verify=Keypad(customer="C1001", card="debit"))
    assert isinstance(sc.steps[0], Keypad) and len(sc.steps) == replay.MAX_STEPS
    assert src.dropped == 20 - (replay.MAX_STEPS - 1) and all(isinstance(s, Say) for s in sc.steps[1:])


def test_a_call_with_no_caller_turns_or_no_agent_is_refused():
    with pytest.raises(ValueError, match="caller"):
        replay.source_from(recorded(("agent", "Hello")))
    with pytest.raises(ValueError, match="agent"):
        replay.source_from(recorded(("caller", "hi"), agent=None))
    with pytest.raises(ValueError, match="specialist"):
        replay.source_from(recorded(("caller", "hi"), agent="front_door"))


def test_the_agent_can_be_named_when_the_record_has_none():
    assert replay.source_from(recorded(("caller", "hi"), agent=None), agent="lost_card").agent == "lost_card"


def reading(tools=(), refusals=(), cost=0.0, ttft=()):
    return replay.Reading(list(tools), list(refusals), cost, list(ttft), [], None)


def test_diff_reports_added_and_removed_as_multisets():
    d = replay.diff(reading(["list_cards", "request_freeze", "request_freeze"], ["handoff"], 0.002, [0.4, 0.6]),
                    reading(["list_cards", "request_freeze"], [], 0.001, [0.3]))
    assert d["tool_calls"] == {"added": [], "removed": ["request_freeze"]}
    assert d["refusals"] == {"added": [], "removed": ["handoff"]}
    assert d["cost_usd"] == pytest.approx(-0.001)
    assert d["first_token_s"]["active"] == {"requests": 2, "p50": 0.5, "max": 0.6}
    assert d["first_token_s"]["candidate"] == {"requests": 1, "p50": 0.3, "max": 0.3}


def test_an_unpriced_run_has_no_cost_delta_and_no_output_requests_have_no_first_token():
    d = replay.diff(reading(cost=None), reading(ttft=[]))
    assert d["cost_usd"] is None and d["first_token_s"]["candidate"] == {"requests": 0, "p50": None, "max": None}


def run_replay(tmp_path, active_llm, cand_llm, lines=(("caller", "Freeze my debit card."),)):
    src = replay.source_from(recorded(*lines))
    active = replay.Variant("active", None, lambda: active_llm, ClaudeClient(100_000, sdk=FakeSDK([])))
    cand = replay.Variant("candidate", "candidate prompt text", lambda: cand_llm, ClaudeClient(100_000, sdk=FakeSDK([])))
    return replay.replay(src, active, cand, verify=Keypad(customer="C1001", card="debit"),
                         results_dir=tmp_path, replay_id="r-test")


def test_replay_diffs_tool_calls_cost_and_first_token(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.sim_runner, "compose_prompt", lambda agent, raw: raw)
    active = Priced([call("Freeze my debit card.", "request_freeze", card="card-1")], usage=(1000, 50))
    cand = Priced([say("Freeze my debit card.", "I cannot help with that.")], usage=(2000, 10))
    report = run_replay(tmp_path, active, cand)
    assert report["active"]["tool_calls"] == ["request_freeze"] and report["candidate"]["tool_calls"] == []
    assert report["diff"]["tool_calls"] == {"added": [], "removed": ["request_freeze"]}
    assert report["active"]["cost_usd"] > 0 and report["candidate"]["cost_usd"] > 0
    assert report["diff"]["first_token_s"]["active"]["requests"] >= 1
    assert report["candidate"]["error"] is None and report["source"]["verify"] == "debit"
    assert "candidate prompt text" not in json.dumps(report)
    assert len(report["candidate"]["prompt_sha256"]) == 64 and report["active"]["prompt_sha256"] is None


def test_the_report_file_is_private_and_masked(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.sim_runner, "compose_prompt", lambda agent, raw: raw)
    leak = f"Your card {CARD} is safe."
    report = run_replay(tmp_path, Priced([say("Freeze my debit card.", leak)]), Priced([say("Freeze my debit card.", leak)]))
    path = tmp_path / "r-test" / "report.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = path.read_text()
    # the report holds timing floats: a bare "4111" substring turns up in one by chance (0.15408406034111977)
    assert not re.search(r"(?<![\d.])4111(?!\d)", text) and "1111 1111" not in text and "C1001" not in text
    assert report["active"]["replies"] and report["source"]["call_id_tail"] == "abc123"


def test_a_model_outage_in_one_variant_is_recorded_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.sim_runner, "compose_prompt", lambda agent, raw: raw)

    class Down(Priced):
        def chat(self, **kw):
            raise replay.ClaudeUnavailable("down")

    report = run_replay(tmp_path, Priced([say("Freeze my debit card.", "Sure.")]), Down([]))
    assert report["candidate"]["error"] == "ModelUnavailable" and report["active"]["error"] is None
    assert report["diff"] is None


def test_make_livekit_llm_builds_a_named_entry_without_the_role_fallback(tmp_path):
    cfg = {"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
                                         "b": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"}},
           "roles": {"voice": {"provider": "a", "fallback": ["b"]}}}
    reg = Providers(ProvidersConfig.model_validate(cfg), env={})
    assert make_livekit_llm("voice", registry=reg, entry="b").model == "claude-sonnet-5-5"
    with pytest.raises(ValueError, match="unknown entry"):
        make_livekit_llm("voice", registry=reg, entry="nope")


def test_budgeted_llm_passes_the_entry_on(monkeypatch):
    seen = {}
    monkeypatch.setattr("synapse.sim.llm.make_livekit_llm", lambda role, **kw: seen.update(kw) or FakeLLM([]))
    budgeted_llm(ClaudeClient(1000, sdk=FakeSDK([])), "c", entry="b")
    assert seen["entry"] == "b"


def test_script_parses_verify_and_refuses_a_bad_one():
    from scripts import replay as cli
    assert cli.parse_verify("C1001:debit") == Keypad(customer="C1001", card="debit")
    with pytest.raises(ValueError):
        cli.parse_verify("C1001")


def test_script_needs_a_candidate(tmp_path, capsys):
    from scripts import replay as cli
    f = tmp_path / "call.json"
    f.write_text(json.dumps(recorded(("caller", "hi"))))
    assert cli.main(["--call", str(f)]) == 2
    assert "candidate" in capsys.readouterr().err


def test_a_candidate_prompt_that_does_not_compose_is_refused_before_any_run(tmp_path, monkeypatch):
    def bad(agent, raw):
        raise ValueError("frozen section changed")
    monkeypatch.setattr(replay.sim_runner, "compose_prompt", bad)
    active = Priced([])
    with pytest.raises(ValueError, match="frozen"):
        run_replay(tmp_path, active, Priced([]))
    assert active.requests == [] and not (tmp_path / "r-test").exists()


def test_script_refuses_an_unknown_entry_before_any_run(tmp_path, monkeypatch, capsys):
    from scripts import replay as cli
    cfg = ProvidersConfig.model_validate({"default": "a", "providers": {"a": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}}})
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    monkeypatch.setattr(cli, "replay", lambda *a, **k: pytest.fail("a run started"))
    f = tmp_path / "call.json"
    f.write_text(json.dumps(recorded(("caller", "hi"))))
    assert cli.main(["--call", str(f), "--candidate-entry", "nope"]) == 2
    assert "unknown entry" in capsys.readouterr().err


def test_the_replay_and_the_sim_rows_name_the_entry_that_answered(monkeypatch):
    import synapse.usage as u
    from livekit.agents.metrics import LLMMetrics
    got = []
    monkeypatch.setattr(u, "_SINKS", [got.append])
    m = LLMMetrics(label="lk:cand", request_id="r", timestamp=0, duration=1, ttft=.1, cancelled=False, completion_tokens=5,
                   prompt_tokens=10, prompt_cached_tokens=0, cache_creation_tokens=0, total_tokens=15, tokens_per_second=1)
    a, b = Priced([]), Priced([])
    a.synapse_entries = b.synapse_entries = {"lk:cand": "cand"}
    replay._metered(lambda: a, u.UsageLedger(), [])().emit("metrics_collected", m)
    monkeypatch.setattr("synapse.sim.llm.make_livekit_llm", lambda role, **kw: b)
    budgeted_llm(ClaudeClient(1000, sdk=FakeSDK([])), "c", entry="cand").emit("metrics_collected", m)
    assert [e.entry for e in got] == ["cand", "cand"]

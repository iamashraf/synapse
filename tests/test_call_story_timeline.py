"""One call's story: agent and version per turn, grants, parallel tools, the stronger-model fallback and the gaps."""
import asyncio
from types import SimpleNamespace

from synapse.callstate.transcript import actor_of, actors, grants_of
from synapse.console.explain_api import assemble
from synapse.control.engine import status_of
from synapse.control.observers import ObserverModel, SentimentOut
from synapse.providers.config import load_config
from synapse.providers.registry import Providers
from synapse.workers.common import TurnEvidence, turn_timings

CALL = "a" * 32
PIN = {"version": "v002", "sha256": "d" * 64, "tools": {"freeze": {"impl": "request_freeze"}},
       "action_tiers": {"request_freeze": "strong_verified"}}


def call_with(active):
    return {"record": SimpleNamespace(active=active), "flow": {"studio": {"agents": {"lost_card": PIN}}}}


def test_actor_and_grants_come_from_the_calls_pin():
    assert actor_of(call_with("lost_card")) == {"agent": "lost_card", "version": "v002", "sha256": "d" * 64}
    assert actor_of(call_with("other")) == {"agent": "other"}  # not pinned: no version, shown as a gap
    assert actors([{"seq": 1, "by": {"agent": "x"}}, {"seq": 2}]) == [{"seq": 1, "agent": "x"}]
    assert grants_of(call_with("lost_card"))["lost_card"]["request_freeze"] == {"grant": "freeze", "tier": "strong_verified"}


def src(transcript, **kw):
    call = {"transcript": transcript, "state": "ended", **kw.pop("call", {})}
    return {"call": call, "decisions": kw.pop("decisions", {"items": []}), "worker": {"state": "off", "items": [], "engine": None},
            "cost": None, **kw}


def line(seq, who, **kw):
    return {"seq": seq, "at": f"2026-12-01T10:00:{seq:02d}Z", "who": who, "text": "x", "final": True, **kw}


def test_turns_name_actor_heard_lines_and_grant():
    decisions = {"items": [{"at": "2026-12-01T10:00:02Z", "action": "request_freeze", "outcome": "allowed", "rule": "P12",
                            "acting_agent": "lost_card", "prompt_version": "v002", "prompt_sha256": "d" * 64}],
                 "grants": {"lost_card": {"request_freeze": {"grant": "freeze", "tier": "strong_verified"}}}}
    out = assemble(CALL, src([line(0, "caller"), line(1, "caller"), line(3, "agent", truncated=True)], decisions=decisions,
                             call={"actors": [{"seq": 3, "agent": "lost_card", "version": "v002", "sha256": "d" * 64}]}))
    turn = out["turns"][0]
    assert turn["heard"] == [0, 1] and turn["cut"] is True
    assert (turn["prompt"]["agent"], turn["prompt"]["version"]) == ("lost_card", "v002")
    d = turn["decisions"][0]
    assert (d["agent"], d["version"], d["grant"], d["tier"], d["rule"]) == ("lost_card", "v002", "freeze", "strong_verified", "P12")


def test_open_pair_missing_component_and_unversioned_event_are_gaps():
    decisions = {"items": [{"at": "2026-12-01T10:00:02Z", "action": "escalation.raise", "outcome": "allowed"},
                           {"at": "2026-12-01T10:00:02Z", "action": "get_balance", "outcome": "allowed", "acting_agent": "x"}],
                 "observers": {"coverage": [], "review": None}}
    out = assemble(CALL, src([line(0, "caller"), line(3, "agent")], decisions=decisions,
                             call={"actors": [{"seq": 3, "agent": "x"}]}))
    got = {(g["code"], g["what"]) for g in out["gaps"]}
    assert ("open_pair", "escalation") in got
    assert ("missing", "reviewer") in got and ("missing", "guard") in got
    assert ("unversioned", "x") in got


def test_a_live_call_has_no_open_pair_yet():
    decisions = {"items": [{"at": "2026-12-01T10:00:02Z", "action": "escalation.raise", "outcome": "allowed"}]}
    assert assemble(CALL, src([line(3, "agent")], decisions=decisions, call={"state": "active"}))["gaps"] == []


def test_tool_starts_are_offsets_so_overlap_shows():
    ev = TurnEvidence.__new__(TurnEvidence)
    ev.tools, ev.tool_runs, ev.more = {}, [], 0
    ev.tool("a", 2.0, started=10.0)
    ev.tool("b", 1.0, started=10.5)
    runs = turn_timings({"tool_runs": ev._offsets()})["tools"]
    assert [r["from_s"] for r in runs] == [0.0, 0.5]


class Sdk:
    def __init__(self, name, model, reply):
        self.resolved = SimpleNamespace(entry_name=name, model=model, escalate=None)
        self.messages = SimpleNamespace(create=self.create)
        self.reply = reply

    async def create(self, **kw):
        use = SimpleNamespace(type="tool_use", name=kw["tools"][0]["name"], input=self.reply)
        return SimpleNamespace(content=[use], usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def test_a_failed_validation_is_answered_by_the_stronger_model_and_says_so():
    model = ObserverModel(sdk=Sdk("claude", "small", {"nope": 1}), prompts={},
                          escalate_sdk=Sdk("claude-judge", "big", {"label": "calm", "reason": ""}))
    obs = asyncio.run(model.ask("sentiment", "s", "u", SentimentOut, 1.0))
    assert status_of(obs) == "ok_stronger" and obs.model == "big"


def test_the_shipped_observer_role_escalates_to_an_entry_that_accepts_the_forced_tool():
    reg = Providers(load_config())
    for role in ("observer", "observer.sentiment"):
        esc = reg.resolve(role).escalate
        to = reg.resolve(role, entry=esc)
        assert to.forced_tool_via == "auto" and to.thinking == "default"  # Sonnet refuses "disabled" with a 400
        assert reg.resolve(role).thinking == "disabled"


def test_a_turn_records_the_model_the_agents_own_llm_ran_on():
    ev = TurnEvidence()
    ev._metric(SimpleNamespace(type="llm_metrics", cancelled=False, ttft=0.1, metadata=SimpleNamespace(model_name="claude-sonnet-5-5")))
    assert ev.take(None)["model"] == "claude-sonnet-5-5"


def test_a_stamp_without_a_version_does_not_hide_the_rows_version():
    rows = {"items": [{"at": "2026-12-01T10:00:02Z", "action": "joined", "outcome": "allowed", "acting_agent": "x", "prompt_version": "v006"}]}
    out = assemble(CALL, src([line(3, "agent")], decisions=rows, call={"actors": [{"seq": 3, "agent": "x"}]}))
    assert out["turns"][0]["prompt"]["version"] == "v006" and out["gaps"] == []


def _gaps(*acts):
    d = {"items": [{"at": "2026-12-01T10:00:02Z", "action": a, "outcome": "allowed", **({"reason": r} if r else {})} for a, r in acts]}
    return {(g["code"], g["what"]) for g in assemble(CALL, src([line(0, "caller"), line(3, "agent")], decisions=d,
                                                                call={"actors": [{"seq": 3, "agent": "x", "version": "v1", "sha256": "a" * 64}]}))["gaps"]}


def test_runtime_tool_pairs_are_flagged_when_open():
    assert ("open_pair", "pay") in _gaps(("tool.write", "pay"))
    assert ("open_pair", "pay") not in _gaps(("tool.write", "pay"), ("tool.confirm", "pay"))
    assert ("open_pair", "card_freeze") in _gaps(("request_freeze", None))

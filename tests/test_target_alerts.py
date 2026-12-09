"""The missed-target service alert: raised once per (agent, version, measure), held while it holds, resolved after it clears."""
import asyncio
from types import SimpleNamespace

from console_fixtures import calls_env
from synapse.callstate.service_alerts import Tracker
from synapse.callstate.studiosnap import StudioSnapshot
from synapse.console.target_alerts import TTL, TargetAlerts
from synapse.studio.activeset import Locked
from synapse.studio.blocks.agent import Performance, Target

TARGETS = [{"id": "tool_failure", "target": 0.1, "blocks": True, "min_calls": 20}]


class Clock:
    t = 1_800_000_000.0

    def __call__(self):
        return self.t


class Client:
    def __init__(self, agents):
        self.agents = agents

    async def adopted(self):
        return {"agents": self.agents}


def measured(missed: dict):
    """A Reader stand-in: `missed` is {version: [measure ids that are missed]}."""
    async def read(agent, targets):
        return {"versions": [{"version": v, "measures": [{"id": m, "missed": True, "blocks": True} for m in ids]
                              + [{"id": "loop_rate", "missed": True, "blocks": False}]} for v, ids in missed.items()]}
    return read


def make(missed, agents=None, clock=None):
    clock = clock or Clock()
    agents = {"lost_card": {"version": "v002", "targets": TARGETS}} if agents is None else agents
    return TargetAlerts(Client(agents), measured(missed), clock), clock


def run(t):
    return asyncio.run(t.alerts())


def test_a_missed_blocking_target_of_the_live_version_is_one_alert_naming_agent_version_and_measure():
    t, _ = make({"v002": ["tool_failure"], "v001": ["tool_failure"]})  # v001 is not live; loop_rate does not block
    (a,) = run(t)
    assert (a["kind"], a["agent"], a["version"], a["measure"], a["call_id"]) == ("target_missed", "lost_card", "v002", "tool_failure", None)
    assert a["detail_code"] == "target_missed"


def test_the_same_miss_stays_one_alert_through_rereads():
    t, clock = make({"v002": ["tool_failure"]})
    first = run(t)
    clock.t += TTL + 1
    assert run(t) == first  # same id: the diff sees no new alert


def test_it_resolves_only_after_the_miss_has_stayed_away_and_comes_back_as_a_new_alert():
    missed = {"v002": ["tool_failure"]}
    t, clock = make(missed)
    (first,) = run(t)
    missed["v002"] = []
    clock.t += TTL + 1
    assert len(run(t)) == 1  # a quiet moment is held
    clock.t += t.tracker.clear_s + TTL
    assert run(t) == []
    missed["v002"] = ["tool_failure"]
    clock.t += TTL + 1
    (again,) = run(t)
    assert again["id"] != first["id"]


def test_a_version_that_is_no_longer_live_clears_its_alert():
    t, clock = make({"v002": ["tool_failure"]})
    run(t)
    t.client.agents = {"lost_card": {"version": "v003", "targets": TARGETS}}
    clock.t += TTL + 1
    run(t)
    clock.t += t.tracker.clear_s + TTL
    assert run(t) == []


def test_an_unreadable_source_keeps_the_open_alert():
    t, clock = make({"v002": ["tool_failure"]})
    first = run(t)
    t.client = SimpleNamespace()  # no adopted(): the read fails
    clock.t += TTL + 1
    clock.t += t.tracker.clear_s + TTL
    assert run(t) == first


def test_the_tracker_keeps_one_alert_per_key_of_a_kind():
    tr = Tracker(clear_s=0)
    out = tr.update({"target_missed:a:v001:x": "target_missed", "target_missed:b:v001:x": "target_missed"}, 10.0,
                    {"target_missed:a:v001:x": {"agent": "a"}, "target_missed:b:v001:x": {"agent": "b"}})
    assert sorted(o["agent"] for o in out) == ["a", "b"] and {o["kind"] for o in out} == {"target_missed"}


def test_call_state_names_each_live_agents_blocking_targets():
    perf = Performance(measures=[Target(id="tool_failure", target=0.1, blocks=True), Target(id="task_success", target=0.9)])
    quiet = Performance(measures=[Target(id="task_success", target=0.9)])
    agents = {"lost_card": (Locked("lost_card", "v002", "s"), SimpleNamespace(performance=perf)),
              "other": (Locked("other", "v001", "s"), SimpleNamespace(performance=quiet)),
              "bare": (Locked("bare", "v001", "s"), SimpleNamespace(performance=None))}
    adopted = StudioSnapshot.of(SimpleNamespace(agents=agents)).adopted()["agents"]
    assert list(adopted) == ["lost_card"] and adopted["lost_card"]["version"] == "v002"
    assert {t["id"]: t["blocks"] for t in adopted["lost_card"]["targets"]} == {"tool_failure": True, "task_success": False}


def test_api_alerts_lists_the_target_alert_beside_call_state_alerts(tmp_path, monkeypatch):
    async def misses(self):
        key = "target_missed:lost_card:v002:tool_failure"
        return {key: "target_missed"}, {key: {"agent": "lost_card", "version": "v002", "measure": "tool_failure"}}
    monkeypatch.setattr(TargetAlerts, "_misses", misses)
    env = calls_env(tmp_path)
    env.cs.monitor_data = {**env.cs.monitor_data, "alerts": [], "truncated": False}
    (a,) = env.sup.get("/api/alerts").json()["alerts"]
    assert (a["kind"], a["agent"], a["version"], a["measure"], a["call_id"]) == ("target_missed", "lost_card", "v002", "tool_failure", None)

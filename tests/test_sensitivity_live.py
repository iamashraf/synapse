"""A disable or tightening of the sensitivity policy reaches a call in progress. A loosening reaches new calls only."""
import copy
from dataclasses import replace

from sensitivity_fixtures import v2
from test_pinned_sensitivity import record

from synapse.callstate.studiosnap import StudioSnapshot
from synapse.studio.activeset import Locked, builtin_activeset
from synapse.studio.blocks import sensitivity as s
from synapse.studio.blocks.common import sha256_of
from synapse.workers import pinned


def live(policy, version="v003", **kw):
    d = s.SensitivityDef.model_validate(policy)
    return {"kill": False, "disabled": [], "active": {"version": version, "sha256": sha256_of(d), "policy": d.model_dump(mode="json")}, **kw}


def pin():
    return pinned.build("order_helper", record(v2()))


def test_nothing_known_about_a_pinned_policy_passes_nothing():
    assert pinned.live_view(pin(), {})[0] == ()


def test_an_unreadable_record_passes_nothing():
    assert pinned.live_view(pin(), None)[0] == ()


def test_the_same_policy_changes_nothing():
    p = pin()
    assert pinned.live_view(p, live(v2(), "v002"))[0] == p.slots


def test_the_kill_switch_and_a_disabled_version_pass_nothing():
    p = pin()
    assert pinned.live_view(p, live(v2(), kill=True))[0] == ()
    assert pinned.live_view(p, live(v2(), "v002", disabled=["v002"]))[0] == ()


def test_no_active_policy_passes_nothing():
    assert pinned.live_view(pin(), {"kill": False, "disabled": [], "active": None})[0] == ()


def test_a_tightened_policy_applies_to_the_call_in_progress():
    p = pin()
    tight = copy.deepcopy(v2())
    tight["classes"] = [c for c in tight["classes"] if c["id"] != "order_ref"]
    slots, _, version = pinned.live_view(p, live(tight))
    assert slots == () and version == "v003"
    tight = copy.deepcopy(v2())
    tight["cues"].append("order passcode")
    slots, vocab, version = pinned.live_view(p, live(tight))
    assert slots == p.slots and vocab != p.vocab and version == "v003"


def test_a_loosened_policy_waits_for_the_next_call():
    p = pin()
    loose = copy.deepcopy(v2())
    loose["cues"].remove("access code")
    assert pinned.live_view(p, live(loose)) == (p.slots, p.vocab, p.policy_version)


def test_an_invalid_live_policy_passes_nothing():
    p = pin()
    bad = live(v2())
    bad["active"]["sha256"] = "f" * 64  # the body is not the one that was gated
    assert pinned.live_view(p, bad)[0] == ()


def test_a_call_without_a_pinned_policy_is_unchanged():
    p = pinned.build("order_helper", record())
    assert pinned.live_view(p, live(v2())) == (p.slots, p.vocab, p.policy_version)


def test_the_snapshot_reports_the_live_policy_and_the_disabled_versions():
    aset = replace(builtin_activeset(), sensitivity=(Locked("sensitivity", "v003", "a" * 64), s.SensitivityDef.model_validate(v2())))
    snap = StudioSnapshot.of(aset)
    out = snap.sensitivity_live()
    assert out["kill"] is False and out["active"]["version"] == "v003" and out["active"]["policy"]["name"] == "sensitivity"
    snap.kill = True
    assert snap.sensitivity_live()["kill"] is True
    snap.kill = False
    snap.index.bundle.disabled = frozenset({"sensitivity/sensitivity/v002"})
    assert snap.sensitivity_live()["disabled"] == ["v002"]
    assert StudioSnapshot.of(builtin_activeset()).sensitivity_live()["active"] is None


def test_the_record_carries_the_live_policy_for_a_call_that_pinned_one(tmp_path):
    from synapse.studio.load_agent import seed_activeset
    from test_callstate_store import client, make_app
    aset = replace(seed_activeset(), sensitivity=(Locked("sensitivity", "v002", "b" * 64), s.SensitivityDef.model_validate(v2())))
    snap = StudioSnapshot.of(aset)
    app = make_app(tmp_path, studio_snapshot=snap)
    c = client(app)
    call = c.post("/calls", json={"channel": "chat"}).json()
    h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}
    assert c.get(f"/calls/{call['call_id']}/record", headers=h).json()["sensitivity_live"]["active"]["version"] == "v002"
    snap.kill = True  # the next read says so: no restart, no new call
    assert c.get(f"/calls/{call['call_id']}/record", headers=h).json()["sensitivity_live"]["kill"] is True


def test_a_call_that_pinned_no_policy_gets_no_live_view(tmp_path):
    from synapse.studio.load_agent import seed_snapshot
    from test_callstate_store import client, make_app
    app = make_app(tmp_path, studio_snapshot=seed_snapshot())
    c = client(app)
    call = c.post("/calls", json={"channel": "chat"}).json()
    h = {"Authorization": f"Bearer {app.state.calls[call['call_id']]['worker_token']}"}
    assert "sensitivity_live" not in c.get(f"/calls/{call['call_id']}/record", headers=h).json()


def test_the_worker_applies_the_live_view_before_it_guards_a_turn():
    import asyncio
    from types import SimpleNamespace
    from synapse.workers.base import SynapseAgent
    p = pin()
    reads = []

    async def get_record():
        reads.append(1)
        if isinstance(rec[0], Exception):
            raise rec[0]
        return rec[0]
    agent = SimpleNamespace(pinned=p, slots=p.slots, vocab=p.vocab, policy_version=p.policy_version,
                            session=SimpleNamespace(userdata=SimpleNamespace(client=SimpleNamespace(get_record=get_record))))
    rec = [{"sensitivity_live": live(v2(), kill=True)}]
    asyncio.run(SynapseAgent._sync_policy(agent))
    assert agent.slots == ()  # killed
    rec[0] = {"sensitivity_live": live(v2(), "v002")}
    asyncio.run(SynapseAgent._sync_policy(agent))
    assert agent.slots == p.slots  # and back, since the pin is the source of truth every turn
    rec[0] = RuntimeError("down")
    asyncio.run(SynapseAgent._sync_policy(agent))
    assert agent.slots == ()  # unreadable: nothing passes
    rec[0] = {}  # a record from a call-state that knows nothing: fail closed
    asyncio.run(SynapseAgent._sync_policy(agent))
    assert agent.slots == ()
    agent.pinned = None
    n = len(reads)
    asyncio.run(SynapseAgent._sync_policy(agent))
    assert len(reads) == n  # an agent with no pinned policy asks nothing


def test_the_kill_switch_read_from_a_real_kill_record_reaches_a_live_call(tmp_path, monkeypatch):
    from test_studio_wiring import Wired
    from synapse.studio.api import staff
    monkeypatch.setattr(staff, "TEST_ENABLED", True)
    w = Wired(tmp_path)
    try:
        w.live_flow()
        w.live_binding()
        w.callstate()
        w.env.store.meta_set("kill_switch", "1")
        w.env.store.meta_incr("desired_seq")
        w.publisher.run()
        w.tick()
        w.snap.check_reload()
        assert w.snap.kill and w.snap.index is None  # _load dropped the index, as a real kill does
        out = w.snap.sensitivity_live()
        assert out["kill"] is True
        assert pinned.live_view(pin(), out)[0] == ()
    finally:
        w.env.store.close()


def test_a_checked_tightening_is_not_validated_again_next_turn(monkeypatch):
    p = pin()
    tight = copy.deepcopy(v2())
    tight["cues"].append("order passcode")
    view, calls = live(tight), []
    real = pinned.validate_sensitivity
    monkeypatch.setattr(pinned, "validate_sensitivity", lambda d, **kw: calls.append(1) or real(d, **kw))
    first = pinned.live_view(p, view)
    assert pinned.live_view(p, view) == first and len(calls) == 1


def test_a_record_that_is_not_a_dict_is_refused_and_its_title_dropped(monkeypatch):
    monkeypatch.setattr(pinned, "_built", {})
    monkeypatch.setattr(pinned, "_titles", {"a_b": "Old title"})
    pinned.register({"a_b": "garbage"})
    assert pinned.known("a_b") is False and pinned.team_titles() == {}
    try:
        pinned.lookup("a_b")
    except pinned.Refused as e:
        assert e.code == "body_invalid"
    else:
        raise AssertionError("a refused agent must raise")

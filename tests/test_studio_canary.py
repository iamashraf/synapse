"""Environments: a test call gets the test version, a canary share of real calls gets the canary version, and every
other call the live one. Through the real ops, the published bundle and call-state's reader."""
from datetime import UTC, datetime

import pytest

import seeded
from synapse.audit.keys import KeyRing, keygen
from synapse.callstate.studiosnap import StudioSnapshot
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.studio import bundle
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import Actor, Refused, Studio
from synapse.studio.service import make_validators
from synapse.studio.store import Store
from test_staff_escalation import World
from test_studio_api_foundation import Chain

ANN = Actor("ann", "admin", "browser", None)
CALLS = [f"call{i}" for i in range(200)]


@pytest.fixture
def env(tmp_path):
    keygen(tmp_path / "keys")
    store = Store(seeded.seeded_db(tmp_path / "studio.db"))
    studio = Studio(store, StudioAudit(Chain()), make_validators(store), lambda: frozenset(),
                    lambda: bundle.store_activeset(store), owner_os_user=None)

    def snap():
        bundle.reconcile(store, tmp_path / "published", KeyRing(tmp_path / "keys"), now=datetime.now(UTC))
        s = StudioSnapshot(tmp_path / "published", tmp_path / "keys", prompts_root=PROMPTS_ROOT, audit=lambda *r: None)
        assert not s.index.dropped
        return s

    yield studio, snap
    store.close()


def candidate(studio, *, test=True):
    """A second lost_card version: gated, impact seen and (with `test`) in test."""
    live = studio.store.active_version("agent", "lost_card")
    rev = studio.store.get_draft("agent", "lost_card").rev
    d = studio.store.put_draft("agent", "lost_card", {**live.body, "title": "Lost card two"}, expected_rev=rev, actor="ann")
    v = studio.submit("agent", "lost_card", expected_rev=d.rev, subject=ANN)
    studio.run_gate("agent", "lost_card", v.version, subject=ANN)
    studio.store.record_impact_seen("agent", "lost_card", v.version, "ann")
    if test:
        studio.promote_test("agent", "lost_card", v.version, sha=v.sha256, subject=ANN)
    return live, v


def canary(studio, v, share, **kw):
    studio.promote_canary("agent", "lost_card", v.version, sha=v.sha256, share=share, subject=ANN, **kw)


def got(s, call, test=False):
    return s.stage(s.pin_named(["lost_card"]), call, test)["lost_card"]["version"]


def test_a_test_call_gets_the_test_version_and_a_live_call_never_does(env):
    studio, snap = env
    live, v = candidate(studio)
    s = snap()
    assert got(s, "c1", test=True) == v.version
    assert {got(s, c) for c in CALLS} == {live.version}


@pytest.mark.parametrize("share, expect", [(0, {"live"}), (100, {"canary"}), (30, {"live", "canary"})])
def test_the_canary_share_splits_live_calls(env, share, expect):
    studio, snap = env
    live, v = candidate(studio)
    canary(studio, v, share)
    s = snap()
    seen = [{live.version: "live", v.version: "canary"}[got(s, c)] for c in CALLS]
    assert set(seen) == expect
    if share == 30:
        assert 35 < seen.count("canary") < 85 and seen == [  # about the share, and one call always gets the same answer
            {live.version: "live", v.version: "canary"}[got(s, c)] for c in CALLS]


def test_a_listed_call_gets_the_canary_and_share_zero_stops_the_split(env):
    studio, snap = env
    live, v = candidate(studio)
    canary(studio, v, 0, calls=["c7"])
    s = snap()
    assert got(s, "c7") == v.version and got(s, "c8") == live.version
    canary(studio, v, 100)
    canary(studio, v, 0)
    assert got(snap(), "c8") == live.version


def test_canary_needs_the_version_in_test(env):
    studio, _ = env
    _, v = candidate(studio, test=False)
    with pytest.raises(Refused) as e:
        canary(studio, v, 10)
    assert e.value.code == "not_in_test"


def test_live_rejected_or_disabled_candidates_stop_being_staged(env):
    studio, snap = env
    live, v = candidate(studio)
    canary(studio, v, 100)
    studio.reject("agent", "lost_card", v.version, reason_code="manual", subject=ANN)
    s = snap()
    assert got(s, "c1") == got(s, "c1", test=True) == live.version


def test_call_state_pins_the_test_version_only_on_a_test_call(env, tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_ALLOW_TEST_LINES", "1")
    studio, snap = env
    live, v = candidate(studio)
    w = World(tmp_path, monkeypatch, studio_snapshot=snap())
    pinned = {}
    for test in (False, True):
        r = w.c.post("/calls", json={"line": "main", "test": test})
        assert r.status_code == 200, r.text
        pinned[test] = w.app.state.calls[r.json()["call_id"]]["flow"]["studio"]["agents"]["lost_card"]["version"]
    assert pinned == {False: live.version, True: v.version}

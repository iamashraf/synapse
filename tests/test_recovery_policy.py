import fcntl
import json
import os

import pytest

from synapse.recovery.policy import ALLOWED, OWNER, Allow, Deny, PolicyState, Snapshot, decide, is_broken

T0 = 1_000_000.0
MIN = 60.0


def snap(now=T0, state="exited", health="none", broken_for_s=60.0, swap_gb=1.0):
    return Snapshot(state=state, health=health, broken_for_s=broken_for_s, swap_gb=swap_gb, now=now)


@pytest.fixture
def st(tmp_path):
    return PolicyState.load(tmp_path / "policy.json")


def test_allow_list_is_only_knowledge():
    assert ALLOWED == ("knowledge",)


@pytest.mark.parametrize("name", ["demo-x", "redis", "", "knowledge-1"])
def test_service_not_on_allow_list_is_403(st, name):
    assert decide(name, snap(), st, False) == Deny(403, "service_not_allowed", None)


def test_broken_service_after_60s_is_allowed(st):
    assert decide("knowledge", snap(broken_for_s=60.0), st, False) == Allow()


def test_broken_for_59s_is_not_unhealthy(st):
    assert decide("knowledge", snap(broken_for_s=59.0), st, False) == Deny(409, "not_unhealthy", None)


def test_healthy_running_service_is_not_unhealthy(st):
    assert decide("knowledge", snap(state="running", health="healthy", broken_for_s=0), st, False).status == 409


def test_running_but_unhealthy_is_allowed(st):
    assert decide("knowledge", snap(state="running", health="unhealthy"), st, False) == Allow()


def test_starting_is_not_broken(st):
    assert decide("knowledge", snap(state="running", health="starting"), st, False).error == "not_unhealthy"


def test_stop_file(st):
    assert decide("knowledge", snap(), st, True) == Deny(429, "escalate", "stop_file")


def test_swap_above_6gb(st):
    assert decide("knowledge", snap(swap_gb=6.1), st, False) == Deny(429, "escalate", "swap_high")
    assert decide("knowledge", snap(swap_gb=6.0), st, False) == Allow()


def test_swap_limit_is_a_parameter(st):
    assert decide("knowledge", snap(swap_gb=7.5), st, False, max_swap_gb=8.0) == Allow()
    assert decide("knowledge", snap(swap_gb=8.1), st, False, max_swap_gb=8.0) == Deny(429, "escalate", "swap_high")


def test_held_service_and_clear(st):
    st.hold("knowledge")
    assert decide("knowledge", snap(), st, False) == Deny(429, "escalate", "held")
    st.clear("knowledge")
    assert decide("knowledge", snap(), st, False) == Allow()


def test_cooldown_10_minutes(st):
    st.record_attempt("knowledge", T0)
    assert decide("knowledge", snap(now=T0 + 9 * MIN), st, False) == Deny(429, "escalate", "cooldown")
    assert decide("knowledge", snap(now=T0 + 10 * MIN), st, False) == Allow()


def test_third_attempt_in_an_hour_is_hourly_cap(st):
    st.record_attempt("knowledge", T0)
    st.record_attempt("knowledge", T0 + 11 * MIN)
    assert decide("knowledge", snap(now=T0 + 22 * MIN), st, False) == Deny(429, "escalate", "hourly_cap")
    assert decide("knowledge", snap(now=T0 + 61 * MIN), st, False) == Allow()


def test_fourth_attempt_overall_is_global_cap(st):
    for i, name in enumerate(["a", "b", "c"]):
        st.record_attempt(name, T0 + i * MIN)
    assert decide("knowledge", snap(now=T0 + 20 * MIN), st, False) == Deny(429, "escalate", "global_cap")


def test_clock_jump_back_keeps_old_attempts_in_the_window(st):
    st.record_attempt("knowledge", T0)
    assert decide("knowledge", snap(now=T0 - 5 * MIN), st, False).reason == "cooldown"


def test_state_survives_reload_and_is_written_by_rename(tmp_path):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    s.record_attempt("knowledge", T0)
    s.hold("knowledge")
    assert [p.name for p in tmp_path.iterdir()] == ["policy.json"]
    again = PolicyState.load(path)
    assert again.is_held("knowledge") and not again.is_held("other")
    assert json.loads(path.read_text())["attempts"]["knowledge"] == [T0]


@pytest.mark.parametrize("raw", ["{not json", "[]", '{"attempts": 3}', '{"attempts": {"k": ["x"]}}'])
def test_corrupt_state_file_holds_everything(tmp_path, raw):
    path = tmp_path / "policy.json"
    path.write_text(raw)
    s = PolicyState.load(path)
    assert s.is_held("knowledge") and s.is_held("anything")
    assert decide("knowledge", snap(), s, False) == Deny(429, "escalate", "held")


def test_unreadable_state_file_holds_everything(tmp_path):
    path = tmp_path / "policy.json"
    path.mkdir()
    assert PolicyState.load(path).is_held("knowledge")


def test_clear_repairs_a_corrupt_file(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("{oops")
    s = PolicyState.load(path)
    s.clear("knowledge")
    assert not PolicyState.load(path).is_held("knowledge")


def test_first_broken_is_kept_until_healthy(tmp_path):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    assert s.first_broken("knowledge", T0) == T0
    assert PolicyState.load(path).first_broken("knowledge", T0 + 30) == T0
    s.mark_healthy("knowledge")
    assert PolicyState.load(path).first_broken("knowledge", T0 + 90) == T0 + 90


def test_held_reason_survives_reload_and_clear_drops_it(tmp_path):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    assert s.held_reason("knowledge") is None
    s.hold("knowledge", "posture_mismatch")
    assert PolicyState.load(path).held_reason("knowledge") == "posture_mismatch"
    s.clear("knowledge")
    assert PolicyState.load(path).held_reason("knowledge") is None


def test_hold_without_reason_and_corrupt_file_have_a_reason(tmp_path):
    s = PolicyState.load(tmp_path / "policy.json")
    s.hold("knowledge")
    assert s.held_reason("knowledge") == "held"
    bad = tmp_path / "bad.json"
    bad.write_text("{oops")
    assert PolicyState.load(bad).held_reason("knowledge") == "state_corrupt"


def test_old_state_file_without_reasons_still_loads(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text('{"attempts": {}, "held": ["knowledge"], "first_broken": {}}')
    s = PolicyState.load(path)
    assert s.is_held("knowledge") and s.held_reason("knowledge") == "held"


@pytest.mark.parametrize("state,health,want", [
    ("exited", "none", True), ("absent", "none", True), ("paused", "none", True), ("running", "unhealthy", True),
    ("running", "healthy", False), ("starting", "starting", False), ("running", "none", False)])
def test_is_broken(state, health, want):
    assert is_broken(state, health) is want


def test_corrupt_file_is_left_alone_by_every_write_until_clear(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text("{oops")
    s = PolicyState.load(path)
    s.first_broken("knowledge", T0)
    s.record_attempt("knowledge", T0)
    s.hold("knowledge", "x")
    s.mark_healthy("knowledge")
    assert path.read_text() == "{oops" and [p.name for p in tmp_path.iterdir()] == ["policy.json"]
    assert PolicyState.load(path).is_held("knowledge")
    s.clear("knowledge")
    assert not PolicyState.load(path).is_held("knowledge")


def test_save_fsyncs_the_file_and_the_directory(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: synced.append(fd) or real(fd))
    PolicyState.load(tmp_path / "policy.json").hold("knowledge")
    assert len(synced) == 2


def test_each_save_uses_its_own_temp_name(tmp_path, monkeypatch):
    names = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: names.append(a) or real(a, b))
    s = PolicyState.load(tmp_path / "policy.json")
    s.hold("knowledge")
    s.clear("knowledge")
    assert len(set(names)) == 2 and all(str(n) != str(tmp_path / "policy.json.tmp") for n in names)


def test_locked_blocks_a_second_holder_until_it_exits(tmp_path):
    path = tmp_path / "policy.json"
    with PolicyState.locked(path):
        with open(path.with_name("policy.json.lock"), "a") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    with PolicyState.locked(path):
        pass


def test_pending_marker_loads_as_held_interrupted_until_cleared(tmp_path):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    s.begin("knowledge", T0)
    again = PolicyState.load(path)
    assert again.is_held("knowledge") and again.held_reason("knowledge") == "interrupted"
    assert json.loads(path.read_text())["pending"] == {"knowledge": {"t": T0, "owner": OWNER}}
    again.clear("knowledge")
    assert not PolicyState.load(path).is_held("knowledge")


def test_begin_counts_the_attempt_and_finish_drops_the_marker(tmp_path):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    s.begin("knowledge", T0)
    s.finish("knowledge")
    again = PolicyState.load(path)
    assert not again.is_held("knowledge") and again.in_window("knowledge", T0 + 1, 600) == 1


def test_posture_is_stored_only_when_it_changes(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    s = PolicyState.load(path)
    p = {"env": ["A"], "mounts": [], "network": "n", "image": "i"}
    s.set_posture("knowledge", p)
    assert PolicyState.load(path).postures == {"knowledge": p}
    monkeypatch.setattr(PolicyState, "_save", lambda self: pytest.fail("saved an unchanged posture"))
    s.set_posture("knowledge", dict(p))


def test_broken_for_ignores_a_forward_wall_clock_jump(tmp_path):
    mono = [100.0]
    seen = {}
    s = PolicyState.load(tmp_path / "policy.json")
    s.mono, s.mono_seen = (lambda: mono[0]), seen
    assert s.broken_for("knowledge", T0) == 0.0
    mono[0] += 5
    assert s.broken_for("knowledge", T0 + 3600) == 5.0
    s.mark_healthy("knowledge")
    assert "knowledge" not in seen


def test_a_marker_of_this_live_process_is_not_a_hold(tmp_path):
    s = PolicyState.load(tmp_path / "policy.json")
    s.begin("knowledge", T0)
    live = PolicyState.load(tmp_path / "policy.json")
    live.running = True
    assert not live.is_held("knowledge") and live.held_reason("knowledge") is None


def test_a_marker_of_another_owner_is_interrupted_even_while_running(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"attempts": {}, "held": [], "first_broken": {}, "pending": {"knowledge": {"t": T0, "owner": "dead-1"}}}))
    live = PolicyState.load(path)
    live.running = True
    assert live.held_reason("knowledge") == "interrupted"


def test_a_legacy_float_marker_is_interrupted(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(json.dumps({"attempts": {}, "held": [], "first_broken": {}, "pending": {"knowledge": T0}}))
    assert PolicyState.load(path).held_reason("knowledge") == "interrupted"


def test_a_first_broken_time_in_the_future_restarts_at_now(tmp_path):
    s = PolicyState.load(tmp_path / "policy.json")
    s.broken["knowledge"] = T0 + 86400
    assert s.first_broken("knowledge", T0) == T0 and s.broken_for("knowledge", T0 + 61) == 61.0


def test_clear_drops_the_first_broken_time(tmp_path):
    s = PolicyState.load(tmp_path / "policy.json")
    s.first_broken("knowledge", T0)
    s.clear("knowledge")
    assert "knowledge" not in PolicyState.load(tmp_path / "policy.json").broken


def test_locked_gives_up_on_a_stuck_holder(tmp_path, monkeypatch):
    path = tmp_path / "policy.json"
    monkeypatch.setattr("synapse.recovery.policy.LOCK_WAIT_S", 0.2)
    with PolicyState.locked(path):
        with pytest.raises(TimeoutError):  # a second open file description conflicts, even in one process
            with PolicyState.locked(path):
                pass

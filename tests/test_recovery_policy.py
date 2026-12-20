import json

import pytest

from synapse.recovery.policy import ALLOWED, Allow, Deny, PolicyState, Snapshot, decide, is_broken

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

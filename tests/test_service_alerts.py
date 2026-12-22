"""Service alerts: the check registry, the call-start streak and the one-alert-per-problem tracker."""
from synapse.callstate.service_alerts import CHECKS, AgentStarts, Facts, ServiceAlerts, Settings, Tracker, facts

S = Settings()
T0 = 2_000_000_000.0


def at(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


def test_every_check_is_quiet_on_a_healthy_service():
    assert {k: c(Facts(), S) for k, c in CHECKS.items()} == dict.fromkeys(CHECKS)


def test_agent_unavailable_needs_the_streak_and_names_the_last_cause():
    check = CHECKS["agent_unavailable"]
    assert check(Facts(agent_misses=S.agent_misses - 1, agent_reason="dispatch_failing"), S) is None
    assert check(Facts(agent_misses=S.agent_misses, agent_reason="dispatch_failing"), S) == "dispatch_failing"
    assert check(Facts(agent_misses=S.agent_misses), S) == "agent_not_joining"  # live calls waiting, no ended miss yet


def test_slow_answers_judges_the_median_once_there_are_enough_turns():
    check, slow = CHECKS["slow_answers"], S.first_audio_s + 1
    assert check(Facts(first_audio=(slow,) * (S.latency_turns - 1)), S) is None
    assert check(Facts(first_audio=(slow,) * S.latency_turns), S) == "slow_first_audio"
    assert check(Facts(first_audio=(1.0,) * 3 + (60.0,) * 2), S) is None  # two stuck turns are not the service


def test_queue_backlog_is_per_queue():
    assert CHECKS["queue_backlog"](Facts(queued=(S.queue_waiting - 1, S.queue_waiting - 1)), S) is None
    assert CHECKS["queue_backlog"](Facts(queued=(0, S.queue_waiting)), S) == "queue_backed_up"


def test_starts_streak_resets_on_the_first_agent_of_a_call_only():
    s = AgentStarts(Clock())
    s.dispatch_failed(); s.no_agent("a")
    assert (s.misses, s.reason) == (2, "agent_not_joining")
    s.seen("b", agent=True)
    assert (s.misses, s.reason) == (0, None)
    s.dispatch_failed(); s.seen("b", agent=True)  # the same call's agent again is not a new start
    assert s.misses == 1


def test_a_room_without_an_agent_counts_once_it_has_waited_and_leaves_with_its_call():
    clock = Clock()
    s = AgentStarts(clock)
    s.seen("chat", agent=False)  # a chat: the watcher never ends it for want of an agent
    clock.t += S.agent_join_s - 1
    s.seen("chat", agent=False)  # the first look's time stands
    assert s.waiting(S.agent_join_s) == 0
    clock.t += 1
    assert s.waiting(S.agent_join_s) == 1
    s.no_agent("chat")  # ended for want of an agent: counted once, in the streak
    assert (s.misses, s.waiting(S.agent_join_s)) == (1, 0)
    s.seen("gone", agent=False); clock.t += S.agent_join_s
    s.keep([])
    assert s.waiting(0) == 0


def test_facts_reads_recent_timings_and_a_quiet_observer():
    calls = [{"state": "live", "transcript": [
        {"who": "caller", "at": at(T0 - 10), "text": "x"},
        {"who": "agent", "at": at(T0 - 5), "timings": {"first_audio_s": 2.5}},
        {"who": "agent", "at": at(T0 - S.latency_window_s - 1), "timings": {"first_audio_s": 9.0}},  # too old
        {"who": "agent", "at": "bad", "timings": {"first_audio_s": 9.0}}]}]
    old_signal = [("c", "sentiment", "calm", at(T0 - 10 - S.observer_quiet_s - 1))]
    f = facts(S, AgentStarts(Clock()), calls, [1, 2], old_signal, T0)
    assert (f.first_audio, f.queued, f.observer_behind) == ((2.5,), (1, 2), True)
    assert not facts(S, AgentStarts(Clock()), calls, [], [], T0).observer_behind  # no observer has ever written: none deployed
    ended = [{**calls[0], "state": "ended"}]
    assert not facts(S, AgentStarts(Clock()), ended, [], old_signal, T0).observer_behind


def test_tracker_raises_once_holds_through_a_blip_and_resolves_after_clear_s():
    tr = Tracker(clear_s=60)
    first = tr.update({"agent_unavailable": "dispatch_failing"}, T0)
    assert [(a["kind"], a["detail_code"], a["call_id"], a["raised_at"]) for a in first] == [("agent_unavailable", "dispatch_failing", None, at(T0))]
    assert tr.update({"agent_unavailable": None}, T0 + 10) == first  # a blip: the same alert
    again = tr.update({"agent_unavailable": "agent_not_joining"}, T0 + 20)
    assert [(a["id"], a["detail_code"], a["raised_at"]) for a in again] == [(first[0]["id"], "agent_not_joining", at(T0))]
    tr.update({"agent_unavailable": None}, T0 + 30)
    assert tr.update({"agent_unavailable": None}, T0 + 89) and tr.update({"agent_unavailable": None}, T0 + 90) == []
    back = tr.update({"agent_unavailable": "dispatch_failing"}, T0 + 100)
    assert back[0]["id"] != first[0]["id"]  # it came back: a new alert, and the old one shows as resolved


def test_service_alerts_runs_every_check():
    sa = ServiceAlerts.create(Settings(agent_misses=1, queue_waiting=1), Clock())
    sa.starts.dispatch_failed()
    assert {a["kind"]: a["detail_code"] for a in sa.alerts([], [1], [], T0)} == {
        "agent_unavailable": "dispatch_failing", "queue_backlog": "queue_backed_up"}


def test_studio_lines_that_do_not_serve_as_published_raise_a_service_alert():
    sa = ServiceAlerts.create(S, Clock())
    assert sa.alerts([], [], [], T0) == []
    sa.studio = lambda: {"refused": "stale_image", "dropped": {"flow/f/v001": "lock_unresolved"}, "shadowed": {"x": "line_id"}}
    assert {a["kind"]: a["detail_code"] for a in sa.alerts([], [], [], T0 + 1)} == {
        "studio_bundle": "studio_bundle_refused", "studio_dropped": "studio_items_dropped", "studio_shadowed": "studio_lines_shadowed"}
    sa.studio = lambda: {"refused": None, "dropped": {}, "shadowed": {}}  # fixed: each resolves after clear_s
    assert len(sa.alerts([], [], [], T0 + 2)) == 3 and sa.alerts([], [], [], T0 + 2 + S.clear_s) == []


def test_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("ALERT_AGENT_MISSES", "7")
    assert Settings.from_env().agent_misses == 7 and Settings.from_env().clear_s == S.clear_s


# --- connector, tools export and knowledge checks (resilience E)

def test_an_open_or_half_open_breaker_raises_an_alert():
    check = CHECKS["connector_breaker"]
    assert check(Facts(breakers_open=0), S) is None and check(Facts(breakers_open=1), S) == "connector_breaker_open"


def test_connector_failure_rate_needs_enough_reports_and_the_ratio():
    check = CHECKS["connector_failures"]
    assert check(Facts(connector_reports=S.connector_reports - 1, connector_failed=S.connector_reports - 1), S) is None
    assert check(Facts(connector_reports=10, connector_failed=4), Settings(connector_reports=10, connector_fail_ratio=0.5)) is None
    assert check(Facts(connector_reports=10, connector_failed=5), Settings(connector_reports=10, connector_fail_ratio=0.5)) == "connector_failing"


def test_a_stale_tools_export_raises_only_when_the_export_is_configured():
    check = CHECKS["tools_export"]
    assert check(Facts(export_age=None), S) is None  # TOOLS_EXPORT unset: the default stack has no connector tools
    assert check(Facts(export_age=S.export_age_s), S) is None
    assert check(Facts(export_age=float("inf")), S) == "tools_export_stale"  # unreadable


def test_knowledge_down_lines_in_the_window_raise_a_knowledge_alert():
    from synapse.workers.lines import CHAT, HUMAN_OFFER, KNOWLEDGE_DOWN
    line = lambda t, text: {"who": "agent", "at": at(t), "text": text}  # noqa: E731
    calls = [{"state": "live", "transcript": [line(T0 - 5, KNOWLEDGE_DOWN), line(T0 - 6, CHAT.KNOWLEDGE_DOWN), line(T0 - 7, "hello"),
                                              line(T0 - 8, KNOWLEDGE_DOWN + " " + HUMAN_OFFER),   # the down line with the person offer
                                              line(T0 - S.latency_window_s - 1, KNOWLEDGE_DOWN)]}]
    f = facts(S, AgentStarts(Clock()), calls, [], [], T0)
    assert f.knowledge_down == 3
    assert CHECKS["knowledge"](f, Settings(knowledge_down=3)) == "knowledge_unavailable" and CHECKS["knowledge"](f, Settings(knowledge_down=4)) is None


def test_service_alerts_reads_the_tools_sources():
    sa = ServiceAlerts.create(Settings(connector_reports=2), Clock())
    sa.breakers = lambda: {"connector:crm": "open", "connector:maps": "closed"}
    sa.connector_reports = lambda window: (2, 2)
    sa.export_age = lambda: 500.0
    assert {a["kind"]: a["detail_code"] for a in sa.alerts([], [], [], T0)} == {
        "connector_breaker": "connector_breaker_open", "connector_failures": "connector_failing", "tools_export": "tools_export_stale"}


def test_the_breaker_keeps_a_window_of_accepted_reports():
    from synapse.callstate.breaker import Breaker
    c = Clock()
    b = Breaker(c)
    for ok in (True, False, False):
        b.allow("connector:crm", "c1")
        b.record("connector:crm", "c1", ok)
    b.record("connector:crm", "rogue", False)  # no grant: not counted
    assert b.recent(60) == (3, 2)
    c.t += 61
    assert b.recent(60) == (0, 0)


def test_export_age_is_none_unset_inf_unreadable_and_the_age_when_fresh(tmp_path, monkeypatch):
    import json
    import time
    from synapse.callstate.service_alerts import tools_export_age
    monkeypatch.delenv("TOOLS_EXPORT", raising=False)
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "connectors.json"))
    assert tools_export_age() is None
    monkeypatch.setenv("TOOLS_EXPORT", str(tmp_path / "missing.json"))
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", "")  # the demo stack's empty value: no connector tool to lose
    assert tools_export_age() is None
    monkeypatch.setenv("CONSOLE_CONNECTORS_FILE", str(tmp_path / "connectors.json"))
    assert tools_export_age() == float("inf")
    (tmp_path / "e.json").write_text(json.dumps({"exported_at": time.time() - 10, "tools": []}))
    monkeypatch.setenv("TOOLS_EXPORT", str(tmp_path / "e.json"))
    assert 9 <= tools_export_age() <= 12

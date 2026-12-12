"""The supervisor wall's reads (/api/team/presence, /api/queue/overview, /api/alerts) and the live events behind them."""
import asyncio

from console_fixtures import CALL, CARD, PW, calls_env
from synapse.console import events

H = "0123456789abcdef0123456789abcdef"
MEMBER = {"id": "agent-0001", "name": "Ann", "presence": "on_call", "since": "2026-11-14T09:25:48Z", "call_id": CALL}
WAIT = {"id": H, "call_id": CALL, "caller_label": "Call ref ABCD", "reason": "asked_for_person", "queue_name": "General",
        "offered_to": None, "since": "2026-11-14T09:12:04Z"}
ALERT = {"id": H, "kind": "long_wait", "call_id": CALL, "caller_label": "Call ref ABCD", "line": "Cards line",
         "detail_code": "waited_for_person", "raised_at": "2026-11-14T09:13:00Z", "waited_seconds": 48}
QUEUE = {"id": "general", "name": "General", "waiting": 1, "oldest_wait_seconds": 42, "target_seconds": 30}


def env_with(tmp_path, **data):
    tmp_path.mkdir(exist_ok=True)
    env = calls_env(tmp_path)
    u = env.app.state.ctx.users
    u.add_user("bob", PW, "agent")
    tid = u.create_team("Cards", None)
    for name in ("sam", "ann"):
        u.assign_team(next(x.id for x, _s, _a in u.all() if x.name == name), tid)
    env.cs.monitor_data = {**env.cs.monitor_data, **data}
    return env


def test_team_presence_lists_only_the_supervisors_team_and_both_metric_windows_are_null(tmp_path):
    other = {**MEMBER, "id": "bob", "name": "Bob"}
    ghost = {**MEMBER, "id": "ghost", "name": "Ghost"}
    env = env_with(tmp_path, members=[MEMBER, other, ghost], queues=[QUEUE])
    env.app.state.ctx.users.assign_team(next(x.id for x, _s, _a in env.app.state.ctx.users.all() if x.name == "sam"), None)
    assert env.sup.get("/api/team/presence").json()["members"] == []
    env.app.state.ctx.users.assign_team(next(x.id for x, _s, _a in env.app.state.ctx.users.all() if x.name == "sam"), 1)
    r = env.sup.get("/api/team/presence").json()
    assert [m["id"] for m in r["members"]] == ["agent-0001"] and r["queues"] == [QUEUE]
    assert r["metrics"] == {"hour": None, "today": None} and r["server_time"] == "2026-11-14T09:30:00Z"


def test_queue_overview_shape_and_masking(tmp_path):
    env = env_with(tmp_path, waiting=[{**WAIT, "caller_label": f"Call ref {CARD}"}], members=[MEMBER])
    r = env.sup.get("/api/queue/overview").json()
    assert r["agents"][0]["call_id"] == CALL and r["waiting"][0]["offered_to"] is None
    assert CARD not in str(r) and CARD.replace(" ", "") not in str(r)


def test_alerts_pass_through_with_truncated_and_server_time(tmp_path):
    env = env_with(tmp_path, alerts=[ALERT], truncated=True)
    assert env.sup.get("/api/alerts").json() == {"alerts": [ALERT], "truncated": True, "server_time": "2026-11-14T09:30:00Z"}


def test_a_service_alert_has_no_call_and_passes_beside_a_call_alert(tmp_path):
    service = {**ALERT, "id": "f" * 32, "kind": "agent_unavailable", "call_id": None, "caller_label": None, "line": None,
               "detail_code": "agent_not_joining", "waited_seconds": None}
    env = env_with(tmp_path, alerts=[service, ALERT], truncated=False)
    assert env.sup.get("/api/alerts").json()["alerts"] == [service, ALERT]


def test_only_supervisors_with_calls_watch_may_read(tmp_path):
    env = env_with(tmp_path)
    for path in ("/api/team/presence", "/api/queue/overview", "/api/alerts"):
        assert env.agent.get(path).status_code == 403 and env.admin.get(path).status_code == 403


def test_call_state_down_is_a_503_with_one_audit_row_and_a_bad_shape_is_too(tmp_path):
    env = env_with(tmp_path)
    env.cs.down = True
    r = env.sup.get("/api/alerts")
    assert r.status_code == 503 and r.json()["error"]["ref"]
    assert [x["action"] for x in env.audit.rows if x["outcome"] == "failure"] == ["calls.watch"]
    env.cs.down = False
    env.cs.monitor_data = {**env.cs.monitor_data, "alerts": [{**ALERT, "id": "not-hex"}]}
    assert env.sup.get("/api/alerts").status_code == 503



def hub_poll(env):
    asyncio.run(env.app.state.hub.poll_once())


def seed(env):
    env.cs.start()
    hub_poll(env)


def test_presence_and_queue_events_are_relayed_as_the_spa_names_them(tmp_path):
    env = env_with(tmp_path)
    seed(env)
    for kind, data in (("presence", {"user": "agent-0001", "state": "ready", "reason": None, "team": None}),
                       ("presence", {"user": "agent-0001", "state": "reserved", "reason": None, "team": None}),
                       ("presence", {"user": "agent-0001", "state": "wrap_up", "reason": None, "team": None}),
                       ("queue", {"qid": "general", "queued": 3, "oldest_wait_s": 12.0})):
        env.cs.seq += 1
        env.cs.events_log.append({"seq": env.cs.seq, "kind": kind, "id": "-", "trace_id": None, "at": "2026-11-14T09:30:00Z", "data": data})
    hub_poll(env)
    got = [(e.kind, e.data) for e in env.app.state.hub.ring if e.kind in ("presence", "queue.counts")]
    assert got == [("presence", {"userId": "agent-0001", "presence": "ready"}), ("presence", {"userId": "agent-0001", "presence": "on_call"}),
                   ("queue.counts", {"queue": "general", "waiting": 3})]


def test_only_calls_watch_holders_see_the_supervisor_kinds(tmp_path):
    env = env_with(tmp_path)
    sup, agent = env.app.state.ctx.users.get(env.sup.id), env.app.state.ctx.users.get(env.agent.id)
    for kind in ("presence", "queue.counts", "alert.raised", "alert.cleared"):
        assert events.visible(sup, kind, {}) and not events.visible(agent, kind, {})


def test_alert_ids_are_diffed_into_raised_and_cleared_and_the_first_look_is_silent(tmp_path):
    env = env_with(tmp_path)
    hub = env.app.state.hub

    async def look(alerts):
        env.cs.monitor_data = {**env.cs.monitor_data, "alerts": [{**ALERT, "id": a} for a in alerts]}
        hub.alert_at = float("-inf")
        await hub.check_alerts()

    async def run():
        hub.subs.add(events.Subscriber(10))
        await look(["a" * 32])
        assert not [e for e in hub.ring if e.kind.startswith("alert")]
        await look(["a" * 32, "b" * 32])
        await look(["b" * 32])
    asyncio.run(run())
    assert [(e.kind, e.data) for e in hub.ring if e.kind.startswith("alert")] == [
        ("alert.raised", {"id": "b" * 32}), ("alert.cleared", {"id": "a" * 32})]


def test_no_alert_reads_without_a_stream_and_not_more_often_than_the_interval(tmp_path):
    env = env_with(tmp_path)
    hub = env.app.state.hub
    asyncio.run(hub.check_alerts())
    assert ("monitor",) not in env.cs.requests
    hub.subs.add(events.Subscriber(10))
    asyncio.run(hub.check_alerts())
    asyncio.run(hub.check_alerts())
    assert env.cs.requests.count(("monitor",)) == 1


def test_team_presence_passes_the_metric_windows_through_and_keeps_nulls(tmp_path):
    hour = {"service_level": 0.3333, "asa_seconds": 20, "handle_seconds": None, "escalation_rate": None,
            "containment_rate": None, "returned_to_ai": None, "consults": None}
    env = env_with(tmp_path, metrics={"hour": hour, "today": None})
    assert env.sup.get("/api/team/presence").json()["metrics"] == {"hour": hour, "today": None}


def test_team_presence_refuses_a_metric_that_is_not_a_number(tmp_path):
    env = env_with(tmp_path, metrics={"hour": {"service_level": "lots"}, "today": None})
    assert env.sup.get("/api/team/presence").status_code == 503


def test_the_queue_page_carries_abandoned_calls_and_the_unstaffed_counts_and_defaults_to_none(tmp_path):
    gone = {"id": H, "call_id": CALL, "caller_label": "Call ref ABCD", "queue_name": "General", "waited_seconds": 12, "at": "2026-11-14T09:29:00Z"}
    env = env_with(tmp_path, abandoned=[gone], unstaffed={"nobody_signed_in": 1, "outside_hours": 2})
    r = env.sup.get("/api/queue/overview").json()
    assert r["abandoned"] == [gone] and r["unstaffed"] == {"nobody_signed_in": 1, "outside_hours": 2}
    r = env_with(tmp_path / "b").sup.get("/api/queue/overview").json()
    assert r["abandoned"] == [] and r["unstaffed"] == {"nobody_signed_in": 0, "outside_hours": 0}


def test_a_queue_alert_names_its_queue_and_a_limit_alert_its_count(tmp_path):
    out = {**ALERT, "id": "e" * 32, "kind": "call_abandoned", "detail_code": "left_in_queue", "queue": "General", "waited_seconds": 12}
    lim = {**ALERT, "id": "d" * 32, "kind": "tool_over_limit", "detail_code": "result_over_limit", "count": 3, "waited_seconds": None}
    env = env_with(tmp_path, alerts=[out, lim])
    got = env.sup.get("/api/alerts").json()["alerts"]
    assert got == [out, lim] and "queue" not in env_with(tmp_path / "b", alerts=[ALERT]).sup.get("/api/alerts").json()["alerts"][0]


def test_a_member_in_the_name_form_never_reaches_a_supervisor_it_fails_closed(tmp_path):
    env = env_with(tmp_path, members=[{**MEMBER, "id": "ann"}, {**MEMBER, "id": "AGENT-0001"}], queues=[QUEUE])
    assert env.sup.get("/api/team/presence").json()["members"] == []


def test_a_member_is_named_as_the_viewer_may_see_them(tmp_path):
    env = env_with(tmp_path, queues=[QUEUE])
    users = env.app.state.ctx.users
    ann = next(u for u, _s, _a in users.all() if u.name == "ann")
    env.cs.monitor_data = {**env.cs.monitor_data, "members": [{**MEMBER, "id": ann.staff_id, "name": ann.staff_id}]}  # call-state holds no name
    assert [m["name"] for m in env.sup.get("/api/team/presence").json()["members"]] == ["ann"]  # a supervisor sees their team's names
    env.cs.monitor_data = {**env.cs.monitor_data, "members": [{**MEMBER, "id": ann.staff_id, "name": "Forged"}]}
    assert [m["name"] for m in env.sup.get("/api/team/presence").json()["members"]] == ["ann"]  # call-state's own name is never shown

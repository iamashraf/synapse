"""The supervisor wall's reads (/api/team/presence, /api/queue/overview, /api/alerts) and the live events behind them."""
import asyncio

from console_fixtures import CALL, CARD, PW, calls_env
from synapse.console import events

H = "0123456789abcdef0123456789abcdef"
MEMBER = {"id": "ann", "name": "Ann", "presence": "on_call", "since": "2026-11-14T09:25:48Z", "call_id": CALL}
WAIT = {"id": H, "call_id": CALL, "caller_label": "Call ref ABCD", "reason": "asked_for_person", "queue_name": "General",
        "offered_to": None, "since": "2026-11-14T09:12:04Z"}
ALERT = {"id": H, "kind": "long_wait", "call_id": CALL, "caller_label": "Call ref ABCD", "line": "Cards line",
         "detail_code": "waited_for_person", "raised_at": "2026-11-14T09:13:00Z", "waited_seconds": 48}
QUEUE = {"id": "general", "name": "General", "waiting": 1, "oldest_wait_seconds": 42, "target_seconds": 30}


def env_with(tmp_path, **data):
    env = calls_env(tmp_path)
    u = env.app.state.ctx.users
    u.add_user("bob", PW, "agent")  # signed in to call-state but on no team
    tid = u.create_team("Cards", None)
    for name in ("sam", "ann"):
        u.assign_team(next(x.id for x, _s, _a in u.all() if x.name == name), tid)
    env.cs.monitor_data = {**env.cs.monitor_data, **data}
    return env


def test_team_presence_lists_only_the_supervisors_team_and_both_metric_windows_are_null(tmp_path):
    other = {**MEMBER, "id": "bob", "name": "Bob"}
    ghost = {**MEMBER, "id": "ghost", "name": "Ghost"}  # in call-state, not a console user
    env = env_with(tmp_path, members=[MEMBER, other, ghost], queues=[QUEUE])
    env.app.state.ctx.users.assign_team(next(x.id for x, _s, _a in env.app.state.ctx.users.all() if x.name == "sam"), None)
    assert env.sup.get("/api/team/presence").json()["members"] == []  # no team of their own: nobody, never everybody
    env.app.state.ctx.users.assign_team(next(x.id for x, _s, _a in env.app.state.ctx.users.all() if x.name == "sam"), 1)
    # sam is back on the team; only ann (also on it) shows
    r = env.sup.get("/api/team/presence").json()
    assert [m["id"] for m in r["members"]] == ["ann"] and r["queues"] == [QUEUE]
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


# ---- the live events ----------------------------------------------------------------------------------------------

def hub_poll(env):
    asyncio.run(env.app.state.hub.poll_once())


def seed(env):
    env.cs.start()  # one call so the event log has a cursor
    hub_poll(env)  # first poll only sets the cursor


def test_presence_and_queue_events_are_relayed_as_the_spa_names_them(tmp_path):
    env = env_with(tmp_path)
    seed(env)
    for kind, data in (("presence", {"user": "ann", "state": "ready", "reason": None, "team": None}),
                       ("presence", {"user": "ann", "state": "reserved", "reason": None, "team": None}),
                       ("presence", {"user": "ann", "state": "wrap_up", "reason": None, "team": None}),
                       ("queue", {"qid": "general", "queued": 3, "oldest_wait_s": 12.0})):
        env.cs.seq += 1
        env.cs.events_log.append({"seq": env.cs.seq, "kind": kind, "id": "-", "trace_id": None, "at": "2026-11-14T09:30:00Z", "data": data})
    hub_poll(env)
    got = [(e.kind, e.data) for e in env.app.state.hub.ring if e.kind in ("presence", "queue.counts")]
    assert got == [("presence", {"userId": "ann", "presence": "ready"}), ("presence", {"userId": "ann", "presence": "on_call"}),
                   ("queue.counts", {"queue": "general", "waiting": 3})]  # wrap_up has no live value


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
        hub.alert_at = float("-inf")  # the interval is its own test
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
    assert ("monitor",) not in env.cs.requests  # nobody streaming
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

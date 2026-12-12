"""Cost routes: per-call cost by role (calls.watch) and the admin overview. Real routes over a usage-summary file."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from console_fixtures import SAY, PLANTED, Env

CALL = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
OTHER = "b1b2c3d4e5f60718293a4b5c6d7e8f90"


def now(days=0):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(call=CALL, service="agent", at=None, text=None, **agents):
    a = {k: {"requests": 1, "input": 100, "cache_read": 0, "cache_creation": 0, "output": 10, "peak_input": 100,
             "cancelled": 0, "hit_rate": 0.0, "cost_usd": v} for k, v in agents.items()}
    if text:
        a["voice"]["text"] = text
    return json.dumps({"event": "usage_summary", "call_id": call, "service": service, "at": at or now(), "agents": a,
                       "total": {}, "framework": None, "cost_usd": None, "budget_usd": 0.05, "exceeded": False,
                       "counters": {}})


@pytest.fixture
def env(tmp_path, monkeypatch):
    f = tmp_path / "usage.jsonl"
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    e = Env(tmp_path)
    e.file = f
    return e


def put(env, *lines):
    env.file.write_text("\n".join(lines) + "\n")


def by_role(body):
    return {r["role"]: r for r in body["roles"]}


def test_call_cost_lists_each_role_with_tokens_and_usd(env):
    put(env, row(voice=0.01, summariser=0.002), row(service="control", observer=0.001, supervisor=0.003))
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert set(by_role(d)) == {"voice", "summariser", "observer", "supervisor"}
    assert by_role(d)["voice"]["input"] == 100 and by_role(d)["voice"]["cost_usd"] == 0.01
    assert d["total_usd"] == pytest.approx(0.016) and d["unpriced"] is False


def test_duplicate_summary_lines_are_not_double_counted(env):
    put(env, row(voice=0.01), row(voice=0.01), row(service="control", voice=0.5))
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert d["total_usd"] == pytest.approx(0.51)
    o = env.sup.get("/api/cost?days=7").json()
    assert by_role(o)["voice"]["cost_usd"] == pytest.approx(0.51) and by_role(o)["voice"]["calls"] == 1


def test_lines_written_by_log_usage_summary_dedupe_on_call_role_service(env):
    import logging
    from synapse.usage import UsageLedger, log_usage_summary
    log = logging.getLogger("t")
    agent = UsageLedger()
    agent.record("voice", input=100, output=10)
    control = UsageLedger()
    control.record("observer", input=50, output=5)
    control.record("voice", input=7, output=1)
    for _ in range(2):
        log_usage_summary(agent, CALL, None, log, service="agent")
    log_usage_summary(control, CALL, None, log, service="control")
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert by_role(d)["voice"]["requests"] == 2 and by_role(d)["voice"]["input"] == 107
    assert by_role(d)["observer"]["input"] == 50


def test_unpriced_model_says_unpriced_not_zero(env):
    put(env, row(voice=None, observer=0.001))
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert by_role(d)["voice"]["cost_usd"] is None and by_role(d)["voice"]["priced"] is False
    assert d["unpriced"] is True and d["total_usd"] is None
    o = env.sup.get("/api/cost").json()
    assert by_role(o)["voice"]["cost_usd"] is None and by_role(o)["observer"]["cost_usd"] == 0.001


def test_no_call_text_in_any_cost_payload(env):
    put(env, row(voice=0.01, text=SAY))
    bodies = [env.sup.get(f"/api/calls/{CALL}/cost").text, env.sup.get("/api/cost").text]
    assert all(p not in b for b in bodies for p in PLANTED) and all('"text"' not in b and "my pin" not in b for b in bodies)


def test_roles_are_gated(env):
    put(env, row(voice=0.01))
    assert env.agent.get(f"/api/calls/{CALL}/cost").status_code == 403
    assert env.admin.get(f"/api/calls/{CALL}/cost").status_code == 403
    assert env.admin.get("/api/cost").status_code == 403 and env.agent.get("/api/cost").status_code == 403
    assert env.sup.get("/api/cost").status_code == 200


def test_period_filters_the_overview(env):
    put(env, row(voice=0.01), row(call=OTHER, at=now(30), voice=0.5))
    assert by_role(env.sup.get("/api/cost?days=7").json())["voice"]["cost_usd"] == pytest.approx(0.01)
    assert env.sup.get("/api/cost?days=0").status_code == 422


def test_unconfigured_empty_and_bad_id(env, monkeypatch):
    assert env.sup.get(f"/api/calls/{CALL}/cost").json()["roles"] == []
    assert env.sup.get("/api/calls/not-an-id/cost").status_code == 404
    monkeypatch.delenv("USAGE_SUMMARY_FILE")
    assert env.sup.get(f"/api/calls/{CALL}/cost").status_code == 503
    assert env.sup.get("/api/cost").status_code == 503


def test_garbage_lines_are_skipped(env):
    put(env, "not json", '{"event":"other"}', row(voice=0.01))
    assert env.sup.get(f"/api/calls/{CALL}/cost").json()["total_usd"] == 0.01


def test_an_oversize_file_is_read_from_its_tail_only(env, monkeypatch):
    from synapse.console import cost_api
    old, new = row(call=OTHER, voice=0.5), row(voice=0.01)
    put(env, old, *(["x" * 500] * 20), new)
    monkeypatch.setattr(cost_api, "MAX_BYTES", len(new) + 600)
    assert env.sup.get(f"/api/calls/{CALL}/cost").json()["total_usd"] == pytest.approx(0.01)
    assert env.sup.get(f"/api/calls/{OTHER}/cost").json()["roles"] == []


def test_overview_splits_by_day_and_reports_cache_hit_rate(env):
    hit = json.loads(row(voice=0.01))
    hit["agents"]["voice"].update(input=20, cache_read=60, cache_creation=20)
    put(env, json.dumps(hit), row(call=OTHER, at=now(2), voice=0.5))
    d = env.sup.get("/api/cost?days=7").json()
    earlier, today = d["by_day"]
    assert earlier["day"] < today["day"]
    assert by_role(today)["voice"]["cost_usd"] == pytest.approx(0.01) and by_role(earlier)["voice"]["cost_usd"] == pytest.approx(0.5)
    assert d["total_usd"] == pytest.approx(0.51)
    assert by_role(today)["voice"]["hit_rate"] == 0.6 and by_role(earlier)["voice"]["hit_rate"] == 0.0
    assert by_role(d)["voice"]["hit_rate"] == 0.3
    assert "by_day" not in env.sup.get(f"/api/calls/{CALL}/cost").json()


def test_cost_reads_the_rotated_usage_file_too(env):
    env.file.with_name(env.file.name + ".1").write_text(row(voice=0.01) + "\n")
    put(env, row(call=OTHER, voice=0.02))
    assert env.sup.get(f"/api/calls/{CALL}/cost").json()["total_usd"] == pytest.approx(0.01)
    assert env.sup.get("/api/cost?days=7").json()["total_usd"] == pytest.approx(0.03)


def test_a_new_role_label_is_listed_after_the_known_roles(env):
    put(env, row(voice=0.01, **{"coach.new": 0.5}), row(call=OTHER, **{"Bad Role!": 1.0}))
    roles = [r["role"] for r in env.sup.get(f"/api/calls/{CALL}/cost").json()["roles"]]
    assert roles == ["voice", "coach.new"]
    assert env.sup.get(f"/api/calls/{OTHER}/cost").json()["roles"] == []

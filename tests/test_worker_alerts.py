"""Alerts from the worker's audit trail: a call at the repeat limit or its cost budget, one alert per call and kind, with the count."""
import json
import re
import time
from datetime import UTC, datetime

from console_fixtures import CALL
from synapse.console import worker_alerts
from synapse.console.tools_api import ToolsConfig

OTHER = "b" * 32


def row(action, reason, ago=60, call_id=CALL, resource="agent:front_door", actor="worker", now=None):
    ts = datetime.fromtimestamp((now or time.time()) - ago, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return {"ts": ts, "actor": actor, "action": action, "outcome": "error", "reason": reason, "call_id": call_id, "resource": resource}


def trail(tmp_path, rows):
    f = tmp_path / "tools-audit.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return ToolsConfig(audit_files=(f,))


def test_loops_and_cost_stops_are_one_alert_per_call_and_kind_with_their_count(tmp_path):
    cfg = trail(tmp_path, [row("turn.loop", "repeat_limit", 300), row("turn.loop", "loop", 100), row("turn.cost", "cost_limit"),
                           row("turn.loop", "repeat_limit", call_id=OTHER, resource="agent:front_door"),
                           row("tools.call", "tool_ok"), row("turn.loop", "repeat_limit", actor="7"),  # not a limit row; not a worker row
                           row("turn.loop", "repeat_limit", 7200)])  # past the hour
    got = {(a["call_id"], a["kind"]): a for a in worker_alerts.read(cfg, time.time())}
    assert set(got) == {(CALL, "loop_limit"), (CALL, "cost_limit"), (OTHER, "loop_limit")}
    loop = got[(CALL, "loop_limit")]
    assert (loop["count"], loop["detail_code"], loop["agent"], loop["line"]) == (2, "loop", "front_door", None)  # the newest row's reason
    assert re.fullmatch(r"Call ref [A-Z]{4}", loop["caller_label"]) and len(loop["id"]) == 32
    assert got[(CALL, "cost_limit")]["detail_code"] == "cost_limit"


def test_the_alerts_page_serves_them_beside_the_call_state_alerts(tmp_path):
    from console_fixtures import calls_env
    env = calls_env(tmp_path, tools=trail(tmp_path, [row("turn.loop", "repeat_limit"), row("turn.cost", "cost_limit", ago=30)]))
    got = env.sup.get("/api/alerts").json()["alerts"]
    assert sorted(a["kind"] for a in got) == ["cost_limit", "loop_limit"]
    assert all(a["call_id"] == CALL and a["count"] == 1 and a["line"] is None for a in got)
    assert not worker_alerts.read(ToolsConfig(), time.time())


def test_a_broken_chain_adds_no_alerts_and_the_file_rows_stay(tmp_path, monkeypatch):
    from synapse.console.errors import ApiError

    def broken(*_a):
        raise ApiError(503, "audit_chain_broken", "x")
        yield
    monkeypatch.setattr(worker_alerts, "_chain_iter", broken)
    cfg = trail(tmp_path, [row("turn.loop", "repeat_limit")])
    cfg = ToolsConfig(audit_files=cfg.audit_files, audit_chain=(tmp_path / "c", tmp_path / "k"))
    assert [a["kind"] for a in worker_alerts.read(cfg, time.time())] == ["loop_limit"]

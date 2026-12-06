"""GET /api/calls/{id}/explain: per agent turn, why the AI did what it did (calls.watch, audited once with the call's other reads).

One assembler joins what the console already reads: the call detail (transcript turns, path, timings, grounding, memory
counts), call-state's decision rows and the cost ledger. Every string is masked; a missing source degrades its section only."""
import json

from console_fixtures import CALL, CARD, PIN, PLANTED, PW, calls_env
from synapse.console.routes_table import ROUTES

PINNED = {"acting_agent": "front_door", "prompt_version": "v006", "prompt_sha256": "a" * 64, "flow_version": "lost_card_line@3"}
TRANSCRIPT = [{"seq": 0, "at": "2026-12-01T10:00:00Z", "who": "caller", "text": "hi", "final": True},
              {"seq": 1, "at": "2026-12-01T10:00:05Z", "who": "agent", "text": "hello", "final": True},
              {"seq": 2, "at": "2026-12-01T10:00:10Z", "who": "caller", "text": "lost card", "final": True},
              {"seq": 3, "at": "2026-12-01T10:00:20Z", "who": "agent", "text": "I can help", "final": True}]
DECISIONS = [
    {"at": "2026-12-01T10:00:05Z", "action": "otp_verify", "outcome": "refused", "reason": f"code wrong for card {CARD}", **PINNED},
    {"at": "2026-12-01T10:00:12Z", "action": "handoff", "outcome": "allowed", "step": "lost_card",
     **{**PINNED, "acting_agent": "lost_card", "prompt_version": "v007", "prompt_sha256": "b" * 64}},
    {"at": "2026-12-01T10:00:15Z", "action": "guard_flag", "outcome": "allowed", "reason": "guard lock engaged",
     "rules": ["prompt_injection"], "policy_sha256": "c" * 64},
    {"at": "2026-12-01T10:00:30Z", "action": "freeze_card", "outcome": "allowed"},
    {"at": "2026-12-01T10:00:31Z", "action": "not_a_decision", "outcome": "allowed"},
]
TIMING = {"seq": 3, "at": "2026-12-01T10:00:20Z", "end_of_turn_s": 0.6, "first_audio_s": 1.2, "stt_s": [0.3], "llm_ttft_s": [0.8],
          "tts_ttfb_s": [0.1], "input_tokens": 40, "cache_read_tokens": 1900, "cache_creation_tokens": None}
GROUNDING = {"seq": 3, "status": "answered", "gate_score": 0.82,
             "sources": [{"passage_id": "p-1", "document": "Card fees", "heading_path": "Cards > Lost", "effective_date": "2026-01-01"}]}


def env_with(tmp_path, decisions=DECISIONS, truncated=False):
    env = calls_env(tmp_path)
    env.cs.start()
    env.cs.calls[CALL].update(transcript=TRANSCRIPT, turns=[TIMING], grounding=[GROUNDING],
                              path=[{"step": "lost_card", "event": "handoff", "at": "2026-12-01T10:00:12Z"}])
    if decisions is not None:
        env.cs.explain_map[CALL] = {"items": decisions, "truncated": truncated}
    return env


def get(env):
    r = env.sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 200, r.text
    return r.json()


def test_gating(tmp_path):
    env = env_with(tmp_path)
    env.app.state.ctx.users.add_user("x-su", PW, "superuser")
    su = env.session("x-su")
    assert env.sup.get(f"/api/calls/{CALL}/explain").status_code == 200
    env.cs.requests.clear()
    for c in (env.agent, env.admin, su):
        assert c.get(f"/api/calls/{CALL}/explain").status_code == 403
    assert env.cs.requests == []


def test_each_agent_turn_gets_what_led_up_to_it(tmp_path):
    body = get(env_with(tmp_path))
    assert body["call_id"] == CALL and body["decisions"] == "ok"
    assert [t["seq"] for t in body["turns"]] == [1, 3, None]  # None: after the last answer
    first, second, after = body["turns"]
    assert [d["action"] for d in first["decisions"]] == ["otp_verify"]  # at the answer's own second: it led to that answer
    assert [d["action"] for d in second["decisions"]] == ["handoff", "guard_flag"]
    assert [d["action"] for d in after["decisions"]] == ["freeze_card"]  # an unknown action is dropped, never a 503
    assert first["prompt"] == {"agent": "front_door", "version": "v006", "sha256": "a" * 64, "flow": "lost_card_line@3"}
    assert second["prompt"]["version"] == "v007" and after["prompt"]["version"] == "v007"  # the newest pin carries forward
    assert second["decisions"][1]["rules"] == ["prompt_injection"] and second["decisions"][1]["policy_sha256"] == "c" * 64
    assert second["steps"] == [{"step": "lost_card", "event": "handoff", "at": "2026-12-01T10:00:12Z"}]
    assert first["timing"] is None and second["timing"] == TIMING
    assert first["grounding"] is None
    assert second["grounding"] == {"status": "answered", "gate_score": 0.82, "checks": None,
                                   "sources": [{"document": "Card fees", "heading_path": "Cards > Lost", "effective_date": "2026-01-01"}]}


def test_a_turn_before_any_pin_has_no_prompt_and_no_trailing_turn_when_nothing_follows(tmp_path):
    body = get(env_with(tmp_path, decisions=[DECISIONS[2]]))
    assert [t["seq"] for t in body["turns"]] == [1, 3]
    assert [t["prompt"] for t in body["turns"]] == [None, None]


def test_reasons_are_masked_and_extra_fields_never_leave(tmp_path):
    env = env_with(tmp_path, decisions=[{**DECISIONS[0], "customer_id": "cust_48213", "card_id": "CARD-1", "trace_id": "f" * 32}])
    r = env.sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 200
    decision = r.json()["turns"][0]["decisions"][0]
    assert set(decision) == {"at", "action", "outcome", "reason", "rules", "step", "policy_sha256"}
    assert "code wrong" in decision["reason"]
    for planted in (*PLANTED, "CARD-1", "f" * 32, "p-1", "hello", "lost card"):
        assert planted not in r.text, planted  # nor the caller's or agent's words: the transcript panel shows those


def test_cost_is_the_whole_call_by_role(tmp_path, monkeypatch):
    f = tmp_path / "usage.jsonl"
    f.write_text(json.dumps({"event": "usage_summary", "call_id": CALL, "service": "agent", "at": "2026-12-01T10:01:00Z",
                             "agents": {"voice": {"requests": 2, "input": 100, "cache_read": 50, "cache_creation": 0, "output": 10, "cost_usd": 0.004}}}) + "\n")
    monkeypatch.setenv("USAGE_SUMMARY_FILE", str(f))
    cost = get(env_with(tmp_path))["cost"]
    assert cost["total_usd"] == 0.004 and [r["role"] for r in cost["roles"]] == ["voice"] and cost["unpriced"] is False


def test_no_cost_file_and_an_older_call_state_degrade_their_section_only(tmp_path, monkeypatch):
    monkeypatch.delenv("USAGE_SUMMARY_FILE", raising=False)
    env = env_with(tmp_path, decisions=None)

    async def older(id):  # a call-state without the route: the client reads its 404 as None
        return None
    env.cs.call_explain = older
    body = get(env)
    assert body["cost"] is None and body["decisions"] == "unavailable"
    assert [t["seq"] for t in body["turns"]] == [1, 3] and body["turns"][1]["timing"] == TIMING


def test_truncated_decisions_say_so(tmp_path):
    assert get(env_with(tmp_path, truncated=True))["decisions"] == "truncated"


def test_memory_counts_pass_through(tmp_path):
    env = env_with(tmp_path)
    env.cs.calls[CALL]["memory"] = {"facts": 2, "open_items": 1}
    assert get(env)["memory"] == {"facts": 2, "open_items": 1}


def test_bad_or_unknown_id_404(tmp_path):
    env = env_with(tmp_path)
    assert env.sup.get("/api/calls/xyz/explain").status_code == 404
    assert env.sup.get(f"/api/calls/{'b' * 32}/explain").status_code == 404
    assert ("get", "xyz") not in env.cs.requests


def test_upstream_down_503_with_one_audit_row(tmp_path):
    env = env_with(tmp_path)
    env.cs.down = True
    r = env.sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down" and PIN not in r.text
    row = env.audit.rows[-1]
    assert (row["action"], row["reason"], row["call_id"]) == ("calls.watch", "upstream_down", CALL)


def test_one_audit_row_per_session_and_call_shared_with_the_other_call_reads(tmp_path):
    env = env_with(tmp_path)
    before = len(env.audit.rows)
    env.sup.get(f"/api/calls/{CALL}/turns")
    env.sup.get(f"/api/calls/{CALL}/explain")
    env.sup.get(f"/api/calls/{CALL}/explain")
    rows = env.audit.rows[before:]
    assert [(r["action"], r["outcome"], r["call_id"]) for r in rows] == [("calls.watch", "success", CALL)]


def test_route_table_lists_explain():
    assert ("GET", "/api/calls/{call_id}/explain", "calls.watch") in ROUTES


def test_a_join_pins_the_new_agents_prompt_and_a_studio_join_carries_no_old_pin(tmp_path):
    knowledge = {**PINNED, "acting_agent": "knowledge", "prompt_version": "v003", "prompt_sha256": "d" * 64}
    joins = [{**DECISIONS[0], "outcome": "allowed", "action": "joined", "reason": "knowledge", **knowledge, "at": "2026-12-01T10:00:04Z"},
             {"at": "2026-12-01T10:00:12Z", "action": "joined", "outcome": "allowed", "reason": "studio_agent"}]  # prompt_pin gave None
    first, second = get(env_with(tmp_path, decisions=[DECISIONS[0] | {"at": "2026-12-01T10:00:01Z"}, *joins]))["turns"]
    assert first["prompt"]["agent"] == "knowledge" and first["prompt"]["version"] == "v003"
    assert second["prompt"] is None  # "Not recorded", never the knowledge pin carried forward


def test_a_refused_join_keeps_the_pin(tmp_path):
    refused = {"at": "2026-12-01T10:00:12Z", "action": "joined", "outcome": "refused", "reason": "tier too low"}
    first, second = get(env_with(tmp_path, decisions=[DECISIONS[0], refused]))["turns"]
    assert second["prompt"] == first["prompt"] and second["decisions"][0]["outcome"] == "refused"


def test_the_check_models_match_call_states():
    from synapse.callstate.transcript_routes import Checks as Stored
    from synapse.console.explain_api import Checks
    assert Checks.model_json_schema()["properties"] == Stored.model_json_schema()["properties"]


def test_grounding_carries_the_check_verdicts_and_an_old_line_has_none(tmp_path):
    checks = {"citation": "pass", "figures": "fail", "advice": "pass", "currency": "not_run"}
    env = env_with(tmp_path)
    env.cs.calls[CALL]["grounding"] = [{**GROUNDING, "seq": 1, "checks": checks}, GROUNDING]
    first, second, _ = get(env)["turns"]
    assert first["grounding"]["checks"] == checks and second["grounding"]["checks"] is None


def test_a_hold_shows(tmp_path):  # call-state sends only hold and away flow rows (callstate/explain.py)
    flow = [{"at": "2026-12-01T10:00:03Z", "action": "flow", "outcome": "hold", "reason": "hold_limit"}]
    first = get(env_with(tmp_path, decisions=flow))["turns"][0]
    assert [(d["action"], d["outcome"], d["reason"]) for d in first["decisions"]] == [("flow", "hold", "hold_limit")]

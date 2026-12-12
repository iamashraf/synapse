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
          "tts_ttfb_s": [0.1], "input_tokens": 40, "cache_read_tokens": 1900, "cache_creation_tokens": None, "cost_usd": 0.0042,
          "output_tokens": 120, "model": "claude-sonnet-4-5", "memory_reads": {"fact": 2}, "memory_sources": [{"kind": "fact", "at": "2026-11-30"}], "tools": [{"name": "lookup_crm", "s": 1.5, "attempts": 2, "args": {"cid": "withheld"}, "public": None, "result": None,
                                                  "outcome": "ok", "from_s": 0.0}]}
GROUNDING = {"seq": 3, "status": "answered", "gate_score": 0.82,
             "sources": [{"passage_id": "p-1", "document": "Card fees", "heading_path": "Cards > Lost", "effective_date": "2026-01-01"}]}


def env_with(tmp_path, decisions=DECISIONS, truncated=False, **kw):
    env = calls_env(tmp_path, **kw)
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
    assert first["prompt"] == {"agent": "front_door", "version": "v006", "sha256": "a" * 64, "flow": "lost_card_line@3",
                               "released_by": None, "released_at": None, "approved_by": None, "released_how": None}
    assert second["prompt"]["version"] == "v007" and after["prompt"]["version"] == "v007"  # the newest pin carries forward
    assert second["decisions"][1]["rules"] == ["prompt_injection"] and second["decisions"][1]["policy_sha256"] == "c" * 64
    assert second["steps"] == [{"step": "lost_card", "event": "handoff", "at": "2026-12-01T10:00:12Z"}]
    assert first["timing"] is None and second["timing"] == TIMING
    assert first["grounding"] is None
    assert second["grounding"] == {"status": "answered", "gate_score": 0.82, "checks": None,
                                   "sources": [{"document": "Card fees", "heading_path": "Cards > Lost", "effective_date": "2026-01-01"}]}


def test_each_reply_names_the_step_it_was_written_in_even_without_a_move(tmp_path):
    # the live shape of a built-in hand-off (main_line) and of a console-built one-step line: moves only on some replies
    env = env_with(tmp_path)
    env.cs.calls[CALL].update(path=[{"step": "front", "event": "start", "at": "2026-12-01T09:59:59Z"},
                                    {"step": "general_help", "event": "handoff_general_help", "at": "2026-12-01T10:00:12Z"}])
    first, second, after = get(env)["turns"]
    assert [s["step"] for s in first["steps"]] == ["front"] and first["step"] == "front"
    assert [s["step"] for s in second["steps"]] == ["general_help"] and second["step"] == "general_help"
    assert after["step"] is None  # no reply: nothing was written in a step
    env.cs.calls[CALL].update(path=[{"step": "help", "event": "start", "at": "2026-12-01T09:59:59Z"}])
    first, second, _ = get(env)["turns"]
    assert second["steps"] == [] and second["step"] == "help"  # stayed: the step is still known
    env.cs.calls[CALL].update(path=[{"step": "help", "event": "timeout", "at": "2026-12-01T10:00:12Z"}])  # the cap cut the start
    first, second, _ = get(env)["turns"]
    assert first["step"] is None and second["step"] == "help"


def test_a_turn_before_any_pin_has_no_prompt_and_no_trailing_turn_when_nothing_follows(tmp_path):
    body = get(env_with(tmp_path, decisions=[DECISIONS[2]]))
    assert [t["seq"] for t in body["turns"]] == [1, 3]
    assert [t["prompt"] for t in body["turns"]] == [None, None]


def test_reasons_are_masked_and_extra_fields_never_leave(tmp_path):
    env = env_with(tmp_path, decisions=[{**DECISIONS[0], "customer_id": "cust_48213", "card_id": "CARD-1", "trace_id": "f" * 32}])
    r = env.sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 200
    decision = r.json()["turns"][0]["decisions"][0]
    assert set(decision) == {"at", "action", "outcome", "reason", "rules", "step", "policy_sha256", "rule",
                             "agent", "version", "sha256", "grant", "tier", "route_reason", "admitted_by", "by", "by_kind", "queue", "turn"}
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


def wrow(action="tools.call", outcome="success", reason="tool_ok", ts="2026-12-01T10:00:18.250000Z", call_id=CALL, resource="tool:crm_lookup",
         actor="worker"):
    """A worker audit row as the tools audit file holds it (the chain reader yields the same fields, its resource apart)."""
    return {"ts": ts, "actor": actor, "action": action, "outcome": outcome, "reason": reason, "call_id": call_id, "resource": resource}


WORKER = [wrow(), wrow("flow.engine", reason="engine_langgraph", ts="2026-12-01T10:00:01Z", resource=None),
          wrow("turn.model", "error", "first_token_deadline", ts="2026-12-01T10:00:05.900000Z", resource="agent:front_door"),
          wrow("tools.call", "refused", "tool_cap", ts="2026-12-01T10:00:25Z", resource="tool:*"),
          wrow("flow.graph", "error", "graph_failed", ts="2026-12-01T10:00:26Z", resource=None),
          wrow(call_id="b" * 32, reason=PIN), wrow(actor="7", reason=PIN), wrow("console.thing", reason=PIN)]


def env_with_worker(tmp_path, rows=WORKER, **tools):
    from synapse.console.tools_api import ToolsConfig
    audit = tmp_path / "tools-audit.jsonl"
    audit.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return env_with(tmp_path, tools=ToolsConfig(audit_files=(audit,), **tools))


def test_worker_rows_sit_beside_the_decisions_of_their_turn(tmp_path):
    body = get(env_with_worker(tmp_path))
    assert body["worker"] == "ok" and body["engine"] == "langgraph"
    first, second, after = body["turns"]
    # 10:00:05.9 is in the answer's own second: it led to that answer
    assert first["worker"] == [{"at": "2026-12-01T10:00:05.900000Z", "action": "turn.model", "outcome": "error",
                                "reason": "first_token_deadline", "tool": None, "by": "front_door", "by_kind": "agent"}]
    assert second["worker"] == [{"at": "2026-12-01T10:00:18.250000Z", "action": "tools.call", "outcome": "success",
                                 "reason": "tool_ok", "tool": "crm_lookup", "by": "crm_lookup", "by_kind": "code"}]
    assert [(w["action"], w["tool"]) for w in after["worker"]] == [("tools.call", None), ("flow.graph", None)]  # tool:* names none
    assert PIN not in json.dumps(body)  # another call's, a staff member's and an unknown action's rows never show


def test_a_broken_worker_chain_shows_no_chain_row_and_says_so(tmp_path, monkeypatch):
    from synapse.console import explain_api
    from synapse.console.errors import ApiError

    def broken(*_a):
        yield "tool:x", wrow(ts="2026-12-01T10:00:02Z")
        raise ApiError(503, "audit_chain_broken", "x")
    monkeypatch.setattr(explain_api, "_chain_iter", broken)
    body = get(env_with_worker(tmp_path, [wrow()], audit_chain=(tmp_path / "chain", tmp_path / "keys")))
    assert body["worker"] == "unavailable" and [w["at"] for t in body["turns"] for w in t["worker"]] == ["2026-12-01T10:00:18.250000Z"]


def test_chain_rows_count_and_too_many_rows_are_cut(tmp_path, monkeypatch):
    from synapse.console import explain_api
    monkeypatch.setattr(explain_api, "_chain_iter", lambda *a: iter([("tool:x", wrow(ts="2026-12-01T10:00:02Z"))]))
    body = get(env_with_worker(tmp_path, [wrow()] * explain_api.WORKER_MAX, audit_chain=(tmp_path / "chain", tmp_path / "keys")))
    assert body["worker"] == "truncated" and sum(len(t["worker"]) for t in body["turns"]) == explain_api.WORKER_MAX
    assert body["turns"][0]["worker"][0]["tool"] == "x"  # the oldest kept: the chain's row


def test_no_worker_trail_is_off_and_no_engine(tmp_path):
    body = get(env_with(tmp_path))
    assert body["worker"] == "off" and body["engine"] is None and all(t["worker"] == [] for t in body["turns"])


def test_a_fixed_line_is_named_beside_the_fault_that_made_code_say_it(tmp_path):
    from synapse.workers import lines
    env = env_with_worker(tmp_path, [wrow("turn.model", "error", "first_token_deadline", ts="2026-12-01T10:00:19Z", resource=None)])
    env.cs.calls[CALL]["transcript"] = [*TRANSCRIPT[:3], {**TRANSCRIPT[3], "text": lines.MODEL_TROUBLE}]
    first, second, _ = get(env)["turns"]
    assert first["line"] is None  # the model's own words
    assert second["line"] == "model_trouble" and [w["reason"] for w in second["worker"]] == ["first_token_deadline"]
    assert second["timing"]["cost_usd"] == 0.0042  # the voice model's cost of that turn


def test_reads_that_verify_the_whole_worker_trail_are_rate_limited_per_session(tmp_path):
    # explain and turns each verify the worker's whole audit chain per read: reopening a panel in a loop must not cost
    # the console without bound, and the check itself is never skipped or cached
    env = env_with(tmp_path)
    for i in range(20):  # the panels poll every 30 s: twenty a minute is far above one person's use
        assert env.sup.get(f"/api/calls/{CALL}/{'explain' if i % 2 else 'turns'}").status_code == 200
    r = env.sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 429 and r.headers["Retry-After"] == "60"
    assert env.sup.get(f"/api/calls/{CALL}").status_code == 200  # the call's own detail reads no trail: not limited
    assert env.sup.get(f"/api/calls/{'f' * 32}/explain").status_code == 404  # another call counts on its own, so it is not 429


# ---- observers: coverage per line and the post-call review ----

def observers(tmp_path, coverage, review=None, state="ended"):
    env = env_with(tmp_path)
    env.cs.calls[CALL]["state"] = state
    env.cs.explain_map[CALL]["observers"] = {"coverage": coverage, "review": review}
    return get(env)


def test_each_turn_shows_which_observer_saw_each_line_and_which_did_not(tmp_path):
    cov = [{"observer": "guard", "turn": 0, "status": "ok"}, {"observer": "sentiment", "turn": 0, "status": "timeout"},
           {"observer": "quality", "turn": 1, "status": "ok"}, {"observer": "sentiment", "turn": 2, "status": "ok"}]
    body = observers(tmp_path, cov)
    first, second = body["turns"][:2]
    assert first["observed"] == [{"observer": "guard", "seq": 0, "status": "ok"}, {"observer": "sentiment", "seq": 0, "status": "timeout"},
                                 {"observer": "quality", "seq": 1, "status": "ok"}]
    assert {(o["observer"], o["seq"]): o["status"] for o in second["observed"]} == {
        ("guard", 2): "not_reported", ("sentiment", 2): "ok", ("quality", 3): "not_reported"}
    rows = {r["observer"]: r for r in body["observers"]}
    assert rows["guard"]["state"] == "partial" and rows["guard"]["counts"] == {"ok": 1, "not_reported": 1}
    assert rows["sentiment"]["state"] == "partial" and rows["sentiment"]["expected"] == 2
    assert rows["reviewer"]["state"] == "not_running" and body["review"] is None


def test_no_report_at_all_is_not_running_and_a_degraded_observer_says_why(tmp_path):
    body = observers(tmp_path, [{"observer": "sentiment", "turn": s, "status": "no_prompt"} for s in (0, 2)])
    rows = {r["observer"]: r["state"] for r in body["observers"]}
    assert rows == {"guard": "not_running", "sentiment": "no_prompt", "quality": "not_running", "reviewer": "not_running"}


def test_an_older_call_state_says_nothing_about_observers_rather_than_not_running(tmp_path):
    body = get(env_with(tmp_path))  # no "observers" key in the decision read
    assert body["observers"] is None and body["review"] is None and all(t["observed"] == [] for t in body["turns"])


def test_the_post_call_review_shows_masked(tmp_path):
    review = {"status": "ok", "summary": f"card {CARD} frozen", "quality": 4, "quality_by": "done", "went_well": ["quick"], "went_badly": [f"asked pin {PIN}"],
              "questions": [{"turn": 3, "about": "why freeze"}], "partial": False, "model": "claude-haiku-5-5",
              "input_tokens": 900, "output_tokens": 100, "cost_usd": 0.00014}
    body = observers(tmp_path, [], review)
    r = body["review"]
    assert r["quality_by"] == "done"
    assert r["quality"] == 4 and r["questions"] == [{"seq": 3, "about": "why freeze"}] and r["cost_usd"] == 0.00014
    assert CARD not in json.dumps(r) and PIN not in json.dumps(r)
    assert {x["observer"]: x["state"] for x in body["observers"]}["reviewer"] == "ok"


def test_a_live_call_has_no_reviewer_due_yet(tmp_path):
    body = observers(tmp_path, [], state="active")
    assert {x["observer"]: x["state"] for x in body["observers"]}["reviewer"] == "idle"


def test_the_graph_engines_node_records_show_with_prompt_model_and_decider(tmp_path):
    rows = [
        {"at": "2026-12-01T10:00:01Z", "thread": CALL, "flow": "graph_line", "version": "v001", "node": "__init__", "step": "front",
         "by": {"kind": "call-state"}, "delta": {"step": "front", "seq": 0, "v__tries": 0}, "state": {"step": "front", "seq": 0, "v__tries": 0}},
        {"at": "2026-12-01T10:00:12Z", "thread": CALL, "flow": "graph_line", "version": "v001", "node": "front__wait", "step": "front",
         "event": "handoff_lost_card", "status": "done", "duration_ms": 0.4, "agent": "front_door", "model": "claude-haiku-5-5",
         "by": {"kind": "assistant"}, "prompt": {"prompt_id": "front_door", "prompt_version": "v003", "prompt_sha256": "a" * 64},
         "delta": {"event": "handoff_lost_card", "v__tries": 1}, "state": {"step": "front", "v__tries": 1}},
        {"at": "2026-12-01T10:00:20Z", "thread": CALL + "/1", "node": "order_review__wait", "step": "order_review",
         "event": "approved", "by": {"kind": "staff", "who": "ann"}, "delta": {}, "state": {}},
        {"thread": "not a thread", "node": "x"},  # one bad row is dropped, never the drawer
    ]
    env = env_with(tmp_path)
    env.cs.explain_map[CALL] = {"items": DECISIONS, "truncated": False, "graph": rows}
    g = get(env)["graph"]
    assert [n["node"] for n in g] == ["__init__", "front__wait", "order_review__wait"]
    assert g[1]["prompt"]["prompt_version"] == "v003" and g[1]["model"] == "claude-haiku-5-5" and g[1]["state"]["v__tries"] == 1
    assert g[2]["by"] == {"kind": "staff", "who": "ann"}


def test_a_machine_call_has_no_graph_section(tmp_path):
    assert get(env_with(tmp_path))["graph"] is None


def test_bank_tool_calls_and_staff_decisions_pass_through(tmp_path):
    rows = [{"at": "2026-12-01T10:00:04Z", "action": "get_balance", "outcome": "allowed", "rule": "P7"},
            {"at": "2026-12-01T10:00:04Z", "action": "tool.connector_call", "outcome": "refused", "reason": "not in step"},
            {"at": "2026-12-01T10:00:04Z", "action": "staff.escalation_decline", "outcome": "ok", "reason": "offer declined"}]
    first = get(env_with(tmp_path, decisions=rows))["turns"][0]
    assert [(d["action"], d["outcome"]) for d in first["decisions"]] == [("get_balance", "allowed"), ("tool.connector_call", "refused"),
                                                                       ("staff.escalation_decline", "ok")]
    assert first["decisions"][0]["rule"] == "P7" and first["decisions"][1]["rule"] is None


def _release(tmp_path, agent, version, actor, approver=None):
    from synapse.console.store import tx
    db = tmp_path / "console" / "console.sqlite3"
    with tx(db) as c:
        ids = []
        if approver:
            ids = [c.execute("INSERT INTO prompt_approvals(agent, version, kind, version_sha, gate_sha, approver, at, stepup_at) "
                             "VALUES(?,?,'request',?,?,?,?,?)", (agent, version, "a" * 64, "g" * 64, actor, 1.0, 1.0)).lastrowid,
                   c.execute("INSERT INTO prompt_approvals(agent, version, kind, version_sha, gate_sha, approver, at, stepup_at) "
                             "VALUES(?,?,'approve',?,?,?,?,?)", (agent, version, "a" * 64, "g" * 64, approver, 2.0, 2.0)).lastrowid]
        c.execute("INSERT INTO prompt_releases(agent, action, from_version, to_version, actor, role, reason, gate_sha, approvals, at) "
                  "VALUES(?,'promote',NULL,?,?,'admin','ok',NULL,?,?)", (agent, version, actor, json.dumps(ids), 1_764_583_200.0))


def test_the_prompt_pin_names_who_released_and_who_approved_that_version(tmp_path):
    env = env_with(tmp_path)
    _release(tmp_path, "lost_card", "v007", "adm-ann", approver="adm-bob")
    _release(tmp_path, "front_door", "v006", "adm-cy")
    first, second, _ = get(env)["turns"]
    assert (first["prompt"]["released_by"], first["prompt"]["approved_by"]) == ("adm-cy", None)
    assert (second["prompt"]["released_by"], second["prompt"]["approved_by"]) == ("adm-ann", "adm-bob")
    assert second["prompt"]["released_at"] == "2025-12-01T10:00:00Z"


def test_a_version_never_released_from_the_console_names_nobody(tmp_path):
    first = get(env_with(tmp_path))["turns"][0]
    assert first["prompt"]["released_by"] is None and first["prompt"]["approved_by"] is None


def test_a_version_the_gate_or_a_seed_promoted_says_so_with_its_time_and_names_no_person(tmp_path):
    from synapse.prompts.registry import load_registry, promoted_how
    env = env_with(tmp_path)
    agents = load_registry(env.prompts, "").agents
    agent, version, (how, at) = next((a, k, h) for a, e in agents.items() for k in e.versions if (h := promoted_how(e, k)))
    env.cs.explain_map[CALL] = {"items": [{**DECISIONS[0], "acting_agent": agent, "prompt_version": version}], "truncated": False}
    first = get(env)["turns"][0]
    assert (first["prompt"]["released_by"], first["prompt"]["released_how"], first["prompt"]["released_at"]) == (None, how, at)


def test_staff_review_decisions_carry_the_code_and_a_masked_note(tmp_path):
    env = env_with(tmp_path)
    env.cs.explain_map[CALL]["reviews"] = [
        {"at": "2026-12-01T10:00:40Z", "tool": "open_dispute", "outcome": "rejected", "reason": "not_eligible",
         "note": f"card {CARD} flagged", "extra": "dropped"},
        {"at": "2026-12-01T10:00:41Z", "tool": "open_dispute", "outcome": "rejected", "reason": "made_up"}]
    got = get(env)["reviews"]
    assert len(got) == 1 and got[0]["reason"] == "not_eligible" and CARD not in got[0]["note"] and "extra" not in got[0]


def test_a_graph_call_turn_with_no_pinned_decision_takes_the_prompt_from_the_graph_node_row(tmp_path):
    """A front-door turn of a graph call writes no decision row with a pin: the agent node row's prompt names the version."""
    rows = [{"at": "2026-12-01T10:00:01Z", "thread": CALL, "flow": "graph_line", "version": "v001", "node": "__init__", "step": "front",
             "by": {"kind": "call-state"}, "delta": {}, "state": {}},
            {"at": "2026-12-01T10:00:02Z", "thread": CALL, "flow": "graph_line", "version": "v001", "node": "front__enter", "step": "front",
             "agent": "front_door", "prompt": {"prompt_id": "front_door", "prompt_version": "v007", "prompt_sha256": "a" * 64},
             "by": {"kind": "call-state"}, "delta": {}, "state": {}}]
    env = env_with(tmp_path, decisions=[DECISIONS[2]])
    env.cs.explain_map[CALL] = {"items": [DECISIONS[2]], "truncated": False, "graph": rows}
    turns = get(env)["turns"]
    assert [(t["seq"], t["prompt"]["agent"], t["prompt"]["version"], t["prompt"]["flow"]) for t in turns] == [
        (1, "front_door", "v007", "graph_line@v001"), (3, "front_door", "v007", "graph_line@v001")]
    env.cs.explain_map[CALL] = {"items": DECISIONS, "truncated": False, "graph": rows}  # a pinned decision row still wins
    assert get(env)["turns"][0]["prompt"]["version"] == "v006"


def test_an_escalation_raise_carries_its_queue(tmp_path):
    rows = [{"at": "2026-12-01T10:00:04Z", "action": "escalation.raise", "outcome": "ok", "reason": "escalation queued", "queue": "general"}]
    assert get(env_with(tmp_path, decisions=rows))["turns"][0]["decisions"][0]["queue"] == "general"


def test_a_staff_decision_carries_the_person_and_nothing_else_about_them(tmp_path):
    row = {"at": "2026-12-01T10:00:31Z", "action": "staff.escalation_accept", "outcome": "ok", "reason": "escalation offer accepted",
           "rule": "P4D", "by": "demo-agent-1", "staff_id": "stf-0001", "staff_email": "d@x.test"}
    r = env_with(tmp_path, decisions=[row]).sup.get(f"/api/calls/{CALL}/explain")
    assert r.status_code == 200
    d = [d for t in r.json()["turns"] for d in t["decisions"]][0]
    assert d["by"] == "demo-agent-1" and "stf-0001" not in r.text and "d@x.test" not in r.text


def test_loop_and_cost_stops_show_as_code_and_the_decisions_carry_their_actor(tmp_path):
    rows = [wrow("turn.loop", "error", "repeat_limit", ts="2026-12-01T10:00:05.900000Z", resource="agent:front_door"),
            wrow("turn.cost", "error", "cost_limit", ts="2026-12-01T10:00:18.250000Z", resource="agent:front_door")]
    flow = [{"at": "2026-12-01T10:00:03Z", "action": "tool.event", "outcome": "over_limit", "reason": "x", "by": "result_limit", "by_kind": "code"}]
    body = get(env_with_worker(tmp_path, rows))
    assert [(w["action"], w["by"], w["by_kind"]) for t in body["turns"] for w in t["worker"]] == [("turn.loop", "repeat_limit", "code"), ("turn.cost", "cost_budget", "code")]
    sub = tmp_path / "b"
    sub.mkdir()
    d = get(env_with(sub, decisions=flow))["turns"][0]["decisions"][0]
    assert (d["by"], d["by_kind"]) == ("result_limit", "code")


def test_an_unverifiable_quality_verdict_is_explained_not_a_503(tmp_path):
    env = env_with(tmp_path)
    env.cs.explain_map[CALL]["observers"] = {"coverage": [], "review": None, "quality": [
        {"turn": 3, "value": "unverifiable", "reason": "tool result withheld", "tools": [{"name": "check_balance", "result": "withheld"}]}]}
    turns = [t for t in get(env)["turns"] if t["quality"]]
    assert [t["quality"]["value"] for t in turns] == ["unverifiable"]


def test_the_console_quality_values_are_the_ones_call_state_writes():
    import typing
    from synapse.callstate.signals import VALUES
    from synapse.console.explain_api import QualityCheck
    from synapse.console.calls_api import WallRow, WatchValue
    from synapse.callstate.overview import RANK
    assert set(typing.get_args(QualityCheck.model_fields["value"].annotation)) == set(VALUES["quality"])
    assert all(set(RANK[n]) <= set(VALUES[n]) for n in RANK)  # the wall reads a subset of what call-state accepts
    assert set(typing.get_args(typing.get_args(WallRow.model_fields["mood"].annotation)[0])) == set(VALUES["sentiment"])
    assert set(typing.get_args(WatchValue)) == {v for vals in RANK.values() for v in vals}  # the wall's own subset: unverifiable is neutral there


def test_an_unknown_worker_action_shows_as_other_with_no_detail(tmp_path):
    """console-2 M3: not dropped, and nothing but when and how it ended (its reason may be anything the worker wrote)."""
    rows = [wrow(), wrow("memory.recall", "error", "call_state_unavailable", ts="2026-12-01T10:00:19Z", resource="tool:crm_lookup")]
    body = get(env_with_worker(tmp_path, rows))
    seen = [w for t in body["turns"] for w in t["worker"] if w["action"] == "other"]
    assert seen == [{"at": "2026-12-01T10:00:19Z", "action": "other", "outcome": "error", "reason": None, "tool": None, "by": None, "by_kind": None}]

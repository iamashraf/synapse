"""GET /api/calls/{id}/turns: per-turn timings of one call (calls.watch), numbers only, one audit row per view."""
import json

from console_fixtures import CALL, PW, calls_env
from synapse.console.routes_table import ROUTES
from synapse.console.tools_api import ToolsConfig

NEWER = {"tools": [], "output_tokens": None, "model": None, "memory_reads": None, "memory_sources": []}  # served for a turn that sent none of them
TURNS = [{"seq": 1, "at": "2026-12-01T10:00:02Z", "end_of_turn_s": 0.71, "first_audio_s": 1.25, "stt_s": [0.31], "llm_ttft_s": [0.8, 0.4], "tts_ttfb_s": [0.12]},
         {"seq": 3, "at": "2026-12-01T10:00:09Z", "end_of_turn_s": None, "first_audio_s": None, "stt_s": [], "llm_ttft_s": [0.5], "tts_ttfb_s": []}]


def env_with(tmp_path, turns=TURNS):
    env = calls_env(tmp_path)
    env.cs.start()
    if turns is not None:
        env.cs.calls[CALL]["turns"] = turns
    return env


def test_gating(tmp_path):
    env = env_with(tmp_path)
    env.app.state.ctx.users.add_user("x-su", PW, "superuser")
    su = env.session("x-su")
    assert env.sup.get(f"/api/calls/{CALL}/turns").status_code == 200
    env.cs.requests.clear()
    for c in (env.agent, env.admin, su):
        assert c.get(f"/api/calls/{CALL}/turns").status_code == 403
    assert env.cs.requests == []


def test_shape(tmp_path):
    r = env_with(tmp_path).sup.get(f"/api/calls/{CALL}/turns")
    no_tokens = {**dict.fromkeys(("input_tokens", "cache_read_tokens", "cache_creation_tokens", "cost_usd")), **NEWER}
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": [{**t, **no_tokens} for t in TURNS], "context": []}


def test_an_older_call_state_without_turns_is_an_empty_list(tmp_path):
    r = env_with(tmp_path, turns=None).sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": [], "context": []}


def test_a_turn_stored_before_the_end_of_turn_delay_was_kept_serves_none(tmp_path):
    older = {k: v for k, v in TURNS[0].items() if k != "end_of_turn_s"}
    r = env_with(tmp_path, [older]).sup.get(f"/api/calls/{CALL}/turns")
    no_tokens = {**dict.fromkeys(("input_tokens", "cache_read_tokens", "cache_creation_tokens", "cost_usd")), **NEWER}
    assert r.status_code == 200 and r.json()["items"] == [{**older, "end_of_turn_s": None, **no_tokens}]


def test_extra_upstream_fields_and_text_never_leave(tmp_path):
    env = env_with(tmp_path, [{**TURNS[0], "text": "my PIN is 4821", "customer_id": "C0001"}])
    r = env.sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and set(r.json()["items"][0]) == set(TURNS[0]) | {"input_tokens", "cache_read_tokens", "cache_creation_tokens", "cost_usd", *NEWER}
    assert "4821" not in r.text and "C0001" not in r.text


def test_a_malformed_row_is_503_not_a_partial_answer(tmp_path):
    env = env_with(tmp_path, [{**TURNS[0], "stt_s": ["fast"]}])
    r = env.sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 503 and "fast" not in r.text


def test_bad_or_unknown_id_404(tmp_path):
    env = env_with(tmp_path)
    assert env.sup.get("/api/calls/xyz/turns").status_code == 404
    assert env.sup.get(f"/api/calls/{'b' * 32}/turns").status_code == 404
    assert ("get", "xyz") not in env.cs.requests


def test_upstream_down_503(tmp_path):
    env = env_with(tmp_path)
    env.cs.down = True
    r = env.sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 503 and r.json()["error"]["code"] == "dependency_down"
    row = env.audit.rows[-1]
    assert (row["action"], row["reason"], row["call_id"]) == ("calls.watch", "upstream_down", CALL)


def test_one_audit_row_per_session_and_call(tmp_path):
    env = env_with(tmp_path)
    before = len(env.audit.rows)
    env.sup.get(f"/api/calls/{CALL}/turns")
    env.sup.get(f"/api/calls/{CALL}/turns")
    rows = env.audit.rows[before:]
    assert [(r["action"], r["outcome"], r["reason"], r["call_id"]) for r in rows] == [("calls.watch", "success", "ok", CALL)]


def test_route_table_lists_turns():
    assert ("GET", "/api/calls/{call_id}/turns", "calls.watch") in ROUTES



TOKENS = {"input_tokens": 120, "cache_read_tokens": 2048, "cache_creation_tokens": 96}


def context_row(reason="context_budget", call_id=CALL, ts="2026-12-01T10:00:05Z", action="turn.context", outcome="success"):
    """The worker's audit row for a context compaction (spec 2026-12-02-long-call-context: turn.context, its reason
    context_budget, or summary_failed when the oldest turns were cut instead). The outcome is the sink's own."""
    return {"ts": ts, "actor": "worker", "action": action, "outcome": outcome, "reason": reason, "call_id": call_id}


ROWS = [context_row(ts="2026-12-01T10:00:07Z", reason="summary_failed", outcome="error"), context_row(),
        context_row(call_id="b" * 32), context_row(action="turn.model", outcome="error", reason="model_failed"),
        context_row(reason="dropped my PIN 4821"), context_row(reason=["context_budget"])]
WANT = [{"at": "2026-12-01T10:00:05Z", "kind": "compacted"}, {"at": "2026-12-01T10:00:07Z", "kind": "truncated"}]


def env_with_audit(tmp_path, rows, turns=TURNS, **tools):
    audit = tmp_path / "tools-audit.jsonl"
    audit.write_text("".join(json.dumps(r) + "\n" for r in rows))
    env = calls_env(tmp_path, tools=ToolsConfig(audit_files=(audit,), **tools))
    env.cs.start()
    env.cs.calls[CALL]["turns"] = turns
    return env


def test_token_counts_pass_and_an_older_turn_without_them_is_none(tmp_path):
    env = env_with(tmp_path, [{**TURNS[0], **TOKENS}, TURNS[1]])
    items = env.sup.get(f"/api/calls/{CALL}/turns").json()["items"]
    assert {k: items[0][k] for k in TOKENS} == TOKENS and all(items[1][k] is None for k in TOKENS)


def test_compaction_rows_of_this_call_only_are_listed_oldest_first_with_no_reason_or_text(tmp_path):
    r = env_with_audit(tmp_path, ROWS).sup.get(f"/api/calls/{CALL}/turns")
    assert r.json()["context"] == WANT and "4821" not in r.text


def test_compaction_rows_on_the_verified_chain_count_and_a_broken_chain_shows_none(tmp_path, monkeypatch):
    from synapse.console import calls_api
    from synapse.console.errors import ApiError
    chain = (tmp_path / "chain", tmp_path / "keys")
    monkeypatch.setattr(calls_api, "_chain_iter", lambda *a: ((None, r) for r in ROWS) if a == chain else iter(()))
    env = env_with_audit(tmp_path, [], audit_chain=chain)
    assert env.sup.get(f"/api/calls/{CALL}/turns").json()["context"] == WANT

    def broken(*_a):
        raise ApiError(503, "audit_chain_broken", "x")
        yield
    monkeypatch.setattr(calls_api, "_chain_iter", broken)
    r = env.sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and r.json()["context"] == [] and len(r.json()["items"]) == 2


def test_no_audit_files_means_no_markers(tmp_path):
    assert env_with(tmp_path).sup.get(f"/api/calls/{CALL}/turns").json()["context"] == []

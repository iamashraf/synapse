"""GET /api/calls/{id}/turns: per-turn timings of one call (calls.watch), numbers only, one audit row per view."""
from console_fixtures import CALL, PW, calls_env
from synapse.console.routes_table import ROUTES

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
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": TURNS}


def test_an_older_call_state_without_turns_is_an_empty_list(tmp_path):
    r = env_with(tmp_path, turns=None).sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and r.json() == {"call_id": CALL, "items": []}


def test_a_turn_stored_before_the_end_of_turn_delay_was_kept_serves_none(tmp_path):
    older = {k: v for k, v in TURNS[0].items() if k != "end_of_turn_s"}
    r = env_with(tmp_path, [older]).sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and r.json()["items"] == [{**older, "end_of_turn_s": None}]


def test_extra_upstream_fields_and_text_never_leave(tmp_path):
    env = env_with(tmp_path, [{**TURNS[0], "text": "my PIN is 4821", "customer_id": "C0001"}])
    r = env.sup.get(f"/api/calls/{CALL}/turns")
    assert r.status_code == 200 and set(r.json()["items"][0]) == set(TURNS[0])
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
    env.sup.get(f"/api/calls/{CALL}/turns")  # the panel's poll
    rows = env.audit.rows[before:]
    assert [(r["action"], r["outcome"], r["reason"], r["call_id"]) for r in rows] == [("calls.watch", "success", "ok", CALL)]


def test_route_table_lists_turns():
    assert ("GET", "/api/calls/{call_id}/turns", "calls.watch") in ROUTES

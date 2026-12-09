"""The live wall's per-call row through the console: only for a calls.watch viewer, checked, with why it needs attention."""
from console_fixtures import CALL, CALL2, calls_env

ROW = {"agents": ["front_door", "lost_card"], "person": False, "mood": ["calm", "angry"],
       "worst": {"sentiment": {"value": "angry", "at": "2026-11-13T16:31:20Z"}, "guard": {"value": "high", "at": "2026-11-13T16:31:30Z"}},
       "note": {"watcher": "sentiment", "value": "angry", "reason": "Shouting, card 4111 1111 1111 1111."},
       "interventions": {"coach": 1, "flag": 1, "lock": 0}, "flagged_at": "2026-11-13T16:31:40Z", "score": None, "summary": None}


def rows(client):
    return {i["id"]: i for i in client.get("/api/calls?state=all").json()["items"]}


def test_a_supervisor_gets_the_row_with_why_it_needs_attention_and_an_agent_gets_none(tmp_path):
    env = calls_env(tmp_path)
    env.cs.start(CALL)
    env.cs.scenario(CALL2)
    env.cs.wall_rows = {CALL: ROW, CALL2: {**ROW, "mood": ["angry", "calm"]}}
    live, ended = rows(env.sup)[CALL], rows(env.sup)[CALL2]
    assert live["overview"]["attention"] == ["flag", "angry", "risk"]
    assert ended["overview"]["attention"] == ["flag", "risk"]  # an ended call is not angry now
    assert "4111" not in live["overview"]["note"]["reason"] and live["overview"]["agents"] == ["front_door", "lost_card"]
    assert ended["ended_at"] == "2026-11-13T16:33:05Z"
    assert all(i["overview"] is None for i in rows(env.agent).values())


def test_opening_a_call_after_its_flag_clears_the_flag_and_an_ended_high_risk(tmp_path):
    env = calls_env(tmp_path)
    env.cs.scenario(CALL)
    env.cs.wall_rows = {CALL: ROW}
    env.cs.actions[CALL] = {"items": [], "truncated": False}
    assert env.sup.get(f"/api/calls/{CALL}/actions").status_code == 200  # a calls.watch view of the call
    assert rows(env.sup)[CALL]["overview"]["attention"] == []

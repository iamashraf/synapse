"""The live wall's per-call row: built from the same signals, interventions and review the call story reads."""
import json

from synapse.callstate.overview import build
from test_callstate_staff_wiring import H, peer_client
from test_interventions import backed, line, sig, world  # noqa: F401  (world is a fixture)


def s(seq, name, value, turn, reason=""):
    return {"seq": seq, "at": f"2026-12-08T10:00:{seq:02d}Z", "name": name, "value": value, "turn": turn, "reason": reason}


CALL = {"id": "c" * 32, "transcript": [
    {"seq": 1, "who": "agent", "by": {"agent": "front_door"}}, {"seq": 2, "who": "caller"},
    {"seq": 3, "who": "agent", "by": {"agent": "lost_card"}}, {"seq": 4, "who": "caller"},
    {"seq": 5, "who": "agent", "by": {"agent": "lost_card"}}, {"seq": 6, "who": "caller"}]}


def test_the_row_holds_the_agent_path_mood_per_line_worst_finding_per_watcher_and_newest_note():
    signals = [s(1, "sentiment", "calm", 2), s(2, "guard", "medium", 2, "asks to drop rules"), s(3, "sentiment", "angry", 4, "shouting"),
               s(4, "sentiment", "calm", 4), s(5, "guard", "low", 4), s(6, "quality", "weak", 5, "no way forward"),
               s(7, "sentiment", "frustrated", 6, "still pushing"), s(8, "supervisor", "coach", 6), s(9, "guard", "error", 6)]
    out = build(CALL, signals, [("coach", 1.0), ("flag", 1765188000.0), ("flag", 1765188100.0)], ("ok", json.dumps({"quality": 3, "summary": "Lost card."})), False)
    assert out["agents"] == ["front_door", "lost_card"] and out["person"] is False
    assert out["mood"] == ["calm", "calm", "frustrated"]  # line 4 was judged again: its newest reading counts
    assert {k: v["value"] for k, v in out["worst"].items()} == {"guard": "medium", "sentiment": "frustrated", "quality": "weak"}
    assert out["note"] == {"watcher": "sentiment", "value": "frustrated", "reason": "still pushing"}
    assert out["interventions"] == {"coach": 1, "flag": 2, "lock": 0}
    assert out["flagged_at"] == "2025-12-08T10:00:00Z"
    assert (out["score"], out["summary"]) == (3, "Lost card.")


def test_a_quiet_call_has_no_findings_no_score_and_a_person_who_spoke():
    out = build({**CALL, "transcript": [*CALL["transcript"], {"seq": 7, "who": "person"}]}, [s(1, "sentiment", "calm", 2)], [],
                ("error", "{}"), False)
    assert (out["worst"], out["note"], out["score"], out["summary"], out["flagged_at"]) == ({}, None, None, None, None)
    assert out["person"] is True and out["mood"] == ["calm"]


def test_the_list_carries_the_row_only_when_asked(world):  # noqa: F811
    app, c, call, obs, _ = world
    cid = call["call_id"]
    assert backed(c, call, obs, "flag").status_code == 204
    staff = peer_client(app, "console")
    [plain] = staff.get("/staff/calls?state=all", headers=H).json()["items"]
    assert "overview" not in plain
    [row] = staff.get("/staff/calls?state=all&overview=true", headers=H).json()["items"]
    assert row["overview"]["interventions"]["flag"] == 1 and row["overview"]["worst"]["sentiment"]["value"] == "distressed"
    assert row["overview"]["flagged_at"].endswith("Z") and row["id"] == cid

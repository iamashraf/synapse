"""Per call health facts from call-state's audit file and transcripts: closed fields and numbers only."""
import json

from synapse.callstate.health_calls import read_call_health

A, B, C = "a" * 32, "b" * 32, "c" * 32
DAY = 1_764_547_200.0  # 2025-12-01T00:00:00Z


def pin(cid, agent="lost_card", v="v001", **kw):
    return {"call_id": cid, "customer_id": "cust_48213", "prompt_id": agent, "prompt_version": v, "reason": "caller said 4929",
            "action": "message", "outcome": "allowed", **kw}


def call(cid, at=DAY, timings=()):
    lines = [{"seq": i, "at": "2025-12-01T00:00:0%dZ" % i, "who": "agent", "text": "secret words 4929", "timings": t} for i, t in enumerate(timings)]
    return {"id": cid, "created_at": at, "transcript": lines}


def test_counts_attribution_and_turns_per_call(tmp_path):
    log = tmp_path / "audit.jsonl"
    log.write_text("".join(json.dumps(i) + "\n" for i in (
        pin(A, agent="front_door"), pin(A, action="handoff"), pin(A, action="freeze_card", outcome="refused"), pin(A, v="v002", action="guard_flag"),
        pin(B), {"call_id": B, "action": "verify", "outcome": "refused"}, pin("not-a-call-id"), {**pin(B), "prompt_version": "v1"})) + '{"cut line')
    got = read_call_health(log, [call(A, timings=[{"first_audio_s": 1.5}, {"stt_s": [0.2]}]), call(B, DAY + 86400), call(C, DAY + 2 * 86400)])["items"]
    assert [i["call_id"] for i in got] == [C, B, A]  # newest first
    a = got[2]
    assert (a["day"], a["agent"], a["version"], a["refused"], a["handoffs"], a["guard_flags"]) == ("2025-12-01", "lost_card", "v002", 1, 1, 1)  # the last pin wins
    assert [t["first_audio_s"] for t in a["turns"]] == [1.5, None]
    assert (got[1]["agent"], got[1]["version"], got[1]["refused"]) == ("lost_card", "v001", 1)  # an unpinned refusal still counts
    assert (got[0]["agent"], got[0]["refused"], got[0]["turns"]) == (None, 0, [])  # no audit row at all
    assert "cust_48213" not in json.dumps(got) and "4929" not in json.dumps(got) and "secret" not in json.dumps(got)


def test_missing_file_is_all_unattributed(tmp_path):
    (i,) = read_call_health(tmp_path / "none", [call(A)])["items"]
    assert (i["agent"], i["version"], i["refused"]) == (None, None, 0)

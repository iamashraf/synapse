"""Completeness: one voice call, and one chat that becomes a call, driven through call-state with fakes (no containers, no
model). Their story must have a record for every stage from the ring to the post-call memory write, every call-state
record joined to the call's trace, and nothing that is not about this call. A stage with no record fails the test."""
import json

import pytest
from fastapi.testclient import TestClient

from synapse.callstate import story
from synapse.callstate.app import create_app
from synapse.workers.common import audit_rows

ORIGIN = "http://127.0.0.1:8800"
TIMINGS = {"stt_s": [0.3], "llm_ttft_s": [0.5], "tts_ttfb_s": [0.1], "input_tokens": 800, "cache_read_tokens": 0,
           "cache_creation_tokens": 0, "output_tokens": 120, "model": "claude-x", "tools": [{"name": "get_balance", "s": 0.2}],
           "memory_reads": {"fact": 2}}


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass

    def set_room_metadata(self, room, metadata):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch, mem):
    staff = tmp_path / "staff"  # mounts the staff and escalation routes
    staff.write_text("stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE\n")
    staff.chmod(0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(staff))
    monkeypatch.setenv("ESCALATION_HUMANS", "1")
    monkeypatch.setenv("TOOLS_AUDIT_JSONL", "1")
    monkeypatch.setenv("TOOLS_AUDIT_FILE", str(tmp_path / "worker.jsonl"))
    app = create_app(dispatcher=Dispatcher(), audit_path=str(tmp_path / "audit.jsonl"), dispatch_sleep=lambda s: None,
                     tracer_provider=mem[0])
    return app, TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}), tmp_path


def drive(app, c, tmp_path, channel="voice", escalate=False) -> str:
    """What the caller's page, the agent worker and the bank do on one call, through call-state's own routes."""
    call = c.post("/calls", json={"channel": channel}).json()
    cid, keypad = call["call_id"], {"X-Keypad-Token": call["keypad_token"]}
    wk = {"Authorization": f"Bearer {app.state.calls[cid]['worker_token']}", "X-Caller-Sid": "PA_first"}

    def line(who, seq, text, **kw):
        assert c.post(f"/calls/{cid}/transcript", json={"who": who, "text": text, "seq": seq, **kw}, headers=wk).status_code == 204

    assert c.post(f"/calls/{cid}/caller_joined", json={"sid": "PA_first"}, headers=wk).status_code == 200
    first = "chat" if channel == "chat" else None
    line("caller", 0, "hi, my card is lost", channel=first)
    assert c.post(f"/calls/{cid}/verify", json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"}, headers=keypad).status_code == 200
    if channel == "chat":
        assert c.post(f"/calls/{cid}/voice-leg", headers=keypad).status_code == 200
    assert c.post(f"/calls/{cid}/handoff", json={"to": "lost_card"}, headers=wk).status_code == 200
    assert c.post(f"/calls/{cid}/joined", json={"agent": "lost_card"}, headers=wk).status_code == 200
    assert c.post(f"/calls/{cid}/action/get_balance", json={}, headers=wk).status_code == 200
    if escalate:  # the caller asks for a person: the queue offers the call to the one ready person, who declines it
        staff = {"X-Staff-Token": "stAffT0kenZ9xQ2mLpV7sWd4Yc8Zr1AbCdE", "X-Staff-Id": "agent-0001"}
        assert c.put("/staff/presence", json={"state": "ready", "display_name": "Ann"}, headers=staff).status_code == 200
        eid = c.post(f"/calls/{cid}/escalate", json={"trigger": "caller_request", "reason": "asked_for_person"}, headers=wk).json()["eid"]
        app.state.escalation.tick()
        assert c.post(f"/staff/escalations/{eid}/decline", headers=staff).status_code == 200
    line("agent", 1, "Your balance is ready.", timings=TIMINGS, channel="voice" if channel == "chat" else None)
    assert c.post(f"/calls/{cid}/end", headers=keypad).status_code == 200
    assert c.post(f"/calls/{cid}/closed", headers=wk).status_code == 200
    audit_rows(cid, "", [("memory.save", "success", "memory_transcript")])  # the worker's hang-up write (save_call_memory)
    return cid


def told(tmp_path, cid, extra=()):
    call, entries = story.read(cid, str(tmp_path / "audit.jsonl"), [tmp_path / "worker.jsonl"])
    stages = story.STAGES + tuple(extra)
    return call, entries, story.gaps(entries, call["trace_id"], stages)


def test_a_voice_call_has_every_stage_joined_by_its_id_and_trace(world):
    app, c, tmp_path = world
    other = drive(app, c, tmp_path)  # a second call in the same files: none of its rows may join the first's story
    cid = drive(app, c, tmp_path)
    call, entries, missing = told(tmp_path, cid)
    assert missing == [], missing
    assert len(call["trace_id"]) == 32
    assert other not in json.dumps(entries) and "C1001" not in json.dumps(entries)  # ids and customer data stay out
    answer = next(e for e in entries if e["what"] == "line.agent")
    assert "model claude-x" in answer["detail"] and "800 in, 120 out" in answer["detail"] and "tool get_balance" in answer["detail"]
    assert "Your balance" not in json.dumps(entries)  # the words never


def test_a_chat_that_becomes_a_call_is_one_story_under_one_id(world):
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path, channel="chat")
    _, entries, missing = told(tmp_path, cid, story.CHAT_TO_VOICE)
    assert missing == [], missing
    order = [e["what"] for e in entries]
    assert order.index("call.started") < order.index("voice_leg") < order.index("call.ended")


def test_a_missing_stage_or_an_unjoined_record_is_reported(world):
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path)
    _, entries, _ = told(tmp_path, cid)
    without = [e for e in entries if e["what"] not in ("handoff", "memory.save")]
    assert story.gaps(without, "t" * 32) == ["routing: hand-off decided", "post-call memory write"]
    entries[0]["traced"] = False
    assert story.gaps(entries, "t" * 32)[-1].startswith("trace id on ")
    assert story.gaps(entries, None)[-1].startswith("trace id on the call")


def test_the_command_prints_the_story_and_exits_one_on_a_gap(world, monkeypatch, capsys):
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path)
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    assert story.main([cid, "--worker-audit", str(tmp_path / "worker.jsonl")]) == 0
    assert "gaps: none" in capsys.readouterr().out
    (tmp_path / "empty.jsonl").write_text("")
    assert story.main([cid, "--worker-audit", str(tmp_path / "empty.jsonl"), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["gaps"] == ["post-call memory write"]
    assert story.main(["0" * 32]) == 2


def test_a_call_routed_to_the_queue_keeps_its_trace_on_the_queue_records(world):
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path, escalate=True)
    queued = (("routing: queued for a person", lambda e: e["what"] == "escalation.queued"),
              ("escalation raised", lambda e: e["what"] == "escalation.raise"),
              ("offered to a person", lambda e: e["what"] == "escalation.offered"),
              ("the person declined", lambda e: e["what"] == "staff.escalation_decline"))
    _, entries, missing = told(tmp_path, cid, queued)
    assert missing == [], missing


def test_every_call_is_traced_even_under_an_unsampled_parent(monkeypatch):
    """100% sampling for the Langfuse provider: an incoming traceparent with the sampled flag off, or an
    OTEL_TRACES_SAMPLER in the environment, never leaves a call without a trace id."""
    from opentelemetry import context, propagate
    from synapse.tracing import make_provider
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    provider = make_provider("svc", env={"LANGFUSE_HOST": "http://127.0.0.1:1", "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"})
    token = context.attach(propagate.extract({"traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-00"}))
    try:
        with provider.get_tracer("t").start_as_current_span("callstate POST /calls") as span:
            assert span.get_span_context().trace_flags.sampled
    finally:
        context.detach(token)
        provider.shutdown()


def test_the_worker_rows_dump_and_read_back_through_stdin(world, monkeypatch, capsys):
    import io
    app, c, tmp_path = world
    cid = drive(app, c, tmp_path)
    monkeypatch.setenv("AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    assert story.main([cid, "--dump-worker"]) == 0
    dumped = capsys.readouterr().out
    assert json.loads(dumped.splitlines()[0])["action"] == "memory.save"
    monkeypatch.setattr("sys.stdin", io.StringIO(dumped))
    assert story.main([cid, "--worker-audit", "-"]) == 0


def test_a_transcript_that_lost_its_first_lines_says_so_in_the_story_gaps():
    lines = [{"seq": 5, "at": "2026-01-01T00:00:05Z", "who": "caller", "text": "x", "final": True, "cut": 5}]
    entries = story.from_transcript(lines)
    assert any("5 earlier lines" in g for g in story.gaps(entries, "t1", stages=()))
    assert story.gaps(story.from_transcript([{k: v for k, v in lines[0].items() if k != "cut"}]), "t1", stages=()) == []


def test_a_failed_first_post_is_not_reported_as_lines_lost_to_the_cap():
    lines = [{"seq": 1, "at": "2026-01-01T00:00:05Z", "who": "caller", "text": "x", "final": True}]  # seq 0 never reached the store
    assert story.gaps(story.from_transcript(lines), "t1", stages=()) == []


def test_a_state_db_path_with_uri_characters_opens_read_only(tmp_path, monkeypatch):
    import sqlite3
    d = tmp_path / "a#b?c"
    d.mkdir()
    db = d / "state.db"
    sqlite3.connect(db).execute("CREATE TABLE t(x)")
    monkeypatch.setenv("STATE_DB", str(db))
    monkeypatch.delenv("STORE_BACKEND", raising=False)
    conn, _ = story._connect()
    try:
        assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE u(y)")
    finally:
        conn.close()

"""R1: "forget my voice removes it and the next call asks the questions again". There is one forget (memory and voice
profile together, after a strict yes by code). The tool description names the voice phrases so the model routes them to it."""
import pytest
from fake_llm import FakeLLM, call
from fastapi.testclient import TestClient
from test_forget_me import Memory, SAVED, mem, save, sync, ask  # noqa: F401
from test_voice_callstate import ORIGIN, new_call, unit
from test_voice_callstate import staff_file  # noqa: F401
from verify_harness import verify_harness
from voiceprint_fakes import FakeEmbedder

from livekit.agents import llm
from synapse.evals.harness import tool_schemas
from synapse.workers import lines
from synapse.workers.front_door import FrontDoor

PHRASES = ["forget my voice", "delete my voiceprint", "stop recognising my voice"]


def test_forget_me_names_the_voice_in_its_description():
    d = next(t for t in tool_schemas("front_door") if t["name"] == "forget_me")["description"]
    assert "voice" in d and "forget my voice" in d


@sync
@pytest.mark.parametrize("phrase", PHRASES)
async def test_voice_scope_erases_only_the_voice_after_a_yes_and_leaves_memory(tmp_path, mem, phrase):
    h = verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="strong_verified", memory_delete=mem)
    note = llm.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    script = FakeLLM([call(phrase, "forget_me", scope="voice"), call(note.text_content, "forget_me", scope="voice")])
    r = await h.run(FrontDoor(), [ask_speech(phrase), reply("yes please")], llm=script, settle=4.0)
    said = " ".join(r.said)
    assert lines.FORGET_VOICE_READBACK in said and lines.FORGET_VOICE_OK in said and lines.FORGET_OK not in said
    assert "C1001" not in h.vp._t and h.app.state.bank.execute("SELECT COUNT(*) FROM voice_consent").fetchone()[0] == 0
    assert mem.rows()


@sync
async def test_voice_scope_without_the_yes_or_below_strong_keeps_the_voice(tmp_path, mem):
    note = llm.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    h = verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="strong_verified", memory_delete=mem)
    script = FakeLLM([call("forget my voice", "forget_me", scope="voice"), call(note.text_content, "forget_me", scope="voice")])
    await h.run(FrontDoor(), [ask_speech("forget my voice"), reply("no")], llm=script, settle=4.0)
    assert "C1001" in h.vp._t
    (tmp_path / "b").mkdir()
    h2 = verify_harness(tmp_path / "b", embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="voice_verified", memory_delete=mem)
    note2 = llm.ChatMessage(role="system", content=[lines.verification_note("voice_verified"), lines.SYSTEM_LINES_NOTE])
    r = await h2.run(FrontDoor(), [ask_speech("forget my voice")], llm=FakeLLM([call("forget my voice", "forget_me", scope="voice"), call(note2.text_content, "forget_me", scope="voice")]), settle=4.0)
    assert lines.FORGET_REFUSED in " ".join(r.said) and "C1001" in h2.vp._t


@sync
@pytest.mark.parametrize("phrase", PHRASES)
async def test_a_voice_forget_phrase_reaches_the_strict_yes_then_deletes_and_revokes(tmp_path, mem, phrase):
    h = verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="strong_verified", memory_delete=mem)
    with h.app.state.lock, h.app.state.store.tx():  # Postgres refuses a write outside a transaction (strict mode)
        h.app.state.bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES ('C1001','x',1.0)")
    note = llm.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    script = FakeLLM([call(phrase, "forget_me", scope="everything"), call(note.text_content, "forget_me", scope="everything")])
    r = await h.run(FrontDoor(), [ask_speech(phrase), reply("yes please")], llm=script, settle=4.0)
    said = " ".join(r.said)
    assert lines.FORGET_READBACK in said and lines.FORGET_OK in said
    assert "C1001" not in h.vp._t
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM voice_consent WHERE customer_id='C1001'").fetchone()[0] == 0
    nxt = new_call(type("E", (), {"c": TestClient(h.app, base_url=ORIGIN, headers={"Origin": ORIGIN}), "app": h.app})())
    r2 = nxt.c.post(f"/calls/{nxt.id}/voice/verify", json={"customer_id": "C1001", "embedding": [float(x) for x in unit(0)]}, headers=nxt.auth)
    assert r2.json()["verified"] is False


@sync
async def test_without_the_yes_nothing_is_deleted(tmp_path, mem):
    h = verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="strong_verified", memory_delete=mem)
    note = llm.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    script = FakeLLM([call("forget my voice", "forget_me", scope="everything"), call(note.text_content, "forget_me", scope="everything")])
    await h.run(FrontDoor(), [ask_speech("forget my voice"), reply("no")], llm=script, settle=4.0)
    assert "C1001" in h.vp._t


def ask_speech(text):
    from voice_session import Speech
    return Speech(text, 0.5, 2.0)


def reply(text, at=9.5):
    from voice_session import Speech
    return Speech(text, at, at + 1.5)


def held_harness(tmp_path, mem, monkeypatch):
    """A rules file that holds forget_me for a supervisor, and the desk that decides."""
    import json
    import os
    from test_callstate_staff_wiring import H, STAFF, peer_client
    f = tmp_path / "staff"
    f.write_text(STAFF + "\n")
    os.chmod(f, 0o600)
    monkeypatch.setenv("STAFF_TOKEN_FILE", str(f))
    (tmp_path / "rules.json").write_text(json.dumps({"schema": 1, "rules": [{"tool": "forget_me", "approvers": ["supervisor"]}]}))
    monkeypatch.setenv("REVIEW_RULES_FILE", str(tmp_path / "rules.json"))
    h = verify_harness(tmp_path, embedder=FakeEmbedder(unit(0)), enrolled={"C1001": unit(0)}, tier="strong_verified", memory_delete=mem)
    desk = peer_client(h.app, "console")
    desk.headers.update({**H, "X-Staff-User": "sam", "X-Staff-Role": "supervisor"})
    return h, desk


@sync
@pytest.mark.parametrize("outcome", ["approve", "reject"])
async def test_a_held_forget_runs_only_after_a_person_approves_it(tmp_path, mem, monkeypatch, outcome):
    """The caller's yes opens the review; the caller holds (ReviewHold) until the person decides; an approval runs the forget
    then, a rejection says the fixed line and deletes nothing."""
    from synapse.workers import front_door
    h, desk = held_harness(tmp_path, mem, monkeypatch)
    seen = []

    async def person_decides(client, rid, deadline_in):  # stands in for the hold's polling: the desk decides, the hold reads it
        [a] = desk.get("/staff/approvals").json()["approvals"]
        seen.append(a["payload"])
        a = desk.post(f"/staff/approvals/{rid}/claim", json={"version": a["version"]}).json()
        desk.post(f"/staff/approvals/{rid}/decide", json={"outcome": outcome, "version": a["version"]})
        return await client.review(rid)
    monkeypatch.setattr(front_door, "ReviewHold", person_decides)
    note = llm.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    script = FakeLLM([call("forget my voice", "forget_me", scope="voice"), call(note.text_content, "forget_me", scope="voice")])
    r = await h.run(FrontDoor(), [ask_speech("forget my voice"), reply("yes please")], llm=script, settle=4.0)
    said = " ".join(r.said)
    assert seen == [{"scope": "voice"}]
    if outcome == "approve":
        assert lines.FORGET_VOICE_OK in said and "C1001" not in h.vp._t
    else:
        assert lines.FORGET_VOICE_OK not in said and lines.FORGET_PARTIAL not in said and "C1001" in h.vp._t

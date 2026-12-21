"""Worker side of voice enrolment (spec C2/R1): a spoken yes, decided by code, before anything is captured; flag-gated on
the worker too; nothing about the caller's audio or words reaches a log, event, request or the audit."""
import numpy as np
import pytest
from test_verify_flow import sync
from verify_harness import Speech, tone, verify_harness
from voiceprint_fakes import FakeEmbedder, unit

from synapse.callstate.voiceprints import VoicePrints
from synapse.workers import lines
from synapse.workers.verify import ENROL_CLIPS, ENROL_MIN_SECONDS

KEY = b"k" * 32
V = unit(3) + np.float32(0.1234567) * unit(4)  # a recognisable vector: its digits must never be logged


def harness(tmp_path, *, strong=True, embedder="default"):
    path = tmp_path / "vp.bin"
    enrolled = {"C1002": unit(1), **({} if strong else {"C1001": unit(0)})}  # below strong needs a voice match to get there
    VoicePrints(enrolled).save(path, KEY)  # a store with a path rereads its file, so the file holds the same templates
    return verify_harness(tmp_path, embedder=FakeEmbedder(V) if embedder == "default" else embedder, enrolled=enrolled,
                          tier="strong_verified" if strong else "voice_verified", store=(path, KEY))


def clips(n=ENROL_CLIPS, start=14.0, gap=10.0, seconds=ENROL_MIN_SECONDS + 1):
    return [Speech("the weather is nice today", start + i * gap, start + i * gap + seconds, tone(seconds)) for i in range(n)]


def yes(at=5.0):  # within confirm.VOICE_WAIT_SECONDS of the question ending
    return Speech("yes please", at, at + 1.0)


async def go(h, speeches, settle=8.0):
    """The real path: a front door whose model calls check_verification (scripted), which makes the offer."""
    from fake_llm import FakeLLM, call, say
    from livekit.agents import llm as lk
    from seed_agents import FrontDoor
    note = lk.ChatMessage(role="system", content=[lines.verification_note("strong_verified"), lines.SYSTEM_LINES_NOTE])
    script = FakeLLM([call("hello", "check_verification"), call(note.text_content, "check_verification"), say("strong_verified", "Fine.")])
    return await h.run(FrontDoor(), [Speech("hello", 0.5, 2.0), *speeches], llm=script, settle=settle)


def enrol_rows(h):
    return [(r["action"], r["outcome"]) for r in h.audit() if r["action"].startswith(("voice_enrol", "voice_consent"))]


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")


@sync
async def test_a_spoken_yes_then_three_clips_enrols_and_is_audited(tmp_path, on):
    h = harness(tmp_path)
    r = await go(h, [yes(), *clips()])
    said = " ".join(r.said)
    assert lines.ENROL_ASK in said and lines.ENROL_SPEAK in said and lines.ENROL_OK in said
    assert h.vp.has("C1001") and ("voice_enrol_consent", "allowed") in enrol_rows(h) and ("voice_enrol", "allowed") in enrol_rows(h)
    assert all("weather" not in req for req in r.requests) and "weather" not in " ".join(map(str, r.history))


@sync
@pytest.mark.parametrize("replies,declined", [([Speech("no thanks", 9.0, 10.0)], True), ([], False)])  # no, and silence: only a no is a decline (workers-4)
async def test_no_or_silence_captures_and_stores_nothing(tmp_path, on, replies, declined):
    h = harness(tmp_path)
    r = await go(h, replies, settle=25.0)  # silence lapses after the confirmation wait
    assert lines.ENROL_ASK in " ".join(r.said) and lines.ENROL_SPEAK not in " ".join(r.said)
    assert not h.vp.has("C1001") and h.embedder.calls == 0
    assert (("voice_enrol_declined", "allowed") in enrol_rows(h)) is declined and not any(a == "voice_enrol_consent" for a, _ in enrol_rows(h))


@sync
async def test_a_decline_leaves_a_tombstone_and_a_tombstoned_caller_is_not_asked_again(tmp_path, on):
    h = harness(tmp_path)
    await go(h, [Speech("no thanks", 9.0, 10.0)])
    assert h.app.state.bank.execute("SELECT customer_id, status FROM voice_optout").fetchall() == [("C1001", "declined")]
    (tmp_path / "again").mkdir()
    h2 = harness(tmp_path / "again")
    with h2.app.state.store.tx():  # Postgres: one schema for both worlds, so h's row may be there already
        h2.app.state.bank.execute("INSERT INTO voice_optout(customer_id, status, at) VALUES ('C1001','declined',1.0) ON CONFLICT(customer_id) DO NOTHING")
    r = await go(h2, [yes()], settle=5.0)
    assert lines.ENROL_ASK not in " ".join(r.said) and enrol_rows(h2) == [] and not h2.vp.has("C1001") and h2.embedder.calls == 0


@sync
async def test_flag_off_asks_nothing(tmp_path, monkeypatch):  # the default
    monkeypatch.setenv("SYNAPSE_VOICE_ENROL", "1")
    h = harness(tmp_path)  # call-state is built with the switch on, so its record says the caller is not enrolled ...
    monkeypatch.delenv("SYNAPSE_VOICE_ENROL")  # ... and only the worker's own check keeps the question from being asked
    r = await go(h, [yes()], settle=5.0)
    assert lines.ENROL_ASK not in " ".join(r.said) and enrol_rows(h) == [] and not h.vp.has("C1001") and h.embedder.calls == 0


@sync
async def test_below_strong_is_not_asked(tmp_path, on):
    h = harness(tmp_path, strong=False)
    r = await go(h, [yes()], settle=5.0)
    assert lines.ENROL_ASK not in " ".join(r.said) and enrol_rows(h) == []


@sync
async def test_short_clips_ask_for_more_then_fail_closed_with_a_fixed_line(tmp_path, on):
    h = harness(tmp_path)
    r = await go(h, [yes(), *clips(3, seconds=1.0)])
    said = " ".join(r.said)
    assert lines.ENROL_MORE in said and lines.ENROL_FAILED in said and lines.ENROL_OK not in said
    assert not h.vp.has("C1001") and not any(a == "voice_enrol" for a, _ in enrol_rows(h))


@sync
async def test_no_embedder_means_no_question(tmp_path, on):
    h = harness(tmp_path, embedder=None)
    r = await go(h, [yes()], settle=5.0)
    assert lines.ENROL_ASK not in " ".join(r.said) and not h.vp.has("C1001")


@sync
async def test_nothing_of_the_audio_or_the_vector_is_logged_or_in_the_audit(tmp_path, on):
    from synapse.demo_secrets import scan
    import re
    h = harness(tmp_path)
    r = await go(h, [yes(), *clips()])
    assert h.vp.has("C1001")
    pats = [re.compile(re.escape(repr(float(np.float32(0.1234567)))[:8]))]
    assert scan({**r.blobs(), "audit": "\n".join(map(str, h.audit()))}, pats) == {}

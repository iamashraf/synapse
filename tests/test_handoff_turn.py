"""The hand-off turn as the caller hears it, with first-clause release on (audio > 0): the old agent says nothing of its
own, code says one short transfer line once call-state has committed, and the new agent answers straight away. Every
refusal says one fixed line and no transfer line."""
from types import SimpleNamespace

import pytest
from fake_audio import FakeTTS
from fake_llm import Response, call, say
from session_harness import Down, harness

from synapse.evals.transfer_speech import check_no_speech_before_transfer
from synapse.workers import lines
from synapse.workers.lines import CONTINUE, GREETING, transfer_line

ANSWER = "I can help with that card."
CLAUSE = "That's a card question, so I'll pass you to our card team."


def transcript(h) -> list[dict]:
    return [{"who": "caller" if i.role == "user" else "agent", "text": i.text_content} for i in h._items()
            if i.type == "message" and i.role in ("user", "assistant") and i.text_content]


def heard_since(h, n: int) -> list[str]:
    """What code and the model said after the first `n` assistant lines."""
    return h.assistant_texts()[n:]


def test_a_clean_hand_off_is_the_transfer_line_then_the_answer(tmp_path):
    h = harness(tmp_path, verified=True, audio=0.4, responses=[call("I lost my card", "transfer", target="lost_card"),
                                                                say(CONTINUE, ANSWER)])
    h.run("I lost my card")
    assert h.assistant_texts() == [GREETING, transfer_line("lost_card"), ANSWER]
    assert transfer_line("lost_card") == "Connecting you to the cards team."
    assert check_no_speech_before_transfer(transcript(h)).passed


@pytest.mark.parametrize("said", [CLAUSE, "That's a card question. " + CLAUSE[len("That's a card question, so "):].capitalize() + " Hold on."])
def test_an_announcement_the_model_writes_before_the_transfer_is_never_heard(tmp_path, said):
    """The live front door writes it on every hand-off (n10c, n10d). Its first clause used to play and the transfer waited
    for it; now no part of the announcing sentence, or of what follows it, reaches the voice."""
    slip = Response("I lost my card", content=said, tool_calls=call("I lost my card", "transfer", target="lost_card").tool_calls)
    h = harness(tmp_path, verified=True, audio=0.4, responses=[slip, say(CONTINUE, ANSWER)])
    h.run("I lost my card")
    heard = heard_since(h, 1)
    assert heard[-2:] == [transfer_line("lost_card"), ANSWER] and not any("pass you" in t or "Hold on" in t for t in heard)
    assert [t.strip() for t in heard[:-2]] == ([] if said == CLAUSE else ["That's a card question."])  # a sentence before it is an answer
    if said == CLAUSE:
        assert check_no_speech_before_transfer(transcript(h)).passed


@pytest.mark.parametrize("path", ["hop_limit", "pending", "provider_down", "service_down"])
def test_each_refused_transfer_says_one_fixed_line_and_no_transfer_line(tmp_path, path):
    want = {"hop_limit": lines.HOP_LIMIT, "pending": lines.TRANSFER_NOT_POSSIBLE, "provider_down": lines.TRANSFER_NOT_POSSIBLE,
            "service_down": lines.TRANSFER_DID_NOT_HAPPEN}[path]
    h = harness(tmp_path, verified=True, audio=0.4, hop_limit=1,
                client=Down() if path == "service_down" else None, responses=[call("x", "transfer", target="lost_card")])
    if path == "hop_limit":
        h.app.state.calls[h.call_id]["record"].hops = 1  # the call has used its one hop
    if path == "pending":
        h.app.state.calls[h.call_id]["pending_handoff"], h.app.state.calls[h.call_id]["pending_at"] = "front_door", 1e12
    if path == "provider_down":
        h.deps.provider_report = SimpleNamespace(failed=lambda: {"voice.lost_card"})
    n = len(h.says)
    h.run("x")
    assert [s.text for s in h.says[n:]] == [want] and heard_since(h, 1) == [want]
    assert len(h.llm.requests) == 1


def test_a_transfer_refused_for_verification_says_no_fixed_line_and_the_model_explains(tmp_path):
    explain = "You need to verify first. Please use the on-screen keypad."
    h = harness(tmp_path, audio=0.4, responses=[call("x", "transfer", target="lost_card"),
                                                say(lines.verify_first("lost_card"), explain)])
    n = len(h.says)
    h.run("x")
    assert h.says[n:] == [] and heard_since(h, 1) == [explain]


@pytest.mark.parametrize("lead_in, heard", [("Okay.", ["Okay.", lines.BACK_AT_MENU]),
                                            ("", [lines.MENU_TRANSFER, "What else can I do for you?"])])
def test_the_hand_back_to_the_menu_says_one_fixed_line(tmp_path, lead_in, heard):
    """With the caller's line answered (the model's lead-in) the caller hears BACK_AT_MENU alone; with it still open
    the transfer line, then the front door answers it."""
    back = "Thanks, take me back to the menu."
    h = harness(tmp_path, verified=True, audio=0.4, engine=True, responses=[
        call("I lost my card", "transfer", target="lost_card"), say(CONTINUE, ANSWER),
        Response(back, content=lead_in, tool_calls=call(back, "transfer", target="front_door").tool_calls),
        say(CONTINUE, "What else can I do for you?")])
    h.run("I lost my card")
    n, m = len(h.says), len(h.assistant_texts())
    h.run(back)
    assert [s.text for s in h.says[n:]] == (heard[-1:] if lead_in else heard[:1])  # one fixed line either way
    assert heard_since(h, m) == heard
    assert h.record()["active"] == "front_door"


def test_with_no_lead_in_call_state_is_asked_before_any_old_agent_audio(tmp_path):
    h = harness(tmp_path, verified=True, audio=0.4, responses=[call("x", "transfer", target="lost_card"), say(CONTINUE, ANSWER)])
    log, real = h.speaker.log, h.deps.client.request_handoff

    async def logged(*a, **kw):
        log.append(("request_handoff", 0.0))
        return await real(*a, **kw)
    h.deps.client.request_handoff = logged
    start = len(log)
    loop = h.runner.get_loop()
    loop.skip = True
    try:
        h.run("x")
    finally:
        loop.skip = False
    kinds = [k for k, _ in log[start:]]
    assert kinds.index("request_handoff") < kinds.index("first_frame"), kinds  # nothing of the old agent played first
    assert kinds.count("first_frame") == 2, kinds  # the transfer line, then the answer


class LineTTS(FakeTTS):
    """`line_s` seconds of audio for the transfer line, 0.3 s for anything else."""

    def __init__(self, line_s: float) -> None:
        super().__init__(0.3)
        self.line_s = line_s

    def duration(self, text: str) -> float:
        return self.line_s if text == transfer_line("lost_card") else self.seconds


def answer_after_line(tmp_path, line_s: float, ready_s: float) -> float:
    """Seconds from the transfer line's first audio to the new agent's answer's, on the skipping clock, with every model
    reply `ready_s` after its request."""
    h = harness(tmp_path, verified=True, audio=0.3, tts=LineTTS(line_s),
                responses=[call("x", "transfer", target="lost_card"), say(CONTINUE, ANSWER)])
    h.fake.ttft = ready_s
    loop = h.runner.get_loop()

    class LoopLog(list):  # the speaker stamps time.monotonic(); the skipping clock is the loop's
        def append(self, event):
            super().append((event[0], loop.time()))
    h.speaker.log = LoopLog()
    loop.skip = True
    try:
        h.run("x")
    finally:
        loop.skip = False
    assert heard_since(h, 1) == [transfer_line("lost_card"), ANSWER]
    line, answer = [t for k, t in h.speaker.log if k == "first_frame"]
    return answer - line


@pytest.mark.parametrize("line_s, ready_s, want", [(1.2, 0.5, 1.2), (3.3, 0.5, 3.3), (1.2, 2.5, 2.5)])
def test_the_new_agents_answer_starts_at_the_later_of_the_line_end_and_the_answer_being_ready(tmp_path, line_s, ready_s, want):
    assert answer_after_line(tmp_path, line_s, ready_s) == pytest.approx(want, abs=0.15)


def test_a_short_line_starts_the_answer_at_least_one_and_a_half_seconds_sooner_than_the_old_one(tmp_path):
    """The old menu recital was 3.3 s of audio; the answer, ready in about 1 s, waited behind it (2026-12-18 step back)."""
    old, new = answer_after_line(tmp_path / "old", 3.3, 1.0), answer_after_line(tmp_path / "new", 1.2, 1.0)
    assert old - new >= 1.5, (old, new)

"""Our code's own time on a caller turn. The session harness (tests/session_harness.py) runs real agents with a fake model,
bank, knowledge service and voice, each answering after a fixed delay; what a turn takes beyond those delays is our code:
hooks, guard, checks, clause release, tool plumbing, hand-off. Measured from the caller's final text (where speech-to-text
ends) to the answer's first text sent to the voice and its first audio frame, per turn class, with the loop's longest stall.

Bounds are relative to the fakes' delays and taken on medians over repeats: our part of a turn, and the loop's longest
stall, stay under three quarters of the shortest fake delay. One more serial call to a fake, an extra await on the model
or a long blocking call on the loop fails; a loaded machine does not (a hand-off's own time is about half the bound).
Marked `timing`: run with `-m timing`.
SYNAPSE_PERF_OUT=<file> writes the run's metrics as JSON."""
import asyncio
import gc
import json
import os
import statistics
import sys
import time

import httpx
import pytest
from fake_audio import FakeTTS
from fake_llm import FakeLLM, Response, call, say
from session_harness import harness, lost_card_harness
from test_knowledge_agents import Q, SWIFT, FakeKnowledge, kharness

from synapse.workers.knowledge_client import KnowledgeClient
from synapse.workers.lines import CONTINUE

pytestmark = [pytest.mark.timing, pytest.mark.slow]

# seconds each fake takes: model first token, voice first byte, bank tool, call record read, knowledge search
TTFT, TTFB, TOOL, RECORD, SEARCH = 0.3, 0.2, 0.3, 0.2, 0.3
BUDGET = 0.75 * min(TTFT, TTFB, TOOL, RECORD, SEARCH)  # under one more serial fake call, over a loaded machine's noise
AUDIO = 0.05  # seconds of fake speech per synthesis
REPEATS, WARM = 12, 2
REPLY = "Your card is on its way, and it should reach you by Friday."
SLOW = {"get_record": RECORD, "list_cards": TOOL, "get_balance": TOOL}  # call-state client methods and their delay
# A hand-off, between the front door's tool call and lost_card's first request: one record read before request_handoff
# (the tier check and the fields share it; the allow carries the record, so none before mark_joined), one at the new
# agent's enter, then its cards lookup (cards_facts, awaited). One more serial read on this path fails the budget.
HANDOFF_PATH = 2 * RECORD + TOOL
# fake delays a turn's stages wait for: before the first model request, between the requests, and up to the answer's text.
# A knowledge turn's search runs beside its record read.
BEFORE_REQUEST = {"no_tool": RECORD, "tool": RECORD, "knowledge": max(RECORD, SEARCH), "handoff": RECORD}
BETWEEN = {"tool": TOOL, "handoff": HANDOFF_PATH}
CRITICAL = {c: BEFORE_REQUEST[c] + TTFT + (BETWEEN[c] + TTFT if c in BETWEEN else 0) for c in BEFORE_REQUEST}
METRICS: dict = {"unit": "ms of our own time: wall time less the fakes' delays on the path", "budget_ms": BUDGET * 1000,
                 "injected_s": {"ttft": TTFT, "tts_ttfb": TTFB, "tool": TOOL, "record": RECORD, "search": SEARCH}, "classes": {}}


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SPEECH_FILLER_DELAY", "3.0")  # a filler would be a slow turn's first speech; it is not under test here
    for name in ("MAX_CALLS_PER_CLIENT", "CALL_RATE_LIMIT", "MAX_CONCURRENT_CALLS"):  # a call per repeat, from one test client
        monkeypatch.setenv(name, "100")


@pytest.fixture(scope="module", autouse=True)
def _write_metrics():
    yield
    if out := os.environ.get("SYNAPSE_PERF_OUT"):
        with open(out, "w") as f:
            json.dump(METRICS, f, indent=1)


class Scripted(FakeLLM):
    """Answers a text the same way on every turn (FakeLLM answers each scripted response once); a tool's output gets `after`."""

    def __init__(self, script: dict[str, Response], after: Response | None = None, ttft: float = TTFT):
        super().__init__(ttft=ttft)
        self.script, self.after = script, after

    def next_response(self, key):
        return self.script.get(key, self.after)


class SlowKnowledge(FakeKnowledge):
    def client(self, call_id, agent):
        async def handle(request):
            if request.url.path != "/answers":  # the answer record is posted off the turn
                await asyncio.sleep(SEARCH)
            return self.handle(request)
        return KnowledgeClient(call_id, "tok", agent=agent, base_url="http://k", transport=httpx.MockTransport(handle))


def voice():
    return FakeTTS(AUDIO, ttfb=TTFB)


async def _probe(stalls: list[float], period: float = 0.005):
    """The loop's lateness: how much later than asked each short sleep woke."""
    while True:
        t = time.perf_counter()
        await asyncio.sleep(period)
        stalls.append(time.perf_counter() - t - period)


def timed_turn(h, text: str, answer: str) -> dict:
    """One caller turn: when each stage was reached, in seconds from the caller's final text. `answer` is how the model's
    reply starts: a fixed line said before it (an acknowledgement, the transfer line) is not the answer."""
    stalls: list[float] = []

    async def go():
        probe = asyncio.create_task(_probe(stalls))
        await asyncio.sleep(0)  # the probe is asleep before the turn starts, so a block in the first hook makes it late
        try:
            return await turn_stamps(h, text, answer)
        finally:
            probe.cancel()
    return {**h.runner.run(go()), "loop_stall_max": max(stalls, default=0.0)}


async def turn_stamps(h, text: str, answer: str) -> dict:
    """`timed_turn` on the harness's loop, without the stall probe: a load test runs many of these at once."""
    sent, frames, requests = len(h.tts.requests), len(h.speaker.log), len(h.fake.request_times)
    t0 = time.monotonic()
    await h.turn(text)
    heard = next(t for x, t in zip(h.tts.requests[sent:], h.tts.request_times[sent:]) if x.startswith(answer))
    return {"requests": [t - t0 for t in h.fake.request_times[requests:]], "tts_text": heard - t0,
            "first_frame": next(t for k, t in h.speaker.log[frames:] if k == "first_frame" and t > heard) - t0}


def summary(values: list[float]) -> dict:
    s = sorted(values)
    return {"p50_ms": round(statistics.median(s) * 1000, 1), "p90_ms": round(s[min(len(s) - 1, int(0.9 * len(s)))] * 1000, 1),
            "max_ms": round(s[-1] * 1000, 1), "n": len(s)}


def stages(cls: str, turns: list[dict]) -> dict[str, float]:
    """Our own time per stage, its wall time less the fakes' delays inside it; recorded in METRICS, medians returned."""
    out = {
        "to_first_request": [t["requests"][0] - BEFORE_REQUEST[cls] for t in turns],  # turn hooks, guard, record read, prefetch
        "first_token_to_tts_text": [t["tts_text"] - t["requests"][-1] - TTFT for t in turns],  # output checks, clause release
        "tts_text_to_first_frame": [t["first_frame"] - t["tts_text"] - TTFB for t in turns],  # tts_node, voice, audio out
        "end_to_end_tts_text": [t["tts_text"] - CRITICAL[cls] for t in turns],
        "end_to_end_first_frame": [t["first_frame"] - CRITICAL[cls] - TTFB for t in turns],
        "loop_stall_max": [t["loop_stall_max"] for t in turns],
    }
    if cls in BETWEEN:  # tool call to the next request: tool plumbing, or the hand-off and the new agent's enter
        out["between_requests"] = [t["requests"][1] - t["requests"][0] - TTFT - BETWEEN[cls] for t in turns]
    METRICS["classes"][cls] = {"critical_path_injected_s": round(CRITICAL[cls], 3), "model_requests": len(turns[0]["requests"]),
                               "stages": {k: summary(v) for k, v in out.items()}}
    return {k: statistics.median(v) for k, v in out.items()}


def no_tool(tmp_path):
    h = lost_card_harness(tmp_path, llm=Scripted({"hello": say("hello", REPLY)}), tts=voice(), delay=SLOW)
    for _ in range(WARM):  # the first verified turn starts the background cards lookup; caches fill
        h.run("hello")
    return [timed_turn(h, "hello", "Your card") for _ in range(REPEATS)]


def tool(tmp_path):
    """Two read tools taken in turn: one tool called four times in a row with the same arguments hands the call to a person."""
    llm = Scripted({"my cards": call("my cards", "list_cards"), "my balance": call("my balance", "check_balance")}, after=say("", REPLY))
    h = lost_card_harness(tmp_path, llm=llm, tts=voice(), delay=SLOW)
    h.run("my cards")
    h.run("my balance")
    return [timed_turn(h, text, "Your card") for text in ["my cards", "my balance"] * (REPEATS // 2)]


def one_turn_calls(tmp_path, make, text: str, answer: str) -> list[dict]:
    """The first turn of a fresh call, once to warm and REPEATS times measured."""
    def one(i):
        (tmp_path / i).mkdir()
        h = make(tmp_path / i)
        try:
            return timed_turn(h, text, answer)
        finally:
            h.close()
    one("warm")
    return [one(str(i)) for i in range(REPEATS)]


def knowledge(tmp_path):
    """A call per repeat: a question asked again in one call is answered from what the call was already shown."""
    return one_turn_calls(tmp_path, lambda p: kharness(p, knowledge=SlowKnowledge({Q: SWIFT}), tts=voice(), delay=SLOW,
                                                      llm=Scripted({Q: say(Q, "A SWIFT payment costs £15 [1].")})), Q, "A SWIFT")


def handoff(tmp_path):
    """The front door hands the caller to lost_card, whose model answers. One hand-off per call: a call per repeat."""
    llm = {"I lost my card": call("I lost my card", "transfer", target="lost_card"), CONTINUE: say(CONTINUE, REPLY)}
    return one_turn_calls(tmp_path, lambda p: harness(p, verified=True, llm=Scripted(llm), tts=voice(), delay=SLOW),
                          "I lost my card", "Your card")


@pytest.mark.parametrize("make", [no_tool, tool, knowledge, handoff], ids=lambda f: f.__name__)
def test_our_time_on_a_turn_stays_under_the_shortest_fake_delay(tmp_path, make):
    turns = make(tmp_path)
    assert len({len(t["requests"]) for t in turns}) == 1, "every repeat makes the same model requests"
    got = stages(make.__name__, turns)
    over = {k: round(v * 1000, 1) for k, v in got.items() if v > BUDGET}
    assert not over, f"{make.__name__}: median ms over the {BUDGET * 1000:.0f} ms budget: {over}"


def test_an_announced_hand_off_waits_for_no_old_agent_speech(tmp_path):
    """The hand-off as the live front door makes it (load runs n10c and n10d): the model writes an announcement before the
    transfer call. No part of it goes to the voice, so the new agent's request comes as soon as in a clean hand-off. A
    head of it played would hold the transfer for the speech (PLAYED), far over the budget."""
    PLAYED = 0.6  # seconds a synthesis plays: longer than the hand-off's own reads, so no read hides a wait for it
    said = "That's a card question, so I'll pass you to our card team."
    first = Response("I lost my card", content=said, tool_calls=call("I lost my card", "transfer", target="lost_card").tool_calls)
    turns = one_turn_calls(tmp_path, lambda p: harness(
        p, verified=True, llm=Scripted({"I lost my card": first, CONTINUE: say(CONTINUE, REPLY)}),
        tts=FakeTTS(PLAYED, ttfb=TTFB), delay=SLOW), "I lost my card", "Your card")
    assert {len(t["requests"]) for t in turns} == {2}
    between = [t["requests"][1] - t["requests"][0] - TTFT - HANDOFF_PATH for t in turns]
    METRICS["classes"]["handoff_announced"] = {"stages": {"between_requests": summary(between)}}
    assert statistics.median(between) < BUDGET, summary(between)


def test_fifty_turns_leave_no_tasks_or_memory_behind_and_gc_pauses_stay_short(tmp_path):
    """After prewarm's gc.freeze (common.prewarm) a full collection passes over only what the call made. Fifty turns on
    one call with no fake delays: the loop's task count stays flat, allocated blocks grow by about a history's worth a
    turn, and neither the call's own collections nor a full one after it pause the loop past the budget."""
    llm = Scripted({"hello": say("hello", REPLY), "my cards": call("my cards", "list_cards"),
                    "my balance": call("my balance", "check_balance")}, after=say("", REPLY), ttft=0)
    h = lost_card_harness(tmp_path, llm=llm, tts=FakeTTS(AUDIO))
    texts = ["hello", "my cards", "hello", "my balance"]
    tasks, blocks, pauses, started = [], [], [], {}

    def timer(phase, info):
        if phase == "start":
            started["t"] = time.perf_counter()
        elif "t" in started:
            pauses.append((info["generation"], time.perf_counter() - started.pop("t")))

    def turns(n):
        for i in range(n):
            h.run(texts[i % 4])
            h.settle()

    def count():
        gc.collect()
        tasks.append(len(asyncio.all_tasks(h.runner.get_loop())))
        blocks.append(sys.getallocatedblocks())

    def full_pass() -> float:
        t = time.perf_counter()
        gc.collect()
        return time.perf_counter() - t
    turns(8)  # warm: caches fill, the cards lookup is done
    gc.collect()
    gc.freeze()  # as prewarm does; tests/conftest.py unfreezes after the test
    turns(10)
    count()
    gc.callbacks.append(timer)  # only the call's own collections are timed, not count()'s
    try:
        turns(40)
    finally:
        gc.callbacks.remove(timer)
    count()
    frozen = full_pass()
    gc.unfreeze()
    unfrozen = full_pass()  # for scale: the test process's whole heap, which a worker without the freeze would pass over
    per_turn = (blocks[1] - blocks[0]) / 40
    METRICS["fifty_turns"] = {"tasks_at_turn_10_and_50": tasks, "allocated_blocks_per_turn": round(per_turn),
                              "gc_pause_in_turns": summary([s for _, s in pauses]) if pauses else None,
                              "gc_full_in_turns": sum(g == 2 for g, _ in pauses),
                              "gc_full_pass_ms": {"frozen": round(frozen * 1000, 1), "unfrozen": round(unfrozen * 1000, 1)}}
    assert tasks[1] <= tasks[0], f"tasks left behind: {tasks}"
    assert per_turn < 1500, f"{per_turn:.0f} blocks a turn"
    assert max([frozen, *(s for _, s in pauses)]) < BUDGET, METRICS["fifty_turns"]

import asyncio
from types import SimpleNamespace

import pytest

from livekit.agents import StopResponse
from livekit.agents.llm.utils import build_legacy_openai_schema
from synapse.workers.escalation_lines import UNAVAILABLE, escalation_line
from synapse.workers.human import make_request_human_tool


class Client:
    def __init__(self, answer=None, boom=False):
        self.answer, self.boom, self.calls = answer, boom, []

    async def escalate(self, trigger, reason, attachment=None):
        self.calls.append((trigger, reason))
        if self.boom:
            raise RuntimeError("down")
        return self.answer


class Agent:
    def __init__(self, claim=None):
        self._claim = claim

    def _claim_turn(self, kind):
        if self._claim not in (None, kind):
            return False
        self._claim = kind
        return True


def setup(answer=None, boom=False, claim=None):
    said, seen = [], []
    deps = SimpleNamespace(client=Client(answer, boom), mode="active", pump=SimpleNamespace(consumed=seen.append, after=0, mode="active"))
    session = SimpleNamespace(say=said.append, current_agent=Agent(claim))
    return SimpleNamespace(userdata=deps, session=session), deps, said, seen


def run(ctx, reason="asked_for_person"):
    return asyncio.run(make_request_human_tool()(ctx, reason=reason))


def test_description_names_person_human_manager():
    d = make_request_human_tool().info.description.lower()
    assert "person" in d and "human" in d and "manager" in d


def test_only_the_three_reasons_and_no_queue_or_trigger():
    p = build_legacy_openai_schema(make_request_human_tool())["function"]["parameters"]
    assert list(p["properties"]) == ["reason"]
    assert p["properties"]["reason"]["enum"] == ["asked_for_person", "complaint", "cannot_help"]


def test_queued_answer_speaks_queued_sets_waiting_stops():
    ctx, deps, said, seen = setup({"state": "queued", "mode": "waiting", "directives": [{"seq": 3, "key": "queued"}]})
    with pytest.raises(StopResponse):
        run(ctx, "complaint")
    assert deps.client.calls == [("caller_request", "complaint")]
    assert said == [escalation_line("queued")] and deps.mode == "waiting" and seen == [3]


def test_unstaffed_answer_speaks_nobody_keeps_active_stops():
    ctx, deps, said, _ = setup({"state": "closed", "mode": "active", "directives": [{"seq": 1, "key": "nobody"}]})
    with pytest.raises(StopResponse):
        run(ctx)
    assert said == [escalation_line("nobody")] and deps.mode == "active"


def test_failed_call_speaks_transfer_not_possible_and_stops():
    ctx, deps, said, _ = setup(boom=True)
    with pytest.raises(StopResponse):
        run(ctx)
    assert said == [UNAVAILABLE] and deps.mode == "active"


def test_not_in_one_turn_with_transfer():
    for held in ("transfer", "human"):
        ctx, deps, said, _ = setup({"mode": "waiting", "directives": []}, claim=held)
        with pytest.raises(StopResponse):
            run(ctx)
        assert deps.client.calls == [] and deps.mode == "active"
    ctx, *_ = setup({"mode": "waiting", "directives": []})
    with pytest.raises(StopResponse):
        run(ctx)
    assert ctx.session.current_agent._claim_turn("transfer") is False


def test_a_persons_voice_becomes_final_lines_only_and_every_stream_closes(monkeypatch):
    from livekit.agents import stt as stt_lib
    from synapse.workers import human
    pushed, closed = [], []

    class Heard:
        def __init__(self):
            self.events = [stt_lib.SpeechEvent(stt_lib.SpeechEventType.START_OF_SPEECH),
                           stt_lib.SpeechEvent(stt_lib.SpeechEventType.INTERIM_TRANSCRIPT, alternatives=[stt_lib.SpeechData("en", "half")]),
                           stt_lib.SpeechEvent(stt_lib.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt_lib.SpeechData("en", " hello, I can help ")]),
                           stt_lib.SpeechEvent(stt_lib.SpeechEventType.FINAL_TRANSCRIPT, alternatives=[stt_lib.SpeechData("en", "  ")])]
        def push_frame(self, f): pushed.append(f)
        def end_input(self): pass
        def __aiter__(self): return self
        async def __anext__(self):
            await asyncio.sleep(0)
            if not self.events:
                raise StopAsyncIteration
            return self.events.pop(0)
        async def aclose(self): closed.append("stt")

    class Audio:
        def __init__(self, track): self.frames = [SimpleNamespace(frame="f1")]
        def __aiter__(self): return self
        async def __anext__(self):
            if not self.frames:
                raise StopAsyncIteration
            return self.frames.pop(0)
        async def aclose(self): closed.append("audio")

    monkeypatch.setattr(human.stt_lib, "StreamAdapter", lambda stt, vad: SimpleNamespace(stream=Heard))
    said = []
    asyncio.run(human.hear_person("track", "stt", "vad", said.append, stream_of=Audio))
    assert said == ["hello, I can help"] and pushed == ["f1"] and sorted(closed) == ["audio", "stt"]

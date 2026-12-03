"""Evidence for the backchannel decision (spec 2026-12-02-turn-detection-demo.md G3), on livekit-agents 1.8.11 with the
production turn handling and a batch speech-to-text like production's Whisper (no interim text).

A caller's "mm-hm" over a reply pauses the reply's audio on VAD (agent_activity.py:2515-2530, 2422-2433). Its final
transcript then interrupts the paused reply (2631-2633, 5191-5197). An `Agent.stt_node` (voice/agent.py:374) that
blanks that final skips the transcript hook (audio_recognition.py:1283-1284) and the turn commit (1841-1843), so the
false-interruption timer resumes the reply (2503-2504, 5104-5166). The audio still stops while the timer runs.
No production agent has this filter: these tests prove the hook, they do not ship it."""
import re

import httpx
import virtual_clock
from fake_llm import FakeLLM, say
from voice_session import Speech, run_voice_session

from livekit.agents import Agent, stt

BACKCHANNEL = re.compile(r"(mm+[- ]?hm+|uh[- ]?huh)[.!]?", re.I)
ASK, REPLY = "tell me about loans", "Loans work like this, and there is a lot to say about them."


class Filtered(Agent):
    def stt_node(self, audio, model_settings):
        async def blank():
            async for ev in Agent.default.stt_node(self, audio, model_settings):
                if isinstance(ev, stt.SpeechEvent) and ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT \
                        and BACKCHANNEL.fullmatch(ev.alternatives[0].text.strip()):
                    ev.alternatives[0].text = ""
                yield ev
        return blank()


def batch_stt(texts):
    """openai.STT is not streaming: the default stt_node wraps it in a StreamAdapter, one request per VAD segment."""
    from livekit.plugins import openai
    from openai import AsyncOpenAI
    left = list(texts)

    def handler(request):
        return httpx.Response(200, json={"text": left.pop(0) if left else ""})
    client = AsyncOpenAI(api_key="local", base_url="http://stt.invalid/v1",
                         http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return openai.STT(client=client, model="m", language="en")


def run(agent):
    # the reply's 5 s of audio starts about 3.3 s in (silent input scores under the threshold: the 2.5 s max delay)
    return virtual_clock.run(run_voice_session(agent, [Speech(ASK, 0.2, 0.8), Speech("mm-hm", 5.0, 5.4)],
                                               llm=FakeLLM([say(ASK, REPLY)]), settle=8.0, tts_seconds=5.0,
                                               can_pause=True, stt=batch_stt([ASK, "mm-hm"])))


def replies(r):
    return [e for e in r.events if "role='assistant'" in e]


def test_today_a_backchannel_cuts_the_reply():
    r = run(Agent(instructions="x"))
    assert "interrupted=True" in replies(r)[0]


def test_a_blanked_backchannel_resumes_the_reply_and_never_reaches_the_history():
    r = run(Filtered(instructions="x"))
    assert any("agent_false_interruption" in e and "resumed=True" in e for e in r.events)
    assert [("interrupted=False" in e) for e in replies(r)] == [True]
    assert "mm-hm" not in r.history

"""Task 7a item 3: constant lines are synthesised once and replayed; everything else is synthesised live."""
import io
import logging
import wave

import httpx
import openai
import pytest
from fake_llm import say
from session_harness import harness

from synapse import specialists
from synapse.workers import fixed_audio, lines


def wav(seconds: float = 0.2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(b"\x00\x00" * int(24000 * seconds))
    return buf.getvalue()


class Service:
    """A text-to-speech service that counts what it is asked for."""

    def __init__(self, body: bytes | None = None, fail: bool = False):
        self.asked, self.body, self.fail = [], body or wav(), fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("down")
        import json
        self.asked.append(json.loads(request.content)["input"])
        return httpx.Response(200, content=self.body, headers={"content-type": "audio/wav"})

    @property
    def transport(self):
        return httpx.MockTransport(self)

    def client(self) -> openai.AsyncClient:
        return openai.AsyncClient(api_key="local", base_url="http://tts/v1", max_retries=0,
                                  http_client=httpx.AsyncClient(transport=self.transport))


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv(fixed_audio.DIR_SETTING, str(tmp_path / "fixed"))
    fixed_audio._memory.clear()
    yield
    fixed_audio._memory.clear()


async def spoken(tts, text: str) -> None:
    async with tts.synthesize(text) as stream:
        async for _ in stream:
            pass


def test_every_constant_line_is_in_the_fixed_set_and_the_read_back_is_not():
    constants = {v for k, v in vars(lines).items() if k.isupper() and not k.startswith("_") and isinstance(v, str)} - {lines.CONTINUE, lines.SYSTEM_LINES_NOTE}
    constants |= set(lines.FILLER)
    assert constants <= set(lines.fixed_lines())
    assert {lines.transfer_line(t) for t in [specialists.FRONT_DOOR, *specialists.names()]} <= set(lines.fixed_lines())
    assert lines.readback("debit", "1111") not in lines.fixed_lines()
    assert not {lines.readback("debit", "1111")} & set(fixed_audio.sentences())


def test_the_fixed_set_is_small_and_the_cache_never_holds_more(tmp_path):
    assert 0 < len(fixed_audio.fixed_keys()) <= 40
    service = Service()
    assert fixed_audio.warm("http://tts/v1", transport=service.transport) == len(fixed_audio.fixed_keys())
    assert len(list((tmp_path / "fixed").glob("*.wav"))) == len(fixed_audio.fixed_keys())
    for k in fixed_audio.fixed_keys():
        assert fixed_audio.lookup(k) is not None
    assert len(fixed_audio._memory) == len(fixed_audio.fixed_keys())
    assert fixed_audio.lookup("not a fixed key") is None and len(fixed_audio._memory) == len(fixed_audio.fixed_keys())


def test_warm_up_asks_once_per_sentence_and_not_again(tmp_path):
    service = Service()
    n = fixed_audio.warm("http://tts/v1", transport=service.transport)
    assert n == len(service.asked) == len(set(service.asked))
    assert fixed_audio.warm("http://tts/v1", transport=service.transport) == 0 and len(service.asked) == n


def test_warm_up_with_the_service_down_logs_once_and_does_not_raise(caplog):
    with caplog.at_level(logging.WARNING):
        assert fixed_audio.warm("http://tts/v1", transport=Service(fail=True).transport) == 0
    assert [r.getMessage() for r in caplog.records].count(caplog.records[0].getMessage()) == 1 and len(caplog.records) == 1
    assert "ConnectError" in caplog.records[0].getMessage() and "live" in caplog.records[0].getMessage()


def test_a_fixed_sentence_costs_no_service_request_the_second_time_or_the_first_when_warmed(tmp_path):
    import asyncio
    fixed_audio.warm("http://tts/v1", transport=Service().transport)
    live = Service()
    tts = fixed_audio.cached_tts(client=live.client())
    first = fixed_audio.sentences()[0]

    async def go():
        await spoken(tts, first)
        await spoken(tts, first)
        await spoken(tts, "What a strange sentence to speak about the weather.")
    asyncio.run(go())
    assert live.asked == ["What a strange sentence to speak about the weather."]  # the fixed one came from the cache twice


def test_a_line_not_in_the_fixed_set_is_synthesised_every_time_and_never_stored():
    import asyncio
    live = Service()
    tts = fixed_audio.cached_tts(client=live.client())
    text = lines.readback("debit", "1111")

    async def go():
        await spoken(tts, text)
        await spoken(tts, text)
    asyncio.run(go())
    assert live.asked == [text, text] and fixed_audio._memory == {}


def test_without_a_warm_up_directory_or_before_it_ran_every_line_is_synthesised_live(monkeypatch):
    import asyncio
    monkeypatch.delenv(fixed_audio.DIR_SETTING)
    live = Service()
    tts = fixed_audio.cached_tts(client=live.client())
    first = fixed_audio.sentences()[0]
    asyncio.run(spoken(tts, first))
    asyncio.run(spoken(tts, first))
    assert live.asked == [first, first]


def test_a_cached_file_that_is_not_the_services_wav_is_not_played(tmp_path):
    import asyncio
    fixed_audio.warm("http://tts/v1", transport=Service().transport)
    first = fixed_audio.sentences()[0]
    (tmp_path / "fixed" / f"{fixed_audio._fixed_key(first)}.wav").write_bytes(b"not audio")
    live = Service()
    asyncio.run(spoken(fixed_audio.cached_tts(client=live.client()), first))
    assert live.asked == [first]


def test_the_key_names_the_voice_settings():
    base = dict(model="kokoro", voice="af_heart", response_format="wav", sample_rate=24000, speed=1.0)
    k = fixed_audio.key("Hello.", **base)
    assert k == fixed_audio.key("Hello.", **base)
    for change in ({"voice": "am_adam"}, {"speed": 1.1}, {"sample_rate": 16000}, {"model": "other"}, {"response_format": "pcm"}):
        assert fixed_audio.key("Hello.", **{**base, **change}) != k
    assert fixed_audio.key("Hello!", **base) != k


def test_the_voice_the_session_uses_is_the_voice_the_cache_is_keyed_on(monkeypatch):
    import asyncio

    from synapse.workers import agent
    monkeypatch.setenv("STT_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("TTS_URL", "http://127.0.0.1:2/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    async def build():
        return agent.build_session(None, None)
    t = asyncio.run(build()).tts
    o = t._opts
    assert {"model": o.model, "voice": o.voice, "response_format": o.response_format} == fixed_audio.VOICE
    assert t.sample_rate == fixed_audio.SAMPLE_RATE and o.speed == fixed_audio.SPEED


def test_the_history_and_the_spoken_text_are_unchanged_by_the_cache(tmp_path):
    fixed_audio.warm("http://tts/v1", transport=Service().transport)
    live = Service()
    h = harness(tmp_path, tts=fixed_audio.cached_tts(client=live.client()),
                responses=[say("hi", "Your debit card ending one one one one is fine. Anything else?")])
    assert h.assistant_texts() == [lines.GREETING] and live.asked == []  # the greeting came from the cache
    h.run("hi")
    assert h.assistant_texts()[-1] == "Your debit card ending one one one one is fine. Anything else?"
    assert len(live.asked) == 2  # the model's own sentences are live
    assert [e for e, _ in h.speaker.log].count("first_frame") == 2  # and both were played

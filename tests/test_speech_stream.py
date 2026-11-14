"""SPEECH_STREAM_TTS and SPEECH_MIN_SENTENCE_LEN: both off by default; fixed lines keep replaying as WAV."""
import json

import httpx
import openai
import pytest
import asyncio

from test_fixed_audio import Service, spoken, wav  # noqa: F401

from synapse.workers import fixed_audio

TODAY = fixed_audio.sentences()


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv(fixed_audio.DIR_SETTING, str(tmp_path / "fixed"))
    for name in ("SPEECH_STREAM_TTS", "SPEECH_MIN_SENTENCE_LEN"):
        monkeypatch.delenv(name, raising=False)
    fixed_audio._memory.clear()
    fixed_audio.fixed_keys.cache_clear()
    yield
    fixed_audio._memory.clear()
    fixed_audio.fixed_keys.cache_clear()


class Recorder(Service):
    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.formats = getattr(self, "formats", []) + [json.loads(request.content)["response_format"]]
        response = super().__call__(request)
        if self.formats[-1] == "pcm":
            response.headers["content-type"] = "audio/pcm"
        return response


def test_defaults_change_nothing():
    assert fixed_audio.stream_settings() == (False, None)
    assert fixed_audio.sentences() == TODAY


@pytest.mark.parametrize("name,value", [("SPEECH_STREAM_TTS", "yes"), ("SPEECH_MIN_SENTENCE_LEN", "0"),
                                        ("SPEECH_MIN_SENTENCE_LEN", "-3"), ("SPEECH_MIN_SENTENCE_LEN", "abc")])
def test_bad_values_raise(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        fixed_audio.stream_settings()


def test_switch_on_asks_for_pcm_on_a_miss_and_replays_wav_on_a_hit(monkeypatch):
    monkeypatch.setenv("SPEECH_STREAM_TTS", "1")
    service = Recorder(body=b"\x00\x00" * 2400)
    tts = fixed_audio.cached_tts(client=service.client())
    fixed_audio.warm("http://tts/v1", transport=Recorder().transport)  # warm-up still writes WAV files
    sentence = TODAY[0]

    async def go():
        await spoken(tts, "A live sentence that is not fixed.")
        await spoken(tts, sentence)

    asyncio.run(go())
    assert service.formats == ["pcm"]  # the miss asked for pcm; the fixed sentence was a hit
    assert fixed_audio._fixed_key(sentence) in fixed_audio.fixed_keys()


def test_min_sentence_len_keeps_every_fixed_sentence_in_the_cache(monkeypatch):
    monkeypatch.setenv("SPEECH_MIN_SENTENCE_LEN", "8")
    assert fixed_audio.stream_settings() == (False, 8)
    split = fixed_audio.sentences()
    assert split and set(fixed_audio.fixed_keys().values()) == set(split)
    for s in split:
        assert fixed_audio._fixed_key(s) in fixed_audio.fixed_keys()

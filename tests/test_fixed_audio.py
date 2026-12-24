"""Constant lines are synthesised once and replayed; everything else is synthesised live."""
import io
import logging
import wave

import httpx
import openai
import pytest
from fake_llm import say
from session_harness import harness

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
        self.asked, self.voices, self.body, self.fail = [], [], body or wav(), fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("down")
        import json
        req = json.loads(request.content)
        self.asked.append(req["input"])
        self.voices.append(req["voice"])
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
    constants = {v for k, v in vars(lines).items() if k.isupper() and not k.startswith("_") and isinstance(v, str)} - {lines.CONTINUE, lines.RESUME_CONTINUE, lines.SYSTEM_LINES_NOTE, lines.TTS_DOWN_TEXT, lines.ID_PLACEHOLDER, lines.MASKED, lines.KEYPAD_HINT,
                                                                                                 # model-facing note text and history marks, never spoken
                                                                                                 lines.PERSON_TAG, lines.PERSON_MARK, lines.CARDS_FACT, lines.CARDS_LEAD, lines.TEAMS_HEAD, lines.CARDS_RULE}
    constants |= set(lines.FILLER)
    assert constants <= set(lines.fixed_lines())
    assert lines.transfer_line("front_door") in lines.fixed_lines()
    assert lines.readback("debit", "1111") not in lines.fixed_lines()
    assert not {lines.readback("debit", "1111")} & set(fixed_audio.sentences())


def test_the_fixed_set_is_small_and_the_cache_never_holds_more(tmp_path):
    # 146: ACK_WAIT and KNOWLEDGE_SLOW (+2); 144: PAST_DOWN and PAST_NONE, the past-period lines (+2); 142: UNCLEAR_LINE, said in code for a turn of hesitation sounds (+1); 141: the accepted line no longer names a person, so it is fixed and warmed (+1); 140: NO_COLLEAGUE is warmed (+1); 139: ac11413c7 next-step questions (+1 net), ecc60ef6b escalation holding lines (+2); every line is a WAV per voice in _memory
    assert len(fixed_audio.sentences()) == 146 and len(fixed_audio.fixed_keys()) == 146 * len(fixed_audio.VOICES)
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
    assert n == len(service.asked) == len(set(zip(service.voices, service.asked)))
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
    assert live.asked == ["What a strange sentence to speak about the weather."]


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


def test_the_voice_the_session_uses_is_the_voice_the_cache_is_keyed_on(monkeypatch, no_llm_prewarm):
    import asyncio

    from synapse.workers import agent
    monkeypatch.setenv("STT_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("TTS_URL", "http://127.0.0.1:2/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")

    async def build():
        return agent.build_session(None, None)
    t = asyncio.run(build()).tts
    t = getattr(t, "_wrapped_tts", t)
    assert no_llm_prewarm, "the plugin's warm-up ran, and this fixture took it"
    o = t._opts
    assert {"model": o.model, "voice": o.voice, "response_format": o.response_format} == fixed_audio.VOICE
    assert t.sample_rate == fixed_audio.SAMPLE_RATE and o.speed == fixed_audio.SPEED


def test_the_history_and_the_spoken_text_are_unchanged_by_the_cache(tmp_path):
    fixed_audio.warm("http://tts/v1", transport=Service().transport)
    live = Service()
    h = harness(tmp_path, tts=fixed_audio.cached_tts(client=live.client()),
                responses=[say("hi", "Your debit card ending one one one one is fine. Anything else?")])
    assert h.assistant_texts() == [lines.GREETING] and live.asked == []
    h.run("hi")
    assert h.assistant_texts()[-1] == "Your debit card ending one one one one is fine. Anything else?"
    assert len(live.asked) == 2
    assert [e for e, _ in h.speaker.log].count("first_frame") == 2


def test_the_worker_starts_serving_while_the_fixed_lines_are_still_being_synthesised(monkeypatch):
    import threading

    from synapse.workers import agent
    release, started, order = threading.Event(), threading.Event(), []

    def slow_warm(url):
        started.set()
        release.wait(10)
        order.append("warm done")
    monkeypatch.setattr(agent, "refuse_dev_mode", lambda argv, env: None)
    monkeypatch.setattr(agent, "fixed_frames", lambda voice=None: [])
    monkeypatch.setattr(agent.dependency_health, "start", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "choose_directory", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "warm", slow_warm)
    monkeypatch.setattr(agent.cli, "run_app", lambda server: order.append("serving"))
    agent.main()
    assert started.wait(5) and order == ["serving"]
    release.set()


def test_a_filler_and_the_model_trouble_line_are_served_from_the_cache_too(tmp_path, monkeypatch):
    from fake_llm import call
    from session_harness import lost_card_harness
    from synapse.workers import base
    fixed_audio.warm("http://tts/v1", transport=Service().transport)
    live = Service()
    h = lost_card_harness(tmp_path, tts=fixed_audio.cached_tts(client=live.client()), delay={"list_cards": 1.2},
                          responses=[call("my cards", "list_cards")])
    h.run("my cards")
    assert h.first_filler() in h.assistant_texts() and h.first_filler() not in live.asked
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.0)
    live.asked.clear()
    h.run("anything")
    assert lines.MODEL_TROUBLE in " ".join(h.assistant_texts())
    assert not [t for t in live.asked if t in lines.MODEL_TROUBLE]



class NotReady(Service):
    """Refuses the first `n` requests, as a service still loading its model would."""

    def __init__(self, n: int):
        super().__init__()
        self.refuse = n

    def __call__(self, request):
        if self.refuse > 0:
            self.refuse -= 1
            raise httpx.ConnectError("not ready")
        return super().__call__(request)


def test_warm_up_asks_again_with_a_growing_wait_until_every_line_is_on_disk(tmp_path):
    service, waits = NotReady(2), []
    written = fixed_audio.warm_retrying("http://tts/v1", transport=service.transport, sleep=waits.append)
    assert written == len(fixed_audio.fixed_keys()) and waits == list(fixed_audio.WARM_BACKOFF[:2])
    assert len(list((tmp_path / "fixed").glob("*.wav"))) == len(fixed_audio.fixed_keys())


def test_warm_up_that_never_succeeds_stops_after_its_bound_and_the_lines_stay_live(tmp_path):
    waits = []
    assert fixed_audio.warm_retrying("http://tts/v1", transport=Service(fail=True).transport, sleep=waits.append) == 0
    assert waits == list(fixed_audio.WARM_BACKOFF) and len(waits) == fixed_audio.WARM_ATTEMPTS - 1
    assert sum(waits) <= 120


def test_a_complete_warm_up_does_not_wait_or_ask_again():
    service, waits = Service(), []
    fixed_audio.warm_retrying("http://tts/v1", transport=service.transport, sleep=waits.append)
    assert waits == [] and len(service.asked) == len(fixed_audio.fixed_keys())


def test_the_fixed_key_set_is_built_once_not_on_every_miss(monkeypatch):
    fixed_audio.fixed_keys.cache_clear()
    built = []
    real = fixed_audio.sentences
    monkeypatch.setattr(fixed_audio, "sentences", lambda: built.append(1) or real())
    for n in range(5):
        assert fixed_audio.lookup(f"miss {n}") is None
    assert len(built) == 1
    fixed_audio.fixed_keys.cache_clear()


def test_the_worker_starts_the_retrying_warm_up_in_a_daemon_thread(monkeypatch):
    import threading

    from synapse.workers import agent
    seen = threading.Event()
    where = []

    def retrying(url):
        where.append(threading.current_thread())
        seen.set()
    monkeypatch.setattr(agent, "refuse_dev_mode", lambda argv, env: None)
    monkeypatch.setattr(agent, "fixed_frames", lambda voice=None: [])
    monkeypatch.setattr(agent.dependency_health, "start", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "choose_directory", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "warm_retrying", retrying)
    monkeypatch.setattr(agent.cli, "run_app", lambda server: None)
    agent.main()
    assert seen.wait(5) and where[0].daemon and where[0] is not threading.main_thread()


def test_two_workers_sharing_the_directory_synthesise_each_sentence_once(tmp_path):
    import threading
    service = Service()
    results = []
    workers = [threading.Thread(target=lambda: results.append(fixed_audio.warm("http://tts/v1", transport=service.transport)))
               for _ in range(2)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(60)
    n = len(fixed_audio.fixed_keys())
    assert len(service.asked) == n == len(set(zip(service.voices, service.asked))) and sum(results) == n
    assert not list((tmp_path / "fixed").glob("*.claim"))


def test_a_dead_workers_claim_is_taken_over_and_a_live_ones_is_waited_for(tmp_path, monkeypatch):
    d = tmp_path / "fixed"
    d.mkdir()
    k, text = next(iter(fixed_audio.fixed_keys().items()))
    (d / f"{k}.claim").touch()
    assert fixed_audio._claim(d, k) is None
    import os
    old = fixed_audio.time.time() - fixed_audio.CLAIM_TTL - 1
    os.utime(d / f"{k}.claim", (old, old))
    token = fixed_audio._claim(d, k)
    assert token
    fixed_audio._release(d, k, "someone else's token")
    assert (d / f"{k}.claim").exists()
    fixed_audio._release(d, k, token)
    assert not (d / f"{k}.claim").exists()


def test_a_new_model_revision_misses_the_old_files(tmp_path, monkeypatch):
    k, text = next(iter(fixed_audio.fixed_keys().items()))
    monkeypatch.setenv(fixed_audio.REVISION_SETTING, "1")
    fixed_audio.directory().mkdir(parents=True)
    (fixed_audio.directory() / f"{k}.wav").write_bytes(wav())
    assert fixed_audio.lookup(k) is not None
    fixed_audio._memory.clear()
    monkeypatch.setenv(fixed_audio.REVISION_SETTING, "2")
    assert fixed_audio.lookup(k) is None


def test_warm_up_requests_say_they_are_warm_up(tmp_path):
    seen = []
    service = Service()
    transport = httpx.MockTransport(lambda r: seen.append(r.headers.get("x-synapse-priority")) or service(r))
    fixed_audio.warm("http://tts/v1", transport=transport)
    assert seen and set(seen) == {"warm"}



@pytest.fixture
def per_call(monkeypatch):
    monkeypatch.delenv(fixed_audio.VOICE_SETTING, raising=False)
    fixed_audio.fixed_keys.cache_clear()
    yield
    fixed_audio.fixed_keys.cache_clear()


def test_the_call_voice_is_fixed_by_the_call_id_and_both_voices_are_used(per_call):
    ids = [f"call-{n}" for n in range(40)]
    assert [fixed_audio.call_voice(i) for i in ids] == [fixed_audio.call_voice(i) for i in ids]
    assert {fixed_audio.call_voice(i) for i in ids} == set(fixed_audio.VOICES) == {"af_heart", "am_liam"}
    assert fixed_audio.call_voice("") == "af_heart" == fixed_audio.VOICE["voice"]


def test_the_call_voice_does_not_depend_on_the_process(per_call):
    import os
    import subprocess
    import sys
    code = "from synapse.workers import fixed_audio as f; print([f.call_voice(f'c{n}') for n in range(20)])"
    runs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                           env={**os.environ, "PYTHONHASHSEED": seed}).stdout for seed in ("1", "2")}
    assert len(runs) == 1 and runs.pop().strip() == str([fixed_audio.call_voice(f"c{n}") for n in range(20)])


@pytest.mark.parametrize("forced", ["af_heart", "am_liam"])
def test_speech_voice_forces_one_voice_for_every_call_and_warms_only_it(per_call, monkeypatch, forced):
    monkeypatch.setenv(fixed_audio.VOICE_SETTING, forced)
    assert fixed_audio.voices() == (forced,) and {fixed_audio.call_voice(f"c{n}") for n in range(20)} == {forced}
    service = Service()
    assert fixed_audio.warm("http://tts/v1", transport=service.transport) == len(fixed_audio.sentences())
    assert set(service.voices) == {forced}


def test_a_bad_speech_voice_is_refused_without_echoing_it(per_call, monkeypatch):
    monkeypatch.setenv(fixed_audio.VOICE_SETTING, "zz_secret")
    with pytest.raises(ValueError, match=fixed_audio.VOICE_SETTING) as e:
        fixed_audio.voices()
    assert "zz_secret" not in str(e.value)


def test_both_voices_are_warmed_each_sentence_in_its_own_voice(per_call):
    service = Service()
    n = fixed_audio.warm("http://tts/v1", transport=service.transport)
    assert n == len(fixed_audio.fixed_keys()) == 2 * len(fixed_audio.sentences())
    assert sorted(zip(service.voices, service.asked)) == sorted((v, s) for v in fixed_audio.VOICES for s in fixed_audio.sentences())


def test_a_male_call_replays_its_own_voices_audio_and_never_the_female_one(per_call, tmp_path):
    import asyncio
    first = fixed_audio.sentences()[0]
    d = tmp_path / "fixed"
    d.mkdir()
    (d / f"{fixed_audio._fixed_key(first, 'af_heart')}.wav").write_bytes(wav())
    live = Service()
    asyncio.run(spoken(fixed_audio.cached_tts(voice="am_liam", client=live.client()), first))
    assert live.asked == [first] and live.voices == ["am_liam"]
    (d / f"{fixed_audio._fixed_key(first, 'am_liam')}.wav").write_bytes(wav())
    asyncio.run(spoken(fixed_audio.cached_tts(voice="am_liam", client=live.client()), first))
    assert live.asked == [first]


def test_the_session_speaks_in_the_calls_voice(per_call, monkeypatch, no_llm_prewarm):
    import asyncio
    from types import SimpleNamespace

    from synapse.workers import agent
    monkeypatch.setenv("STT_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("TTS_URL", "http://127.0.0.1:2/v1")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    male = next(f"c{n}" for n in range(100) if fixed_audio.call_voice(f"c{n}") == "am_liam")

    async def build():
        return agent.build_session(None, SimpleNamespace(call_id=male))
    t = asyncio.run(build()).tts
    assert getattr(t, "_wrapped_tts", t)._opts.voice == "am_liam"


def test_the_voices_and_model_come_from_the_providers_file(tmp_path, monkeypatch):
    p = tmp_path / "p.toml"
    p.write_text('default="a"\n[providers.a]\nkind="openai-compatible"\nmodel="m"\nbase_url="http://127.0.0.1:1/v1"\n'
                 '[speech]\nmodel="other"\nvoices=["v1","v2"]\n')
    monkeypatch.setenv("SYNAPSE_PROVIDERS_FILE", str(p))
    monkeypatch.delenv("TTS_MODEL", raising=False)
    monkeypatch.delenv("SPEECH_VOICE", raising=False)
    assert fixed_audio.voices() == ("v1", "v2") and fixed_audio.model() == "other"
    assert fixed_audio.call_voice("c1") in ("v1", "v2")
    monkeypatch.setenv("SPEECH_VOICE", "af_heart")
    with pytest.raises(ValueError):
        fixed_audio.voices()


def test_a_reworded_fixed_line_gets_a_new_cache_key_so_its_old_audio_is_never_replayed():
    """The cache is keyed by the sentence's text: the hand-back line once began with "Sure,"; its old audio has no key now."""
    keyed = set(fixed_audio.fixed_keys().values())
    assert lines.MENU_TRANSFER == "Taking you back to the main menu." and lines.MENU_TRANSFER in keyed
    assert not {s for s in keyed if s.startswith("Sure,")}
    assert fixed_audio._fixed_key("Sure, let me take you back to the main menu.") not in fixed_audio.fixed_keys()


def test_a_pinned_teams_transfer_line_is_synthesised_once_at_the_calls_start_and_then_replayed(monkeypatch):
    """Its menu is data, so the line is not in the fixed set and was synthesised on every hand-off, while the new
    agent's answer waited behind it (load runs n10c and n10d: 0.2 s at the median, 1 s at p90)."""
    import asyncio

    from synapse.workers import pinned
    monkeypatch.setattr(pinned, "names", lambda: ["cards_team"])
    monkeypatch.setattr(pinned, "menu", lambda name: "cards, balances and recent transactions")
    monkeypatch.setattr(fixed_audio, "_pinned", {})
    line = lines.transfer_line("cards_team")
    assert line not in lines.fixed_lines()
    service = Service()
    fixed_audio.keep_transfer_lines("am_liam", "http://tts/v1", transport=service.transport).join(10)
    assert (service.asked, service.voices) == ([line], ["am_liam"])
    assert fixed_audio.keep_transfer_lines("am_liam", "http://tts/v1", transport=service.transport) is None  # on disk already

    live = Service()
    asyncio.run(spoken(fixed_audio.cached_tts("am_liam", client=live.client()), line))
    assert live.asked == [] and len(fixed_audio._memory) == 1
    asyncio.run(spoken(fixed_audio.cached_tts("af_heart", client=live.client()), line))  # another voice: its own audio
    assert live.asked == [line]

    # the session's tokenizer keeps the line whole, as a fixed sentence: cut at its comma, neither piece would be replayed
    asyncio.set_event_loop(asyncio.new_event_loop())
    stream = fixed_audio.sentence_tokenizer().stream()
    stream.push_text(line)
    stream.end_input()
    assert stream._event_ch.recv_nowait().token.strip() == line


def test_a_call_with_no_directory_or_no_pinned_team_asks_the_service_for_nothing(monkeypatch):
    from synapse.workers import pinned
    monkeypatch.setattr(fixed_audio, "_pinned", {})
    monkeypatch.setattr(pinned, "names", lambda: [])
    assert fixed_audio.keep_transfer_lines("am_liam", "http://tts/v1", transport=Service(fail=True).transport) is None
    monkeypatch.setattr(pinned, "names", lambda: ["cards_team"])
    monkeypatch.setattr(pinned, "menu", lambda name: "cards")
    monkeypatch.delenv(fixed_audio.DIR_SETTING)
    assert fixed_audio.keep_transfer_lines("am_liam", "http://tts/v1", transport=Service(fail=True).transport) is None
    assert fixed_audio.lookup(next(iter(fixed_audio._pinned))) is None

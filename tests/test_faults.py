"""Service failure behaviour: the recorded line when speech output is down, the line when speech input is down, the
dependency health that drives worker load. No network, no real model, fake audio."""
import json
import logging
import wave
from types import SimpleNamespace

import httpx
import pytest
from session_harness import fake_job_ctx

from livekit import rtc
from livekit.agents import AgentServer
from livekit.agents.llm import LLMError
from livekit.agents.stt import STTError
from livekit.agents.tts import TTSError
from livekit.agents.voice.events import ErrorEvent
from synapse.workers import agent, faults
from synapse.workers.faults import DependencyHealth, install_fault_handlers, load_fixed_audio
from synapse.workers.lines import STT_DOWN_TEXT, TTS_DOWN_TEXT

SECRET = "secret-error-text-9f3"


def make_wav(path, *, width=2, channels=1, rate=24000, seconds=0.1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(b"\x00" * width * channels * int(rate * seconds))
    return path


def event(kind=TTSError, recoverable=False):
    err = kind(timestamp=0.0, label="x", error=Exception(SECRET), recoverable=recoverable)
    return ErrorEvent(error=err, source=None)


class StubSession:
    def __init__(self, fail=False):
        self.said, self.fail, self.handlers = [], fail, {}
        self.userdata = SimpleNamespace(call_id="c1", fault=object())

    def on(self, name):
        def reg(fn):
            self.handlers[name] = fn
            return fn
        return reg

    def say(self, text, **kw):
        if self.fail:
            raise RuntimeError(SECRET)
        frames = kw.get("audio")
        self.said.append((text, {k: v for k, v in kw.items() if k != "audio"}, frames is not None))

    def emit(self, ev):
        self.handlers["error"](ev)


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


def frame():
    return rtc.AudioFrame(b"\x00\x00" * 480, 24000, 1, 480)


def installed(session=None):
    s, c = session or StubSession(), Clock()
    install_fault_handlers(s, [frame()], clock=c)
    return s, c


def test_tts_error_plays_the_recorded_line():
    s, _ = installed()
    s.emit(event(TTSError))
    assert s.said == [(TTS_DOWN_TEXT, {"add_to_chat_ctx": False}, True)]


def test_stt_error_speaks_the_stt_line_through_tts():
    s, _ = installed()
    s.emit(event(STTError))
    assert s.said == [(STT_DOWN_TEXT, {}, False)]


def test_each_line_repeats_no_more_than_every_20_seconds():
    s, c = installed()
    s.emit(event(TTSError))
    s.emit(event(STTError))
    c.now += 19
    s.emit(event(TTSError))
    s.emit(event(STTError))
    assert len(s.said) == 2
    c.now += 2
    s.emit(event(TTSError))
    s.emit(event(STTError))
    assert len(s.said) == 4


def test_recoverable_and_model_errors_are_ignored():
    s, _ = installed()
    s.emit(event(TTSError, recoverable=True))
    s.emit(event(STTError, recoverable=True))
    s.emit(event(LLMError))
    assert s.said == []


def test_handler_failure_never_raises_and_logs_the_type_only(caplog):
    s, _ = installed(StubSession(fail=True))
    with caplog.at_level(logging.INFO):
        s.emit(event(TTSError))
    assert "RuntimeError" in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("kind,name", [(TTSError, "tts_down"), (STTError, "stt_down")])
def test_fixed_line_log_is_one_json_line_without_error_text(caplog, kind, name):
    s, _ = installed()
    with caplog.at_level(logging.INFO):
        s.emit(event(kind))
    rows = [json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith("{")]
    assert rows == [{"event": "fixed_line", "name": name, "call_id": "c1"}]
    assert SECRET not in caplog.text


def test_load_fixed_audio_reads_20_ms_frames(tmp_path):
    frames = load_fixed_audio(make_wav(tmp_path / "a.wav", seconds=0.1))
    assert len(frames) == 5 and all(f.samples_per_channel == 480 and f.sample_rate == 24000 for f in frames)


@pytest.mark.parametrize("kw", [{"width": 1}, {"channels": 2}, {"width": 4}])
def test_load_fixed_audio_rejects_wrong_format(tmp_path, kw):
    with pytest.raises(ValueError):
        load_fixed_audio(make_wav(tmp_path / "a.wav", **kw))


def test_load_fixed_audio_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_fixed_audio(tmp_path / "none.wav")


def test_missing_fixed_audio_stops_startup(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "tts_down_wav", lambda voice: tmp_path / f"tts_down_{voice}.wav")
    monkeypatch.setattr(agent, "_frames", {})
    with pytest.raises(SystemExit, match="tts_down_am_liam.wav"):
        agent.fixed_frames("am_liam")


def test_each_voice_has_its_own_recorded_line_and_the_female_one_keeps_its_name():
    from synapse.workers import fixed_audio
    assert faults.tts_down_wav("af_heart") == faults.TTS_DOWN_WAV
    paths = {faults.tts_down_wav(v) for v in fixed_audio.VOICES}
    assert len(paths) == len(fixed_audio.VOICES) and all(p.exists() for p in paths)
    assert len({p.read_bytes() for p in paths}) == len(paths)


def test_the_worker_checks_every_voices_recording_at_start(monkeypatch):
    from synapse.workers import fixed_audio
    asked = []
    monkeypatch.delenv(fixed_audio.VOICE_SETTING, raising=False)
    monkeypatch.setattr(agent, "refuse_dev_mode", lambda argv, env: None)
    monkeypatch.setattr(agent, "fixed_frames", lambda voice=None: asked.append(voice) or [])
    monkeypatch.setattr(agent.dependency_health, "start", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "choose_directory", lambda: None)
    monkeypatch.setattr(agent.fixed_audio, "warm_retrying", lambda url: None)
    monkeypatch.setattr(agent.cli, "run_app", lambda server: None)
    agent.main()
    assert asked == list(fixed_audio.VOICES)


def test_the_entrypoint_installs_the_fault_handlers(monkeypatch):
    import asyncio
    ctx = fake_job_ctx(monkeypatch)
    got = []
    monkeypatch.setattr(agent, "install_fault_handlers", lambda session, frames: got.append(frames))
    asyncio.run(agent.entrypoint(ctx))
    assert got == [[]]


def test_the_entrypoint_plays_the_recorded_line_in_the_calls_voice(monkeypatch):
    import asyncio

    from synapse.workers import fixed_audio
    monkeypatch.delenv(fixed_audio.VOICE_SETTING, raising=False)
    ctx = fake_job_ctx(monkeypatch)
    voices = []
    monkeypatch.setattr(agent, "fixed_frames", lambda voice=None: voices.append(voice) or [])
    monkeypatch.setattr(agent, "install_fault_handlers", lambda session, frames: None)
    asyncio.run(agent.entrypoint(ctx))
    assert voices == [fixed_audio.call_voice("c1")]



def ok():
    pass


def fail_always():
    raise httpx.ConnectError("down")


def test_probe_failure_reports_full_load():
    p = {"stt": fail_always, "tts": ok}
    h = DependencyHealth(p, failures=2)
    h.probe_once()
    assert h.load() == 0.0 and h.healthy
    h.probe_once()
    assert h.load() == 1.0 and not h.healthy
    p["stt"] = ok
    h.probe_once()
    assert h.load() == 0.0 and h.healthy


def test_probe_timeout_counts_as_failure():
    def slow():
        raise httpx.ReadTimeout("slow")
    h = DependencyHealth({"stt": slow}, failures=1)
    h.probe_once()
    assert h.load() == 1.0


def test_default_probes_unset_env_is_a_failure_not_a_crash(monkeypatch):
    monkeypatch.delenv("STT_URL", raising=False)
    monkeypatch.delenv("TTS_URL", raising=False)
    h = DependencyHealth(faults.default_probes(), failures=1)
    h.probe_once()
    assert h.load() == 1.0


def test_default_probes_use_the_real_paths(monkeypatch):
    seen = []
    real = httpx.Client

    def client(**kw):
        assert kw["transport"] is None
        return real(transport=httpx.MockTransport(lambda r: seen.append((str(r.url), kw["timeout"])) or httpx.Response(200)), timeout=kw["timeout"])
    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setenv("STT_URL", "http://stt:8000/v1")
    monkeypatch.setenv("TTS_URL", "http://tts:8001/v1")
    for p in faults.default_probes().values():
        p()
    assert seen == [("http://stt:8000/v1/models", 2.0), ("http://tts:8001/healthz", 2.0)]


def cgroup(tmp_path, current, limit, inactive_file=0):
    (tmp_path / "memory.current").write_text(f"{current}\n")
    (tmp_path / "memory.max").write_text(f"{limit}\n")
    (tmp_path / "memory.stat").write_text(f"anon {current}\ninactive_file {inactive_file}\nactive_file 0\n")
    return tmp_path


def test_memory_near_the_container_limit_reports_load_so_no_new_call_is_taken(tmp_path):
    """D1: jobs were taken until the cgroup OOM killer took two live calls; the load is the working set's share of the limit."""
    h = DependencyHealth({"stt": ok}, cgroup=cgroup(tmp_path, 1_800, 2_000))
    h.probe_once()
    assert h.load() == pytest.approx(0.9) and h.load() > agent.server._load_threshold


def test_page_cache_does_not_count_as_memory_load(tmp_path):
    h = DependencyHealth({"stt": ok}, cgroup=cgroup(tmp_path, 1_800, 2_000, inactive_file=1_400))
    assert h.load() == pytest.approx(0.2)


@pytest.mark.parametrize("limit", ["max", None])
def test_no_memory_limit_or_no_cgroup_is_no_memory_load(tmp_path, limit):
    h = DependencyHealth({"stt": ok}, cgroup=cgroup(tmp_path, 1_800, limit) if limit else tmp_path / "absent")
    assert h.load() == 0.0


def test_a_zero_memory_limit_is_no_memory_load(tmp_path):
    assert DependencyHealth({"stt": ok}, cgroup=cgroup(tmp_path, 1_800, 0)).load() == 0.0


def test_a_probe_reuses_its_client_while_the_url_stays_the_same(monkeypatch):
    made = []
    real = httpx.Client

    def client(**kw):
        made.append(1)
        return real(transport=httpx.MockTransport(lambda r: httpx.Response(200)), timeout=kw["timeout"])
    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setenv("STT_URL", "http://stt:8000/v1")
    probe = faults.default_probes()["stt"]
    probe()
    probe()
    assert made == [1]


def test_a_dependency_down_is_full_load_whatever_the_memory(tmp_path):
    h = DependencyHealth({"stt": fail_always}, failures=1, cgroup=cgroup(tmp_path, 100, 2_000))
    h.probe_once()
    assert h.load() == 1.0


def test_agent_server_uses_dependency_load():
    assert isinstance(agent.server, AgentServer)
    assert agent.server._load_threshold == 0.7 and agent.server._load_fnc == agent.dependency_health.load


@pytest.mark.parametrize("voice", ["af_heart", "am_liam"])
def test_the_shipped_tts_down_recording_loads(voice):
    """The worker refuses to start without it, so the repo must carry a real, audible recording per voice."""
    import wave
    import numpy as np
    path = faults.tts_down_wav(voice)
    frames = load_fixed_audio(path)
    assert len(frames) >= 100
    with wave.open(str(path)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
    assert np.sqrt((pcm ** 2).mean()) > 500


def test_a_speech_failure_hands_the_call_to_a_person_once_and_never_ends_it(tmp_path):
    """Speech input or output down never ends the call. STT: its line, then the handoff line through the voice;
    TTS: the recorded line only (the voice cannot say a new one). Either way the escalation is asked for once."""
    import asyncio
    from synapse.workers import lines
    from synapse.workers.human import StaffOnCall

    async def go(kind):
        asked = []

        async def escalate(trigger, reason, attachment=None):
            asked.append((trigger, reason))
            return {"eid": "e1", "mode": "waiting", "directives": []}
        s = StubSession()
        s.userdata = SimpleNamespace(call_id="c1", fault=None, engine=None, pump=None, mode="active", lines=lines, staff=StaffOnCall(),
                                     client=SimpleNamespace(escalate=escalate), ended=asyncio.Event())
        frames = load_fixed_audio(make_wav(tmp_path / "x.wav"))
        install_fault_handlers(s, frames, clock=Clock())
        s.emit(event(kind))
        s.emit(event(kind))
        await asyncio.sleep(0.01)
        return [t for t, _, _ in s.said], asked
    said, asked = asyncio.run(go(STTError))
    assert said == [STT_DOWN_TEXT, lines.FAULT_HANDOFF] and asked == [("ai_flag", "cannot_help")]
    said, asked = asyncio.run(go(TTSError))
    assert said == [TTS_DOWN_TEXT] and asked == [("ai_flag", "cannot_help")]

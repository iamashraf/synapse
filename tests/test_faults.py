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
from synapse.workers import agent, faults, health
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
        self.userdata = SimpleNamespace(call_id="c1")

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
    assert len(s.said) == 2  # one of each, the repeats are held back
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
    monkeypatch.setattr(agent, "TTS_DOWN_WAV", tmp_path / "tts_down.wav")
    monkeypatch.setattr(agent, "_frames", None)
    with pytest.raises(SystemExit, match="tts_down.wav"):
        agent.fixed_frames()


def test_the_entrypoint_installs_the_fault_handlers(monkeypatch):
    import asyncio
    ctx = fake_job_ctx(monkeypatch)
    got = []
    monkeypatch.setattr(agent, "install_fault_handlers", lambda session, frames: got.append(frames))
    asyncio.run(agent.entrypoint(ctx))
    assert got == [[]]  # the frames fake_job_ctx gives


# --- dependency health

def ok():
    pass


def fail_always():
    raise httpx.ConnectError("down")


def test_probe_failure_reports_full_load():
    p = {"stt": fail_always, "tts": ok}
    h = DependencyHealth(p, failures=2)
    h.probe_once()
    assert h.load() == 0.0 and h.healthy  # one failure is not enough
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

    def client(**kw):  # a plain-http url gets no transport; the request itself is answered here
        assert kw["transport"] is None
        return real(transport=httpx.MockTransport(lambda r: seen.append((str(r.url), kw["timeout"])) or httpx.Response(200)), timeout=kw["timeout"])
    monkeypatch.setattr(httpx, "Client", client)
    monkeypatch.setenv("STT_URL", "http://stt:8000/v1")
    monkeypatch.setenv("TTS_URL", "http://tts:8001/v1")
    for p in faults.default_probes().values():
        p()
    assert seen == [("http://stt:8000/v1/models", 2.0), ("http://tts:8001/healthz", 2.0)]


def test_agent_server_uses_dependency_load():  # replaces the 0007 expectation (zero load)
    assert isinstance(agent.server, AgentServer)
    assert agent.server._load_threshold == 0.7 and agent.server._load_fnc == agent.dependency_health.load


def test_health_command_fails_when_a_probe_fails(monkeypatch):
    monkeypatch.setenv("WORKER_PORT", "8821")
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(200, request=httpx.Request("GET", url)))
    monkeypatch.setattr(faults, "default_probes", lambda: {"stt": ok, "tts": fail_always})
    assert health.main() == 1
    monkeypatch.setattr(faults, "default_probes", lambda: {"stt": ok, "tts": ok})
    assert health.main() == 0
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(503, request=httpx.Request("GET", url)))
    assert health.main() == 1


def test_the_shipped_tts_down_recording_loads():
    """ADR 0062: the worker refuses to start without it, so the repo must carry a real, audible recording."""
    import wave
    import numpy as np
    frames = load_fixed_audio(faults.TTS_DOWN_WAV)  # FileNotFoundError when absent: the container would crash-loop
    assert len(frames) >= 100  # at least 2 s of 20 ms frames
    with wave.open(str(faults.TTS_DOWN_WAV)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
    assert np.sqrt((pcm ** 2).mean()) > 500  # not silence

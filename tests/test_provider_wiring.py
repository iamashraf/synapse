"""Worker start-up with the registry: the check, the log line, the call-start ping, and a broken providers file."""
import asyncio
import json
import logging
import subprocess
import sys
import types
from pathlib import Path

import pytest

from fake_openai_server import FakeOpenAI, Status
from synapse.providers.config import ConfigError, ProvidersConfig, load_config
from synapse.providers.registry import Providers, RoleUnavailable
from synapse.workers import providers_wiring as pw
from synapse.workers.common import prewarm

ROOT = Path(__file__).resolve().parent.parent
CAPS = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}


def reg(entries, roles=None, env=None, default=None):
    cfg = {"default": default or next(iter(entries)), "providers": entries, "roles": roles or {}}
    return Providers(ProvidersConfig.model_validate(cfg), env=env or {})


def test_prewarm_refuses_the_voice_role_when_a_stray_key_is_set_and_never_prints_it(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "SENTINEL")
    monkeypatch.setattr("synapse.workers.common.load_prompts", lambda: None)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(RoleUnavailable) as e:
        prewarm(types.SimpleNamespace(userdata={}))
    assert "ANTHROPIC_API_KEY" in str(e.value) and "SENTINEL" not in str(e.value) and "SENTINEL" not in caplog.text


def test_prewarm_stores_the_report_for_the_calls(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setattr("synapse.workers.common.load_prompts", lambda: None)
    monkeypatch.setattr("livekit.plugins.silero.VAD.load", lambda **kw: object())
    monkeypatch.setattr("livekit.local_inference.init_eot", lambda: None)
    monkeypatch.setattr("synapse.workers.common.setup_tracing", lambda proc: None)
    proc = types.SimpleNamespace(userdata={})
    prewarm(proc)
    assert proc.userdata["providers"].ok("voice.front_door") and proc.userdata["providers"].ok("summariser")


def test_a_role_not_ok_other_than_front_door_is_recorded_not_fatal(tmp_path):
    r = reg({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
             "o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1", "capabilities": CAPS}},
            roles={"voice.lost_card": {"provider": "o"}})
    report = pw.check_roles(r)  # "o" has no probe record: voice.lost_card refused
    assert not report.ok("voice.lost_card") and report.ok("voice.front_door")
    assert pw.check_providers(r) is not None  # front door is fine: the worker starts
    assert pw.provider_ok(report, "lost_card") is False and pw.provider_ok(report, "front_door") is True
    assert pw.provider_ok(None, "lost_card") is True


def test_the_front_door_voice_role_not_ok_stops_the_worker():
    r = reg({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}}, env={"ANTHROPIC_AUTH_TOKEN": "x"})
    with pytest.raises(RoleUnavailable):
        pw.check_providers(r)


def test_one_line_per_role_with_names_only(caplog, tmp_path):
    key = tmp_path / "k"
    key.write_text("SENTINEL-KEY")
    key.chmod(0o600)
    r = reg({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
             "ai": {"kind": "openai", "model": "gpt-x", "base_url": "https://example.com:8443/v1",
                    "secret_file": str(key), "capabilities": CAPS}},
            roles={"summariser": {"provider": "ai"}})
    caplog.set_level(logging.INFO)
    pw.check_providers(r)
    rows = [json.loads(m.getMessage()) for m in caplog.records if m.getMessage().startswith('{"event": "provider_role"')]
    by = {x["role"]: x for x in rows}
    assert by["voice"] == {"event": "provider_role", "role": "voice", "entry": "c", "kind": "anthropic-login",
                           "model": "claude-haiku-5-5", "data_leaves_machine": True}
    assert by["summariser"]["entry"] == "ai" and by["summariser"]["kind"] == "openai"
    text = caplog.text
    assert "SENTINEL" not in text and str(tmp_path) not in text and "example.com" not in text and "8443" not in text


def test_ping_default_is_off_for_the_login_and_on_for_the_others():
    login = reg({"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}})
    assert pw.should_ping(login, "voice") is False
    other = reg({"o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1", "capabilities": CAPS}})
    assert pw.should_ping(other, "voice") is True
    off = reg({"o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1", "check_on_start": False}})
    assert pw.should_ping(off, "voice") is False


def test_ping_gets_models_and_reports_up_and_down():
    with FakeOpenAI() as srv:
        up = asyncio.run(pw.reachable(reg({"o": {"kind": "openai-compatible", "model": "fake-model", "base_url": srv.base_url}})))
    assert up is True and srv.requests == []  # /models is not a chat request
    down = asyncio.run(pw.reachable(reg({"o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}})))
    assert down is False


def test_ping_is_cut_at_two_seconds(monkeypatch):
    async def slow(*a, **kw):
        await asyncio.sleep(30)
    monkeypatch.setattr("synapse.providers.factory.BoundSDK.list_models", slow)
    r = reg({"o": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}})
    monkeypatch.setattr(pw, "PING_TIMEOUT", 0.2)
    assert asyncio.run(pw.reachable(r)) is False


def test_a_fallback_means_a_failed_ping_does_not_end_the_call():
    r = reg({"a": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"},
             "b": {"kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}},
            roles={"voice": {"provider": "a", "fallback": ["b"]}})
    assert asyncio.run(pw.reachable(r)) is True


def test_a_broken_providers_file_does_not_break_unrelated_imports(tmp_path):
    bad = tmp_path / "providers.toml"
    bad.write_text('[providers.x]\nkind = "nope"\nmodel = "SENTINEL-VALUE"\n')
    code = ("import os\nimport synapse.usage, synapse.prompts.states\nfrom synapse.evals.client import MODEL, ClaudeClient\n"
            "print('MODEL', MODEL)\n"
            "try:\n    ClaudeClient(10)\nexcept Exception as e:\n    print(type(e).__name__, e)\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT,
                       env={"SYNAPSE_PROVIDERS_FILE": str(bad), "PATH": "/usr/bin", "PYTHONPATH": str(ROOT)})
    assert p.returncode == 0, p.stderr
    assert "MODEL unconfigured" in p.stdout
    assert "ConfigError" in p.stdout and "providers.x.kind" in p.stdout and "providers.toml" in p.stdout
    assert "SENTINEL-VALUE" not in p.stdout + p.stderr


def test_the_worker_start_check_names_the_failed_rule_for_a_broken_file(tmp_path, monkeypatch):
    bad = tmp_path / "providers.toml"
    bad.write_text('default = "c"\n[providers.c]\nkind = "anthropic-login"\nmodel = "claude-haiku-5-5"\nbase_url = "http://x"\n')
    monkeypatch.setenv("SYNAPSE_PROVIDERS_FILE", str(bad))
    with pytest.raises(ConfigError, match="providers.c"):
        pw.check_providers()


def test_the_history_budget_must_fit_the_voice_models_declared_window(monkeypatch):
    from synapse.workers import compaction
    assert compaction.fits(None) and compaction.fits(16384, 4000) and not compaction.fits(16384, 7000)
    entry = {"kind": "anthropic-login", "model": "claude-haiku-5-5"}
    r = reg({"c": entry})
    monkeypatch.setattr(compaction, "CONTEXT_HISTORY_BUDGET", 7000)
    real = r.resolve
    monkeypatch.setattr(r, "resolve", lambda role: types.SimpleNamespace(**{**vars(real(role)), "capabilities": types.SimpleNamespace(context_window=16384)})
                        if role == "voice" else real(role))
    with pytest.raises(ValueError, match="CONTEXT_HISTORY_BUDGET 7000 does not fit role voice"):
        pw.check_providers(r)

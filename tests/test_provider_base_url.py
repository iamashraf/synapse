"""ANTHROPIC_BASE_URL sends the login token or key and the caller's speech to whatever host it names. Every way of
building a client refuses it at construction, not only the worker's start-up check."""
import pytest

from synapse.evals import promote
from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import make_async_sdk, make_client, make_livekit_llm, make_sdk
from synapse.providers.registry import Providers

HOSTILE = [
    "http://evil.example:81", "HTTPS://API.ANTHROPIC.COM", "https://api.anthropic.com:444",
    "https://user:SECRET-PW@api.anthropic.com", "https://api.anthropic.com.evil.example", "https://api-anthropic.com",
    "https://api.anthropic.com/v1", "https://api.anthropic.com?x=1", " https://api.anthropic.com", "https://api.anthropic.com ",
    "https://api.anthropic.com//", "http://api.anthropic.com"]


def providers(env, tmp_path, fallback=False):
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    entries = {"claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"},
               "keyed": {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}}
    roles = {"voice": {"provider": "claude", "fallback": ["keyed"]}} if fallback else {}
    return Providers(ProvidersConfig.model_validate({"default": "claude", "providers": entries, "roles": roles}), env=env)


def entry_points(reg):
    return {"make_sdk": lambda: make_sdk("voice", registry=reg),
            "make_async_sdk": lambda: make_async_sdk("voice", registry=reg),
            "make_livekit_llm": lambda: make_livekit_llm("voice", registry=reg),
            "make_client": lambda: make_client("voice", budget_tokens=10, registry=reg)}


@pytest.mark.parametrize("url", HOSTILE)
def test_every_factory_entry_point_refuses_a_hostile_base_url(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for name, build in entry_points(reg).items():
        with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
            build()
        assert "evil" not in str(e.value) and "SECRET-PW" not in str(e.value) and "anthropic.com" not in str(e.value), name


def test_a_fallback_entry_is_checked_too(tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": "http://evil.example:81"}, tmp_path, fallback=True)
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
        make_livekit_llm("voice", registry=reg)


@pytest.mark.parametrize("url", ["", "https://api.anthropic.com", "https://api.anthropic.com/"])
def test_the_default_or_no_value_builds(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for build in entry_points(reg).values():
        build()


def test_an_entry_that_is_not_anthropic_ignores_the_variable(tmp_path):
    cfg = ProvidersConfig.model_validate({"default": "o", "providers": {"o": {
        "kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}}})
    make_sdk("voice", registry=Providers(cfg, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"}))


def test_the_promote_command_refuses_before_any_call(monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
        promote.main(["lost_card", "v002", "--held-out", "pass", "--red-team", "pass"])

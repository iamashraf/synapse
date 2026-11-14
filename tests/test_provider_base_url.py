"""ANTHROPIC_BASE_URL sends the login token or key and the caller's speech to whatever host it names. Every way of
building a client refuses it at construction, not only the worker's start-up check."""
import pytest

from synapse.evals import promote
from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import make_async_sdk, make_client, make_sdk
from synapse.providers.registry import Providers

HOSTILE = [
    "http://evil.example:81", "HTTPS://API.ANTHROPIC.COM", "https://api.anthropic.com:444",
    "https://user:SECRET-PW@api.anthropic.com", "https://api.anthropic.com.evil.example", "https://api-anthropic.com",
    "https://api.anthropic.com/v1", "https://api.anthropic.com?x=1", " https://api.anthropic.com", "https://api.anthropic.com ",
    "https://api.anthropic.com//", "http://api.anthropic.com"]


def providers(env, tmp_path, key_url=None, default="claude"):
    key = tmp_path / "k"
    key.write_text("sk-fake")
    key.chmod(0o600)
    keyed = {"kind": "anthropic-key", "model": "claude-haiku-5-5", "secret_file": str(key)}
    if key_url:
        keyed["base_url"] = key_url
    entries = {"claude": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}, "keyed": keyed}
    return Providers(ProvidersConfig.model_validate({"default": default, "providers": entries}), env=env)


def entry_points(reg):
    return {"make_sdk": lambda: make_sdk("voice", registry=reg),
            "make_async_sdk": lambda: make_async_sdk("voice", registry=reg),
            "make_client": lambda: make_client("voice", budget_tokens=10, registry=reg)}


@pytest.mark.parametrize("url", HOSTILE)
def test_every_factory_entry_point_refuses_a_hostile_base_url(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for name, build in entry_points(reg).items():
        with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL") as e:
            build()
        assert "evil" not in str(e.value) and "SECRET-PW" not in str(e.value) and "anthropic.com" not in str(e.value), name


@pytest.mark.parametrize("url", HOSTILE)
def test_startup_check_refuses_a_hostile_base_url(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    reasons = reg.startup_check(["voice"]).reasons("voice")
    assert reasons and "ANTHROPIC_BASE_URL" in reasons[0] and "evil" not in reasons[0] and "SECRET-PW" not in reasons[0]


@pytest.mark.parametrize("url", ["", "https://api.anthropic.com", "https://api.anthropic.com/"])
def test_the_default_or_no_value_builds(url, tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": url}, tmp_path)
    for build in entry_points(reg).values():
        build()
    assert not reg.startup_check(["voice"]).reasons("voice")


def test_a_base_url_the_providers_file_declares_is_accepted(tmp_path):
    reg = providers({"ANTHROPIC_BASE_URL": "http://127.0.0.1:9/"}, tmp_path, key_url="http://127.0.0.1:9")
    make_sdk("voice", registry=reg)


def test_the_key_entry_is_pinned_to_the_anthropic_default(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")  # the check sees env={}: only the pin is left
    reg = providers({}, tmp_path, default="keyed")
    assert str(make_sdk("voice", registry=reg)._inner.base_url).rstrip("/") == "https://api.anthropic.com"


def test_an_entry_that_is_not_anthropic_ignores_the_variable():
    cfg = ProvidersConfig.model_validate({"default": "o", "providers": {"o": {
        "kind": "openai-compatible", "model": "m", "base_url": "http://127.0.0.1:9/v1"}}})
    make_sdk("voice", registry=Providers(cfg, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"}))


def test_the_promote_command_refuses_before_any_call(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example:81")
    with pytest.raises(ConfigError, match="ANTHROPIC_BASE_URL"):
        promote.main(["lost_card", "v002", "--held-out", "pass", "--red-team", "pass"])

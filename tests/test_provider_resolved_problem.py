"""The studio assistant's replaced entry gets the role's needs check; build_for keeps the Anthropic base-url refusal."""
import pytest

from synapse.providers.config import ConfigError, ProvidersConfig
from synapse.providers.factory import build_for
from synapse.providers.registry import Providers


def reg(model, extra=None, env=None):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": model, **(extra or {})}}, "roles": {}}
    return Providers(ProvidersConfig.model_validate(cfg), env=env or {})


def test_a_model_that_cannot_force_a_tool_is_refused_for_the_builder_role():
    r = reg("claude-sonnet-5-5")
    assert "forced_tool" in r.resolved_problem("builder", r.resolve("builder"))


def test_a_model_that_can_is_accepted():
    r = reg("claude-sonnet-5-5", {"forced_tool_via": "auto"})
    assert r.resolved_problem("builder", r.resolve("builder")) is None


def test_build_for_refuses_a_redirected_anthropic_base_url():
    r = reg("claude-sonnet-5-5", {"forced_tool_via": "auto"}, env={"ANTHROPIC_BASE_URL": "http://evil.example:81"})
    with pytest.raises(ConfigError):
        build_for(r, r.resolve("builder"))

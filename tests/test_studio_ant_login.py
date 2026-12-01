"""Demo-only, opt-in `ant` login for the studio assistant: the overlay mounts the login read-only and only when the flag is on;
the worker picks the credential kind and reports it (a word, never a path); no flag means the key-file path as before."""
import logging
from pathlib import Path

import pytest
import yaml

from synapse.providers.errors import ModelUnavailable
from synapse.studio.assistant import model as M

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "deploy" / "compose.studio-ant-login.yaml"
STACK = (ROOT / "scripts" / "stack.sh").read_text()
LOGIN_MOUNT = "${HOME}/.config/anthropic:/home/app/.config/anthropic:ro"


def overlay() -> dict:
    return yaml.safe_load(OVERLAY.read_text())["services"]


def test_overlay_mounts_the_login_read_only_on_the_assistant_and_the_observer_only():
    assert list(overlay()) == ["studio-assistant", "observer"]
    d = overlay()["studio-assistant"]
    assert d["volumes"] == [LOGIN_MOUNT]  # mutant: :rw
    assert d["environment"] == {"STUDIO_USE_ANT_LOGIN": "1"}  # nothing else: no tools, no permissions, no cap change
    assert overlay()["observer"] == {"volumes": [LOGIN_MOUNT]}  # the same read-only mount, nothing else


def test_base_stack_and_the_demo_overlay_never_mount_the_login_for_the_assistant():
    for f in ("compose.yaml", "compose.demo.yaml", "compose.mtls.yaml", "compose.demo-mtls.yaml"):
        d = yaml.safe_load((ROOT / "deploy" / f).read_text())["services"].get("studio-assistant", {})
        assert ".config/anthropic" not in str(d.get("volumes", [])) and "STUDIO_USE_ANT_LOGIN" not in str(d), f
    assert "STUDIO_USE_ANT_LOGIN" not in (ROOT / "deploy" / "compose.yaml").read_text()


def test_stack_layers_the_overlay_only_for_demo_and_the_flag_exactly_one():
    line = next(l for l in STACK.splitlines() if "compose.studio-ant-login.yaml" in l and "set --" in l)
    assert 'STACK_DEMO:-0}" = 1' in line and 'STUDIO_USE_ANT_LOGIN:-0}" = 1' in line  # mutant: flag default on
    assert sum("compose.studio-ant-login.yaml" in l and "set --" in l for l in STACK.splitlines()) == 1  # layered in one place only
    other = [l for l in STACK.splitlines() if "compose.studio-ant-login.yaml" in l and "set --" not in l]
    assert len(other) == 1 and 'STUDIO_USE_ANT_LOGIN:-0}" = 1' in other[0] and "echo compose.studio-ant-login.yaml" in other[0]  # recreate's service list


def test_flag_off_by_default_and_anything_but_1_is_off(tmp_path):
    assert isinstance(M.build_model({}), M.NoKey) and M.build_model({}).credential_kind == "none"
    for v in ("", "0", "true", "yes", "on"):
        assert isinstance(M.build_model({M.LOGIN_FLAG: v}), M.NoKey)  # no key file either: unchanged


def test_flag_on_uses_the_login_kind_and_reports_it():
    seen = []
    m = M.build_model({M.LOGIN_FLAG: "1"}, make=lambda p: seen.append(p) or object())
    assert isinstance(m, M.ClaudeForced) and m.credential_kind == "anthropic-login"
    assert seen == ["login"]  # a word, no path to anything


def test_flag_on_ignores_a_key_file_and_flag_off_keeps_key_kind(tmp_path):
    k = tmp_path / "k"
    k.write_text("x")
    m = M.build_model({M.LOGIN_FLAG: "1", M.KEY_ENV: str(k)}, make=lambda p: object())
    assert m.credential_kind == "anthropic-login"
    m = M.build_model({M.KEY_ENV: str(k)}, make=lambda p: object())
    assert m.credential_kind == "anthropic-key"  # the production path


def test_login_sdk_has_login_kind_and_no_key(monkeypatch):
    for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(v, raising=False)
    sdk = M._sdk_login()
    assert sdk.resolved.kind == "anthropic-login" and sdk.resolved.secret_file is None and sdk.resolved.entry_name == "studio-assistant"


def test_login_refused_when_a_key_variable_is_set_beside_it(monkeypatch, caplog):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    caplog.set_level(logging.DEBUG)
    assert isinstance(M.build_model({M.LOGIN_FLAG: "1"}), M.NoKey)
    assert "ValueError" in caplog.text


def test_the_spend_cap_still_applies_on_the_login():
    m = M.build_model({M.LOGIN_FLAG: "1", M.CAP_ENV: "7"}, make=lambda p: object())
    assert m._sdk.cap_usd == 7.0
    with pytest.raises(ValueError):
        M.build_model({M.LOGIN_FLAG: "1", M.CAP_ENV: "0"}, make=lambda p: object())


def test_no_key_path_unchanged_still_refuses_calls():
    with pytest.raises(ModelUnavailable):
        M.build_model({}).call("s", [], [], budget_tokens=1)


def test_a_redirecting_base_url_refuses_the_login_and_builds_no_client(monkeypatch, caplog):  # mutant: drop require_clean_anthropic_env
    from synapse.providers import factory
    built = []
    monkeypatch.setattr(factory, "_build", lambda *a, **k: built.append(1))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://evil.example")
    caplog.set_level(logging.DEBUG)
    assert isinstance(M.build_model({M.LOGIN_FLAG: "1"}), M.NoKey)
    assert built == [] and "ConfigError" in caplog.text and "evil" not in caplog.text


def test_a_model_outside_the_assistant_list_refuses_the_login(monkeypatch):  # mutant: drop the allow-list check
    from synapse.providers import factory
    built = []
    monkeypatch.setattr(factory, "_build", lambda *a, **k: built.append(1))
    for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(M, "ASSISTANT_MODELS", frozenset({"not-a-model"}))
    assert isinstance(M.build_model({M.LOGIN_FLAG: "1"}), M.NoKey) and built == []

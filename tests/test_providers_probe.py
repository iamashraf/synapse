import json
import stat

import pytest

from fake_openai_server import FakeOpenAI, Text
from synapse.providers.__main__ import main
from synapse.providers.capabilities import probe_state, read_probe
from synapse.providers.config import ProvidersConfig
from synapse.providers.factory import make_sdk
from synapse.providers.probe import run_probe
from synapse.providers.registry import Providers

FULL = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "context_window": 32000}


def providers(srv, root, model="fake-model", **caps):
    return Providers(ProvidersConfig.model_validate({"default": "loc", "providers": {"loc": {
        "kind": "openai-compatible", "model": model, "base_url": srv.base_url, "capabilities": caps}}}),
        env={}, root=root)


def test_probe_passes_against_a_full_fake_and_writes_a_mode_600_record(tmp_path):
    with FakeOpenAI() as srv:
        p = providers(srv, tmp_path, **FULL)
        rec = run_probe("loc", p, root=tmp_path)
    assert rec.passed and rec.notes == []
    assert rec.checks == {"streaming": True, "tools": True, "forced_tool": True, "usage": True, "context_window": True,
                          "server_identity": True}
    assert rec.first_token_s is not None and rec.tokens_per_s is not None
    path = tmp_path / "results" / "providers" / "loc.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text())["config_hash"] == rec.config_hash
    assert probe_state("loc", p.cfg.providers["loc"], tmp_path) == "ok"


def test_probe_fails_forced_tool_when_the_server_ignores_tool_choice(tmp_path):
    with FakeOpenAI(honour_tool_choice=False) as srv:
        rec = run_probe("loc", providers(srv, tmp_path, **FULL), root=tmp_path)
    assert not rec.passed and rec.checks["forced_tool"] is False and rec.checks["server_identity"] is True
    assert any(n.startswith("forced_tool:") for n in rec.notes)


def test_probe_fails_tools_when_the_server_does_not_support_them(tmp_path):
    with FakeOpenAI(supports_tools=False) as srv:
        rec = run_probe("loc", providers(srv, tmp_path, **FULL), root=tmp_path)
    assert not rec.passed and rec.checks["tools"] is False and rec.checks["forced_tool"] is False
    assert "ModelRejected" in " ".join(rec.notes) and "SENTINEL" not in " ".join(rec.notes)


def test_probe_detects_a_server_that_cuts_the_context(tmp_path):
    with FakeOpenAI(window_tokens=4096) as srv:
        rec = run_probe("loc", providers(srv, tmp_path, **FULL), root=tmp_path)
    assert not rec.passed and rec.checks["context_window"] is False
    note = next(n for n in rec.notes if n.startswith("context_window:"))
    assert "smaller than declared" in note and "asked about 24000 tokens" in note and "server counted 4096" in note


def test_probe_does_not_test_what_is_not_declared(tmp_path):
    with FakeOpenAI(supports_tools=False) as srv:
        rec = run_probe("loc", providers(srv, tmp_path, streaming=True), root=tmp_path)
        assert [r.get("tools") for r in srv.requests] == [None]  # one streaming request, no tools offered
    assert rec.passed
    assert rec.checks == {"streaming": True, "tools": None, "forced_tool": None, "usage": None, "context_window": None,
                          "server_identity": True}


def test_probe_fails_server_identity_when_the_model_is_not_listed(tmp_path):
    with FakeOpenAI(models=["something-else"]) as srv:
        rec = run_probe("loc", providers(srv, tmp_path, streaming=True), root=tmp_path)
    assert not rec.passed and rec.checks["server_identity"] is False


def test_probe_fails_usage_when_the_server_reports_none(tmp_path):
    from fake_openai_server import NoUsage
    with FakeOpenAI([NoUsage(Text("hi"))]) as srv:  # the first chat request is the usage check
        rec = run_probe("loc", providers(srv, tmp_path, usage="exact"), root=tmp_path)
    assert rec.checks["usage"] is False and not rec.passed


def test_probe_record_goes_stale_when_the_entry_changes(tmp_path):
    with FakeOpenAI() as srv:
        p = providers(srv, tmp_path, **FULL)
        run_probe("loc", p, root=tmp_path)
        assert read_probe("loc", p.cfg.providers["loc"], tmp_path) is not None
        edited = providers(srv, tmp_path, model="other", **FULL)
        assert read_probe("loc", edited.cfg.providers["loc"], tmp_path) is None
        assert probe_state("loc", edited.cfg.providers["loc"], tmp_path) == "stale"


def test_probe_record_makes_the_start_up_check_pass_for_tools(tmp_path):
    with FakeOpenAI() as srv:
        p = providers(srv, tmp_path, **FULL)  # the default entry is loc, so voice and eval.judge resolve to it
        assert "has not been probed" in p.startup_check(["voice"]).reasons("voice")[0]
        run_probe("loc", p, root=tmp_path)
        assert p.startup_check(["voice", "eval.judge"]).failed() == {}


def test_count_tokens_by_probe_returns_prompt_tokens_and_marks_method(tmp_path):
    with FakeOpenAI([Text("ok", 77, 1)]) as srv:
        sdk = make_sdk("eval.judge", registry=providers(srv, tmp_path, **FULL))
        assert sdk.count_method == "probe"
        assert sdk.messages.count_tokens(system="s", tools=[], messages=[{"role": "user", "content": "Hello."}]).input_tokens == 77


def test_probe_cli_prints_and_exits_by_result(tmp_path, capsys):
    with FakeOpenAI(honour_tool_choice=False) as srv:
        assert main(["probe", "loc"], providers=providers(srv, tmp_path, **FULL)) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "forced_tool" in out
    with FakeOpenAI() as srv:
        assert main(["probe", "loc"], providers=providers(srv, tmp_path, **FULL)) == 0
    assert main(["probe", "nope"], providers=providers(srv, tmp_path, **FULL)) == 1


def test_anthropic_entries_are_not_probed(tmp_path):
    from synapse.providers.config import load_config
    with pytest.raises(ValueError):
        run_probe("claude", Providers(load_config(), env={}, root=tmp_path), root=tmp_path)

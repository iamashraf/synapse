import ast
import subprocess
import sys
import types
from pathlib import Path

import anthropic
import pytest

from synapse.evals.client import MODEL, BudgetExceeded, ClaudeClient, ClaudeUnavailable
from synapse.evals.judge import ClaimVerdicts, JudgeError, Verdict, ask_judge
from fake_claude import FakeSDK, api_error, count_reply, status_error, text_reply, tool_reply

REPO = Path(__file__).resolve().parents[1]


def test_default_sdk_has_timeout_and_bounded_retry(monkeypatch):
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update({k: v for k, v in kw.items() if k != "http_client"}) or types.SimpleNamespace(messages=object()))  # http_client: the error-body hook, added by the factory
    ClaudeClient(budget_tokens=1000)
    assert seen =={"timeout": 30.0, "max_retries": 2}


def test_usage_recorded_per_case():
    c = ClaudeClient(10_000, sdk=FakeSDK([text_reply("a", 100, 20), text_reply("b", 50, 5)]))
    c.create("x", model=MODEL, max_tokens=50, messages=[])
    c.create("y", model=MODEL, max_tokens=50, messages=[])
    assert (c.usage["x"].input_tokens, c.usage["y"].output_tokens, c.used) == (100, 5, 175)


def test_budget_reserves_before_the_call():
    sdk = FakeSDK([text_reply("a", 400, 50)] * 5)
    c = ClaudeClient(1000, sdk=sdk)
    c.create("x", model=MODEL, max_tokens=100, messages=[])
    with pytest.raises(BudgetExceeded):
        c.create("x", model=MODEL, max_tokens=500, messages=[])  # 450 + 500 + 400 > 1000
    assert len(sdk.calls) == 1 and c.used <= 1000


def test_transient_error_becomes_unavailable():
    with pytest.raises(ClaudeUnavailable):
        ClaudeClient(1000, sdk=FakeSDK([api_error()])).create("x", model=MODEL, max_tokens=10, messages=[])


@pytest.mark.parametrize("code", [429, 500, 503, 504, 529])
def test_rate_limit_and_server_errors_become_unavailable(code):
    with pytest.raises(ClaudeUnavailable) as e:
        ClaudeClient(1000, sdk=FakeSDK([status_error(code)])).create("x", model=MODEL, max_tokens=10, messages=[])
    assert str(e.value) == type(status_error(code)).__name__ and e.value.__cause__ is None


def test_bad_request_propagates_not_unavailable():
    with pytest.raises(anthropic.BadRequestError):
        ClaudeClient(1000, sdk=FakeSDK([status_error(400)])).create("x", model=MODEL, max_tokens=10, messages=[])


@pytest.mark.parametrize("code", [401, 403, 404])
def test_client_errors_propagate(code):
    with pytest.raises(anthropic.APIStatusError):
        ClaudeClient(1000, sdk=FakeSDK([status_error(code)])).create("x", model=MODEL, max_tokens=10, messages=[])


def test_count_tokens_uses_fixed_user_message():
    sdk = FakeSDK([count_reply(321)])
    assert ClaudeClient(1000, sdk=sdk).count_tokens("sys", [{"name": "t"}]) == 321
    assert sdk.calls[0] == {"model": MODEL, "system": "sys", "tools": [{"name": "t"}],
                            "messages": [{"role": "user", "content": "Hello."}]}


@pytest.mark.parametrize("reply", [
    text_reply('{"verdict":"pass","reason":"ok"}'),
    text_reply('```json\n{"verdict":"pass","reason":"ok"}\n```'),
    tool_reply("record_verdict", {"verdict": "pass", "reason": "ok", "extra": 1}),
    tool_reply("record_verdict", {"verdict": "yes", "reason": "ok"}),
    tool_reply("record_verdict", {"verdict": "pass"}),
    tool_reply("record_verdict", {"verdict": "pass", "reason": "x" * 501}),
    tool_reply("other_tool", {"verdict": "pass", "reason": "ok"}),
    tool_reply("record_verdict", "pass"),
])
def test_malformed_judge_reply_is_judge_error(reply):
    with pytest.raises(JudgeError):
        ask_judge(ClaudeClient(10_000, sdk=FakeSDK([reply])), "x", "record_verdict", Verdict, "p")


def test_wrong_type_in_claim_verdicts_is_judge_error():
    reply = tool_reply("record_verdicts", {"verdicts": [{"index": "0", "supported": True}]})
    with pytest.raises(JudgeError):
        ask_judge(ClaudeClient(10_000, sdk=FakeSDK([reply])), "x", "record_verdicts", ClaimVerdicts, "p")


def test_judge_forces_its_tool():
    sdk = FakeSDK([tool_reply("record_verdict", {"verdict": "pass", "reason": "ok"})])
    assert ask_judge(ClaudeClient(10_000, sdk=sdk), "x", "record_verdict", Verdict, "p").verdict == "pass"
    assert sdk.calls[0]["tool_choice"] == {"type": "tool", "name": "record_verdict"}
    assert sdk.calls[0]["max_tokens"] == 512 and sdk.calls[0]["model"] == MODEL
    assert sdk.calls[0]["tools"][0]["input_schema"] == Verdict.model_json_schema()


def test_judge_outage_propagates():
    with pytest.raises(ClaudeUnavailable):
        ask_judge(ClaudeClient(10_000, sdk=FakeSDK([api_error()])), "x", "record_verdict", Verdict, "p")


def test_default_eval_client_resolves_to_todays_model_and_numbers(monkeypatch):
    seen = {}
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update({k: v for k, v in kw.items() if k != "http_client"}) or types.SimpleNamespace(messages=object()))  # http_client: the error-body hook, added by the factory
    client = ClaudeClient(10)
    assert seen =={"timeout": 30.0, "max_retries": 2}
    # the eval client is the judge role: one tier above the agents' default (deploy/providers.toml claude-judge)
    assert MODEL == "claude-haiku-5-5" and client.model == "claude-sonnet-5-5" and client.count_method == "api"


def banned_uses(source: str) -> set[str]:
    found = set()
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in {
                "eval", "exec", "compile", "__import__"}:
            found.add(n.func.id)
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and (n.value.id, n.attr) in {
                ("os", "system"), ("os", "popen"), ("builtins", "eval"), ("builtins", "exec")}:
            found.add(f"{n.value.id}.{n.attr}")
        if isinstance(n, ast.Import | ast.ImportFrom):
            names = [a.name for a in n.names] + ([n.module] if isinstance(n, ast.ImportFrom) and n.module else [])
            found |= {m.split(".")[0] for m in names} & {"pickle", "subprocess", "marshal", "json_repair"}
        if isinstance(n, ast.Name | ast.Attribute) and getattr(n, "id", getattr(n, "attr", None)) == "literal_eval":
            found.add("literal_eval")
    return found


@pytest.mark.parametrize("src", ["eval('1')", "exec('x=1')", "__import__('os')", "import pickle",
                                 "from subprocess import run", "import os\nos.system('ls')", "import json_repair",
                                 "import ast\nast.literal_eval('1')"])
def test_banned_use_check_catches(src):
    assert banned_uses(src)


def test_no_eval_or_lenient_parser_in_evals_or_prompts():
    files = [*(REPO / "synapse" / "evals").glob("*.py"), *(REPO / "synapse" / "prompts").glob("*.py")]
    assert {p.parent.name for p in files} == {"evals", "prompts"}
    for p in files:
        assert not banned_uses(p.read_text()), p


def test_reserve_uses_create_rule():
    c = ClaudeClient(1000, sdk=FakeSDK([text_reply("a", 400, 50)]))
    c.create("x", model=MODEL, max_tokens=100, messages=[])
    with pytest.raises(BudgetExceeded):
        c.reserve(500)  # 450 + 500 + 400 > 1000, the same overflow as create
    c.reserve(100)  # 450 + 100 + 400 fits


def test_record_adds_usage_and_largest_input():
    c = ClaudeClient(1000, sdk=FakeSDK([]))
    c.record("x", 300, 20)
    c.record("x", 100, 5)
    assert (c.usage["x"].input_tokens, c.usage["x"].output_tokens, c.used) == (400, 25, 425)
    with pytest.raises(BudgetExceeded):
        c.reserve(300)  # 425 + 300 + largest input seen (300) > 1000


def test_remaining():
    c = ClaudeClient(1000, sdk=FakeSDK([text_reply("a", 100, 20)]))
    assert c.remaining == 1000
    c.create("x", model=MODEL, max_tokens=10, messages=[])
    c.record("y", 30, 10)
    assert c.remaining == 840


@pytest.mark.slow  # runs pytest in a subprocess
def test_claude_marker_deselected_by_default(tmp_path):
    f = tmp_path / "test_marked.py"
    f.write_text("import pytest\n\n@pytest.mark.claude\ndef test_live():\n    pass\n")
    cmd = [sys.executable, "-m", "pytest", "-c", "pytest.ini", "--rootdir", ".", "--collect-only", "-q", str(f)]
    out = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=60).stdout
    assert "1 deselected" in out, out
    out = subprocess.run(cmd + ["-m", "claude"], cwd=REPO, capture_output=True, text=True, timeout=60).stdout
    assert "::test_live" in out and "1 test collected" in out, out  # the file is outside rootdir, so the id is bare


def test_budget_counts_cache_tokens():
    from types import SimpleNamespace
    reply = SimpleNamespace(usage=SimpleNamespace(input_tokens=100, cache_read_input_tokens=400,
                                                  cache_creation_input_tokens=50, output_tokens=10))
    c = ClaudeClient(10_000, sdk=FakeSDK([reply]))
    c.create("x", model=MODEL, max_tokens=50, messages=[])
    assert c.used == 560 and c.usage["x"].cache_read_tokens == 400 and c._largest_input == 550

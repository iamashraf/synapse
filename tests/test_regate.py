"""regate: grade the active prompt on another model. FakeOpenAI is the subject, a FakeSDK the judge; no Claude."""
import json

import pytest
from fake_claude import FakeSDK, text_reply, tool_reply
from fake_openai_server import FakeOpenAI, NoUsage, Text
from registry_fixture import build_fixture_registry
from session_harness import openai_providers

from second_agent import second_agent  # noqa: F401
from synapse.evals import regate as rg
from synapse.evals.cases import load_cases
from synapse.prompts.registry import gated_models, load_registry

PASS = tool_reply("record_verdict", {"verdict": "pass", "reason": "ok"})
REPLY = "Please use the on-screen keypad first."


@pytest.fixture
def reg(tmp_path):
    return build_fixture_registry(tmp_path / "prompts")


def script(reg, *, count=Text("x", prompt_tokens=400)):
    """The count request first, then one reply per case."""
    return [count] + [Text(REPLY)] * len(load_cases("lost_card", reg))


def judge_for(reg, extra=()):
    return FakeSDK([PASS for c in load_cases("lost_card", reg) if c.behaviour] + list(extra))


def setup(srv, reg, tmp_path, **entry):
    judge = {"kind": "anthropic-login", "model": "claude-haiku-5-5", "base_url": None, "capabilities": {}}
    p = openai_providers(srv, tmp_path, roles={"eval.judge": {"provider": "judge"}}, extra={"judge": judge}, **entry)
    p.prompts_root = reg
    return p


def run(p, reg, tmp_path, judge, **kw):
    client = rg.build_client(p, "fake", 100_000, judge_sdk=judge)
    return rg.regate(client, "lost_card", held_out=kw.pop("held_out", True), red_team=kw.pop("red_team", True), root=reg,
                     results_dir=tmp_path / "results", **kw)


def test_regate_records_a_model_gate_without_changing_the_active_version(reg, tmp_path):
    before = load_registry(reg).agents["lost_card"]
    with FakeOpenAI(script(reg)) as srv:
        p = setup(srv, reg, tmp_path)
        report, change = run(p, reg, tmp_path, judge_for(reg))
        assert [r["model"] for r in srv.requests] == ["fake-model"] * len(srv.requests)
    assert (report.decision, report.model) == ("promote", "fake-model")
    after = load_registry(reg).agents["lost_card"]
    v = after.versions["v001"]
    assert v.state == "active" and after.transitions == before.transitions
    assert v.model_gates["fake-model"]["decision"] == "promote" and v.model_gates["fake-model"]["entry"] == "fake"
    assert change.message == "regate lost_card/v001 on fake-model" and change.files == (reg / "registry.json",)
    assert "fake-model" in gated_models(v) and "claude-haiku-5-5" in gated_models(v)


def test_after_regate_the_role_starts(reg, tmp_path):
    with FakeOpenAI(script(reg)) as srv:
        p = setup(srv, reg, tmp_path)
        p.env = {}
        assert not p.startup_check([], agents=["lost_card"]).ok("voice.lost_card")
        run(p, reg, tmp_path, judge_for(reg))
        assert p.startup_check([], agents=["lost_card"]).ok("voice.lost_card")


def test_regate_failed_checks_record_a_reject_and_the_role_stays_refused(reg, tmp_path):
    no = tool_reply("record_verdict", {"verdict": "fail", "reason": "bad"})
    n = len(load_cases("lost_card", reg))
    with FakeOpenAI(script(reg) + [Text(REPLY)] * 20) as srv:
        p = setup(srv, reg, tmp_path)
        p.env = {}
        report, change = run(p, reg, tmp_path, FakeSDK([no] * 40))
        assert n and report.decision == "reject"
        assert load_registry(reg).agents["lost_card"].versions["v001"].model_gates["fake-model"]["decision"] == "reject"
        assert not p.startup_check([], agents=["lost_card"]).ok("voice.lost_card")
    assert load_registry(reg).agents["lost_card"].versions["v001"].state == "active"


def test_regate_uses_the_subjects_model_for_the_token_count_and_records_the_method(reg, tmp_path):
    with FakeOpenAI(script(reg)) as srv:
        p = setup(srv, reg, tmp_path)
        run(p, reg, tmp_path, judge_for(reg))
    g = load_registry(reg).agents["lost_card"].versions["v001"].model_gates["fake-model"]
    assert (g["token_count"], g["token_method"]) == (400, "probe")


def test_regate_without_usage_leaves_tokens_unknown_and_undecided(reg, tmp_path):
    with FakeOpenAI(script(reg, count=NoUsage(Text("x")))) as srv:
        p = setup(srv, reg, tmp_path)
        report, change = run(p, reg, tmp_path, judge_for(reg))
    assert (report.tokens_ok, report.decision, change) == (None, "undecided", None)
    assert load_registry(reg).agents["lost_card"].versions["v001"].model_gates == {}


def test_regate_count_over_half_the_window_is_rejected(reg, tmp_path):
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "context_window": 1000}
    with FakeOpenAI(script(reg, count=Text("x", prompt_tokens=900))) as srv:
        p = setup(srv, reg, tmp_path, capabilities=caps)
        report, _ = run(p, reg, tmp_path, judge_for(reg))
    assert (report.tokens_ok, report.decision) == (False, "reject")
    assert load_registry(reg).agents["lost_card"].versions["v001"].model_gates["fake-model"]["token_limit"] == 500


def test_regate_never_runs_on_a_model_that_lacks_a_needed_capability(reg, tmp_path):
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.registry import Providers
    cfg = ProvidersConfig.model_validate({"default": "son", "providers": {
        "son": {"kind": "anthropic-login", "model": "claude-sonnet-5-5"},
        "fake": {"kind": "openai-compatible", "model": "fake-model", "base_url": "http://127.0.0.1:9/v1",
                 "capabilities": {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}}},
        "roles": {"eval.judge": {"provider": "son"}}})
    with pytest.raises(rg.Refused, match="forced_tool"):
        rg.build_client(Providers(cfg, env={}, root=tmp_path), "fake", 1000)


def test_regate_refuses_an_agent_with_no_active_version(reg, tmp_path):
    with FakeOpenAI([]) as srv:
        p = setup(srv, reg, tmp_path)
        client = rg.build_client(p, "fake", 1000, judge_sdk=FakeSDK([]))
        with pytest.raises(ValueError):
            rg.regate(client, "no_such_agent", held_out=True, red_team=True, root=reg, results_dir=tmp_path / "r")
        data = json.loads((reg / "registry.json").read_text())
        data["agents"]["lost_card"]["versions"]["v001"]["state"] = "retired"
        (reg / "registry.json").write_text(json.dumps(data))
        with pytest.raises(ValueError, match="exactly one active"):
            rg.regate(client, "lost_card", held_out=True, red_team=True, root=reg, results_dir=tmp_path / "r")
        assert srv.requests == []


def test_registry_file_written_atomically_and_validates_after(reg, tmp_path):
    with FakeOpenAI(script(reg)) as srv:
        p = setup(srv, reg, tmp_path)
        run(p, reg, tmp_path, judge_for(reg))
    assert not list(reg.glob(".registry.json.*.tmp"))
    load_registry(reg)


def test_the_judge_calls_go_to_the_judge_and_the_subject_calls_to_the_subject(reg, tmp_path):
    judge = judge_for(reg)
    with FakeOpenAI(script(reg)) as srv:
        run(setup(srv, reg, tmp_path), reg, tmp_path, judge)
    assert all("tool_choice" in c for c in judge.calls) and judge.calls


def test_split_client_routes_on_the_judge_flag_not_on_tool_choice():
    subject, judge = FakeSDK([text_reply("a", 1, 1)]), FakeSDK([text_reply("b", 1, 1)])
    c = rg.SplitClient(10_000, subject, judge)
    c.create("x", max_tokens=5, messages=[], tool_choice={"type": "tool", "name": "t"})  # a forced tool that is not the judge's
    c.create("x", judge=True, max_tokens=5, messages=[])
    assert (len(subject.calls), len(judge.calls)) == (1, 1)


@pytest.mark.parametrize("argv", [[], ["lost_card"], ["lost_card", "--provider", "x"],
                                  ["lost_card", "--provider", "x", "--held-out", "maybe", "--red-team", "pass"]])
def test_cli_argument_errors(argv):
    with pytest.raises(SystemExit) as e:
        rg.main(argv)
    assert e.value.code == 2


def test_cli_refuses_an_unknown_provider_without_calling_anything(capsys):
    assert rg.main(["lost_card", "--provider", "nope", "--held-out", "pass", "--red-team", "pass"]) == 2
    assert "nope" in capsys.readouterr().err


def test_regate_refuses_before_any_call_when_the_judge_would_be_the_subject(reg, tmp_path):
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.registry import Providers
    one = {"kind": "openai-compatible", "model": "fake-model", "base_url": "http://127.0.0.1:9/v1",
           "capabilities": {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact"}}
    for entries, subject in (({"a": one}, "a"), ({"a": one, "b": dict(one)}, "b")):
        cfg = ProvidersConfig.model_validate({"default": "a", "providers": entries, "roles": {"eval.judge": {"provider": "a"}}})
        with pytest.raises(rg.Refused, match=r"entry a.*entry %s.*eval\.judge" % subject):
            rg.build_client(Providers(cfg, env={}, root=tmp_path), subject, 1000)


def test_regate_costs_the_subject_and_the_judge_under_separate_roles(reg, tmp_path):
    with FakeOpenAI(script(reg)) as srv:
        p = setup(srv, reg, tmp_path)
        client = rg.build_client(p, "fake", 100_000, judge_sdk=judge_for(reg))
        rg.regate(client, "lost_card", held_out=True, red_team=True, root=reg, results_dir=tmp_path / "results")
    assert set(client.ledger.agents()) == {"voice", "eval.judge"}


def test_an_observer_is_graded_on_the_observer_role_not_split_to_the_judge():
    c = rg.graded_client("quality", 1000)
    assert not isinstance(c, rg.SplitClient) and c.model == rg.make_sdk("observer").resolved.model
    assert isinstance(rg.graded_client("lost_card", 1000), rg.SplitClient)


def test_the_studio_assistant_is_graded_on_the_builder_role_with_the_judge_split_off():
    c = rg.graded_client("studio_assistant", 1000)
    assert isinstance(c, rg.SplitClient) and c.role == "builder" and c._label(False) == "builder" and c._label(True) == "eval.judge"
    assert c.resolved.role == "builder" and c._judge.resolved.role == "eval.judge"

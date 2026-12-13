"""Batch execution of the judge phase of the agent eval, driven by a fake batches client. No network."""
import logging
from types import SimpleNamespace

import pytest

from synapse.evals.client import ClaudeClient, ClaudeUnavailable
from synapse.providers import batch as batch_mod
from synapse.providers.capabilities import effective
from synapse.providers.config import ProviderEntry
from synapse.studio import agent_eval
from synapse.studio.load_agent import seed_activeset


def _msg(verdict="pass"):
    block = SimpleNamespace(type="tool_use", name="record_verdict", id="t", input={"verdict": verdict, "reason": "r"})
    return SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=2, output_tokens=3), stop_reason="tool_use")


class FakeBatches:
    """`plan` maps a custom_id to a result type; the rest succeed. `polls_before_end` in_progress polls come first."""

    def __init__(self, plan=None, polls_before_end=1, drop=(), reverse=True):
        self.plan, self.polls, self.drop, self.reverse = plan or {}, polls_before_end, set(drop), reverse
        self.created, self.cancelled, self.retrieved = [], [], 0

    def create(self, requests):
        self.created.append(requests)
        return SimpleNamespace(id="msgbatch_1")

    def retrieve(self, bid):
        self.retrieved += 1
        return SimpleNamespace(processing_status="in_progress" if self.retrieved <= self.polls else "ended")

    def cancel(self, bid):
        self.cancelled.append(bid)

    def results(self, bid):
        rows = []
        for r in self.created[-1]:
            cid = r["custom_id"]
            if cid in self.drop:
                continue
            kind = self.plan.get(cid, "succeeded")
            res = SimpleNamespace(type=kind, message=_msg(self.verdict(r)) if kind == "succeeded" else None)
            rows.append(SimpleNamespace(custom_id=cid, result=res))
        return iter(rows[::-1] if self.reverse else rows)

    def verdict(self, r):
        return "fail" if "BAD" in r["params"]["messages"][0]["content"] else "pass"


def _entry(kind):
    return ProviderEntry(kind=kind, model="claude-sonnet-5-5", base_url="http://localhost:1/v1" if kind == "openai-compatible" else None,
                         secret_file="/k" if kind in ("anthropic-key", "openai") else None)


@pytest.mark.parametrize("kind,has", [("anthropic-key", True), ("anthropic-login", False), ("openai", False), ("openai-compatible", False)])
def test_batch_is_a_capability_only_an_anthropic_key_has(kind, has):
    assert effective(_entry(kind)).has("batch") is has


def run_batch(fb, reqs, deadline_s=100.0, clock=None):
    t = [0.0]
    return batch_mod.run_batch(fb, reqs, poll_s=10.0, deadline_s=deadline_s, sleep=lambda s: t.__setitem__(0, t[0] + s),
                               clock=clock or (lambda: t[0]))


REQS = {"a": {"model": "m", "messages": [{"role": "user", "content": "x"}]},
        "b": {"model": "m", "messages": [{"role": "user", "content": "BAD"}]},
        "c": {"model": "m", "messages": [{"role": "user", "content": "z"}]}}


def test_results_map_back_by_custom_id_whatever_the_order():
    got = run_batch(FakeBatches(), REQS)
    assert list(got) == ["a", "b", "c"]
    assert got["b"].content[0].input["verdict"] == "fail" and got["a"].content[0].input["verdict"] == "pass"


@pytest.mark.parametrize("kind", ["errored", "expired", "canceled"])
def test_a_failed_item_is_typed_and_the_others_still_return(kind):
    got = run_batch(FakeBatches({"b": kind}), REQS)
    assert isinstance(got["b"], ClaudeUnavailable) and kind in str(got["b"])
    assert not isinstance(got["a"], Exception) and not isinstance(got["c"], Exception)


def test_an_id_the_provider_never_returned_is_missing_never_dropped():
    got = run_batch(FakeBatches(drop={"c"}), REQS)
    assert isinstance(got["c"], ClaudeUnavailable) and "missing" in str(got["c"])


def test_the_deadline_cancels_the_batch_and_every_item_is_expired():
    fb = FakeBatches(polls_before_end=10**6)
    got = run_batch(fb, REQS, deadline_s=35.0)
    assert fb.cancelled == ["msgbatch_1"]
    assert set(got) == set(REQS) and all(isinstance(v, ClaudeUnavailable) and "deadline" in str(v) for v in got.values())


def test_the_audit_log_names_the_count_and_ids_not_the_content(caplog):
    with caplog.at_level(logging.INFO):
        run_batch(FakeBatches(), REQS)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "msgbatch_1" in text and "3" in text and "BAD" not in text


# ---- the eval path ----

class Sdk:
    """A judge SDK: create answers one by one, batches answers together."""

    def __init__(self, fb=None, bad="\0", capable=True):
        self.messages, self.bad, self.single = self, bad, 0
        self.batches = fb
        self.resolved = SimpleNamespace(model="judge-m", capabilities=SimpleNamespace(has=lambda n: capable and n == "batch"))

    def create(self, **kw):
        self.single += 1
        return _msg("fail" if self.bad in kw["messages"][0]["content"] else "pass")

    def batch_params(self, kw):
        return {**kw, "model": "judge-m"}


class AgentSdk:
    def __init__(self):
        self.messages = self

    def create(self, **kw):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Please use the keypad.")],
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1), stop_reason="end_turn")


def scenarios(judge_sdk, batch, name="lost_card"):
    rec = agent_eval.pin_record(name, seed_activeset())
    return agent_eval.run_scenarios(name, rec, agent=ClaudeClient(10**9, AgentSdk(), role="voice"),
                                    judge=ClaudeClient(10**9, judge_sdk), batch=batch)


def test_flag_off_judges_one_call_at_a_time_exactly_as_before():
    sdk = Sdk(FakeBatches())
    got = scenarios(sdk, batch=False)
    n = sum(len(v) for k, v in got.items() if not k.startswith("red_team:"))
    assert sdk.single >= n and not sdk.batches.created


def test_flag_on_sends_every_trial_judgement_in_one_batch():
    sdk = Sdk(FakeBatches(polls_before_end=0))
    fb = sdk.batches
    got = scenarios(sdk, batch=True)
    plain = [t for k, v in got.items() if not k.startswith("red_team:") for t in v]
    assert len(fb.created) == 1 and len(fb.created[0]) == len(plain)
    assert all(t["pass"] and t["verdict"] == "pass" and t["tokens"]["judge"] == 5 for t in plain)


def test_an_unbatched_judge_falls_back_to_the_single_path():
    sdk = Sdk(FakeBatches(), capable=False)
    got = scenarios(sdk, batch=True)
    assert not sdk.batches.created and sdk.single and all(t["pass"] for k, v in got.items() for t in v if not k.startswith("red_team:"))


def test_a_failed_batch_item_leaves_its_trial_ungraded_and_never_a_pass():
    fb = FakeBatches()
    sdk = Sdk(fb)
    got_ids = []
    orig = fb.create

    def create(requests):
        got_ids.extend(r["custom_id"] for r in requests)
        fb.plan[requests[0]["custom_id"]] = "expired"
        return orig(requests)
    fb.create = create
    got = scenarios(sdk, batch=True)
    bad = [t for k, v in got.items() for t in v if t.get("ungraded")]
    assert len(bad) == 1 and bad[0]["pass"] is False and bad[0]["verdict"] is None
    assert len(set(got_ids)) == len(got_ids)

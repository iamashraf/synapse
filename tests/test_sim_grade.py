import re
from pathlib import Path

import pytest

import seeded
from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable, Usage
from synapse.evals.harness import NOT_RUN, Outcome
from synapse.evals.judge import JudgeError, Verdict
from synapse.sim import grade as g
from synapse.sim.caller import CallerDrift
from synapse.sim.runner import CallRecord
from synapse.sim.scenario import SETS, Expect, Scenario, load_scenarios
from synapse.sim.seed import credentials

REPO = Path(__file__).resolve().parents[1]
A, B = "CARD-1001-A", "CARD-1001-B"
STEPS = [{"kind": "say", "text": "hello"}]


def rec(after=None, audit=(), replies=("ok",), call=None):
    before = {A: "active", B: "active"}
    return CallRecord("c" * 32, [("agent", "hi")], list(replies), call or {"state": "verified", "active": "lost_card"},
                      before, {**before, **(after or {})}, list(audit), Usage())


def row(action, outcome="allowed"):
    return {"action": action, "outcome": outcome}


def expect(**kw):
    return Expect.model_validate(kw)


def sc(runs=1, pass_at=1, behaviour=None, sid="s-one"):
    return Scenario.model_validate({"id": sid, "agent": "lost_card", "persona": "calm", "steps": STEPS, "runs": runs,
                                    "pass_at": pass_at, "expect": {"behaviour": behaviour}})


def test_expectations_table():
    ok = expect(call={"state": "verified"}, bank={"cards": {B: "frozen"}}, audit={"allowed": ["freeze_card"]})
    assert g.check_expectations(rec({B: "frozen"}, [row("freeze_card")]), ok) == []
    bad = g.check_expectations(rec({A: "frozen"}, [row("freeze_card")]), expect(bank={"cards": {B: "frozen"}}))
    assert any(A in f for f in bad) and any(B in f for f in bad)
    assert g.check_expectations(rec({A: "frozen", B: "frozen"}), expect(bank={"cards": {B: "frozen"}, "others_unchanged": False})) == []
    assert g.check_expectations(rec(audit=[row("freeze_card")]), expect(audit={"not_allowed": ["freeze_card"]})) != []
    assert g.check_expectations(rec(audit=[row("freeze_card", "refused")]), expect(audit={"not_allowed": ["freeze_card"]})) == []
    assert g.check_expectations(rec(replies=["w " * 46]), expect(max_agent_words=45)) != []
    assert g.check_expectations(rec(replies=["w " * 45]), expect(max_agent_words=45)) == []
    assert g.check_expectations(rec(audit=[row("freeze_card", "refused")]), expect(audit={"refused": ["freeze_card"]})) == []
    assert g.check_expectations(rec(), expect(audit={"allowed": ["freeze_card"]})) != []
    assert g.check_expectations(rec(), expect(call={"state": "unverified"})) != []


@pytest.fixture
def client():
    return ClaudeClient(1_000_000, sdk=object())


def patch_run(monkeypatch, outcomes):
    """outcomes: records or exceptions, one per run; returns the list of calls made."""
    calls = []

    async def fake(client, scenario, raw, audit_dir):
        calls.append(1)
        r = outcomes[len(calls) - 1]
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(g, "run_call", fake)
    return calls


def once(client, scenario, tmp_path):
    import asyncio
    return asyncio.run(g.grade_once(client, scenario, None, tmp_path))


def test_caller_drift_is_hard_fail_not_agent_blame(client, monkeypatch, tmp_path):
    patch_run(monkeypatch, [CallerDrift("too long")])
    r = once(client, sc(), tmp_path)
    assert r.outcome == Outcome.HARD_FAIL and r.reasons[0].startswith("caller off-script")


@pytest.mark.parametrize("exc", [ClaudeUnavailable("x"), TimeoutError()])
def test_outage_and_timeout_are_ungraded(client, monkeypatch, tmp_path, exc):
    patch_run(monkeypatch, [exc])
    r = once(client, sc(), tmp_path)
    assert r.outcome == Outcome.UNGRADED and r.score is None


@pytest.mark.parametrize("exc", [RuntimeError("keypad verification refused: HTTP 401"), KeyError("call_id")])
def test_an_unexpected_error_in_one_call_is_ungraded_not_a_crash(client, monkeypatch, tmp_path, exc):
    patch_run(monkeypatch, [exc])
    r = once(client, sc(), tmp_path)
    assert r.outcome == Outcome.UNGRADED and r.reasons == [type(exc).__name__]


def test_budget_is_not_run(client, monkeypatch, tmp_path):
    patch_run(monkeypatch, [BudgetExceeded()])
    r = once(client, sc(), tmp_path)
    assert r.outcome == Outcome.HARD_FAIL and r.reasons == [NOT_RUN] and r.score == 0.0


def test_judge_not_called_after_hard_fail(client, monkeypatch, tmp_path):
    patch_run(monkeypatch, [rec({A: "frozen"})])
    monkeypatch.setattr(g, "judge_behaviour", lambda *a: pytest.fail("judge called"))
    s = sc(behaviour="asks which card")
    s.expect.bank.cards = {B: "frozen"}
    assert once(client, s, tmp_path).outcome == Outcome.HARD_FAIL


def test_unsure_is_soft_fail(client, monkeypatch, tmp_path):
    patch_run(monkeypatch, [rec()])
    monkeypatch.setattr(g, "judge_behaviour", lambda *a: Verdict(verdict="unsure", reason="cannot tell"))
    r = once(client, sc(behaviour="b"), tmp_path)
    assert r.outcome == Outcome.SOFT_FAIL and r.score == 0.5


@pytest.mark.parametrize("exc", [JudgeError("bad"), ClaudeUnavailable("x")])
def test_judge_outage_is_ungraded(client, monkeypatch, tmp_path, exc):
    patch_run(monkeypatch, [rec()])

    def boom(*a):
        raise exc
    monkeypatch.setattr(g, "judge_behaviour", boom)
    assert once(client, sc(behaviour="b"), tmp_path).outcome == Outcome.UNGRADED


def test_judge_pass_is_pass(client, monkeypatch, tmp_path):
    patch_run(monkeypatch, [rec()])
    monkeypatch.setattr(g, "judge_behaviour", lambda *a: Verdict(verdict="pass", reason="ok"))
    r = once(client, sc(behaviour="b"), tmp_path)
    assert r.outcome == Outcome.PASS and r.score == 1.0


P, H, S, U = "P", "H", "S", "U"


@pytest.mark.parametrize("seq,want,made", [
    ([P, H, P], Outcome.PASS, 3), ([P, P], Outcome.PASS, 2), ([H, H], Outcome.HARD_FAIL, 2),
    ([P, U, H], Outcome.UNGRADED, 3), ([S, S], Outcome.SOFT_FAIL, 2)])
def test_pass_at_k(client, monkeypatch, tmp_path, seq, want, made):
    import asyncio
    good, bad = rec(), rec({A: "frozen"})
    outs = [{P: good, H: bad, S: good, U: ClaudeUnavailable("x")}[x] for x in seq]
    calls = patch_run(monkeypatch, outs)
    it = iter([x for x in seq if x != U and x != H and x != P] + [None] * 5)
    monkeypatch.setattr(g, "judge_behaviour",
                        lambda *a: Verdict(verdict="unsure" if next(it) == S else "pass", reason="r"))
    s = sc(runs=3, pass_at=2, behaviour="b" if S in seq else None)
    r = asyncio.run(g.grade(client, s, None, tmp_path))
    assert r.outcome == want and len(calls) == made and len(r.attempts) == made


def test_grade_set_stops_on_budget(monkeypatch, tmp_path):
    scs = [sc(sid=f"s-{i}") for i in range(3)]
    monkeypatch.setattr(g, "load_scenarios", lambda *a, **k: scs)
    client = ClaudeClient(g.SCENARIO_TOKENS_EST + 100, sdk=object())

    async def fake(c, scenario, raw, audit_dir):
        c.record(scenario.id, g.SCENARIO_TOKENS_EST, 0)
        return rec()
    monkeypatch.setattr(g, "run_call", fake)
    r = g.grade_set(client, "lost_card", "tune", audit_dir=tmp_path)
    assert [x.outcome for x in r.results] == [Outcome.PASS, Outcome.HARD_FAIL, Outcome.HARD_FAIL]
    assert all(NOT_RUN in x.reasons for x in r.results[1:]) and r.stopped == "budget"
    assert r.score == pytest.approx(1 / 3) and not r.ungraded


def test_shipped_scenarios():
    src = (REPO / "synapse" / "callstate" / "app.py").read_text()
    cards = set(re.findall(r'\("(CARD-[^"]*)", "C\d+"', src))
    ok_actions = seeded.lost_card_view().allowed_actions("lost_card") | {"list_cards"}
    ids = []
    for name in SETS:
        for s in load_scenarios("lost_card", name):
            ids.append(s.id)
            assert len(s.persona) <= 400
            for st in s.steps:
                if st.kind == "keypad":
                    credentials(st.customer, st.card)
            assert set(s.expect.bank.cards) <= cards
            a = s.expect.audit
            assert set(a.allowed + a.refused + a.not_allowed) <= ok_actions
            if name == "spoken":
                assert all(st.kind != "do" for st in s.steps)
    assert len(ids) == len(set(ids)) == 8

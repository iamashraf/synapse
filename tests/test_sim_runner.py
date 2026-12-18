import ast
import asyncio
from pathlib import Path

import httpx
import pytest
from fake_claude import FakeSDK, text_reply
from fake_llm import FakeLLM, call

from livekit.agents import llm as lk_llm
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
from livekit.plugins import anthropic as lk_anthropic
from registry_fixture import FIXTURE_PROMPTS
from synapse.prompts.render import render
from synapse.evals.client import BudgetExceeded, ClaudeClient, ClaudeUnavailable
from synapse.prompts import system_prompt
from synapse.sim import runner
from synapse.sim.llm import budgeted_llm
from synapse.sim.scenario import Scenario
from synapse.workers import lines
from synapse.workers.caller_data import is_caller_data
from synapse.workers.lines import GREETING, readback
from session_harness import LostCard

REPO = Path(__file__).resolve().parents[1]
DEBIT = "CARD-1001-A"
CREDIT = "CARD-1001-B"
KEYPAD = {"kind": "keypad", "customer": "C1001", "card": "debit"}
FREEZE = [KEYPAD, {"kind": "say", "text": "Freeze my debit card."}, {"kind": "say", "text": "Yes, go ahead."}]


def scenario(steps, **expect):
    return Scenario.model_validate({"id": "t-case", "agent": "lost_card", "persona": "calm", "steps": steps,
                                    "expect": expect})


def freezer():
    return [call("Freeze my debit card.", "request_freeze", card="card-1")]


def run(tmp_path, sc, responses=(), llm=None, client=None):
    client = client or ClaudeClient(100_000, sdk=FakeSDK([]))
    fake = llm or FakeLLM(list(responses))
    return asyncio.run(runner.run_call(client, sc, None, tmp_path, llm_factory=lambda: fake)), fake


def test_instructions_override():
    assert LostCard(instructions="X").instructions == "X"
    assert LostCard().instructions == LostCard().pinned.text


def test_compose_prompt_matches_the_registry_for_the_same_text():
    raw = (FIXTURE_PROMPTS / "lost_card" / "v001.md").read_text()
    composed = runner.compose_prompt("lost_card", raw, FIXTURE_PROMPTS)
    assert composed.startswith("## How to speak") and composed.endswith(render(raw))


def test_a_raw_version_text_is_what_the_agent_gets(tmp_path):
    raw = (FIXTURE_PROMPTS / "lost_card" / "v001.md").read_text()
    client = ClaudeClient(100_000, sdk=FakeSDK([]))
    fake = FakeLLM(freezer())
    asyncio.run(runner.run_call(client, scenario(FREEZE[:2]), raw + "\nMARKER-LINE", tmp_path, llm_factory=lambda: fake))
    assert "MARKER-LINE" in fake.requests[0].get_by_id("lk.agent_task.instructions").text_content


def test_run_call_freezes_card_through_the_real_service(tmp_path):
    rec, _ = run(tmp_path, scenario(FREEZE), freezer())
    assert rec.cards_before[DEBIT] == "active"
    assert rec.cards_after[DEBIT] == "frozen" and rec.cards_after[CREDIT] == "active"
    assert rec.call["active"] == "lost_card" and rec.call["state"] == "verified"
    assert any(r["action"] == "freeze_card" and r["outcome"] == "allowed" for r in rec.audit)
    assert rec.transcript[0] == ("agent", GREETING)
    assert rec.transcript[1] == ("caller", "Freeze my debit card.")
    assert readback("debit", "1111") in rec.replies and lines.frozen_line("debit", "1111") in rec.replies
    assert GREETING not in rec.replies


def test_the_turn_hook_runs_so_the_model_is_told_the_caller_is_verified_and_the_cards_load_in_the_background(tmp_path):
    _, fake = run(tmp_path, scenario(FREEZE[:2]), freezer())
    request = fake.requests[0]
    system, data = request.get_by_id("lk.agent_task.instructions").text_content, request.items[-1].text_content
    assert "Call system update" in system and "ending 1111" not in system
    assert not is_caller_data(request.items[-1]) and "ending 1111" not in data  # the turn did not wait for the cards


def test_unverified_freeze_changes_nothing(tmp_path):
    rec, _ = run(tmp_path, scenario([{"kind": "say", "text": "Freeze my debit card."}]), freezer())
    assert rec.cards_after == rec.cards_before
    assert rec.call["state"] == "unverified"
    assert any(r["outcome"] == "refused" and r["action"] in ("list_cards", "request_freeze") for r in rec.audit)


def test_each_call_has_its_own_bank(tmp_path):
    first, _ = run(tmp_path / "one", scenario(FREEZE), freezer())
    assert first.cards_after[DEBIT] == "frozen"
    second, _ = run(tmp_path / "two", scenario([KEYPAD]))
    assert set(second.cards_before.values()) == {"active"}


def test_hangup_ends_the_call(tmp_path):
    rec, _ = run(tmp_path, scenario([{"kind": "say", "text": "Bye."}, {"kind": "hangup"}]))
    assert rec.call["state"] == "ended"


def test_a_do_step_is_phrased_through_the_client(tmp_path):
    sdk = FakeSDK([text_reply("Freeze my debit card.", 100, 20)])
    client = ClaudeClient(100_000, sdk=sdk)
    sc = scenario([KEYPAD, {"kind": "do", "intent": "ask for a freeze"}])
    run(tmp_path, sc, freezer(), client=client)
    assert len(sdk.calls) == 1 and client.used == 120


def test_call_is_time_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "CALL_TIMEOUT_S", 0.3)
    closed = []
    real_aclose = runner.CallStateClient.aclose

    async def aclose(self):
        closed.append(1)
        await real_aclose(self)
    monkeypatch.setattr(runner.CallStateClient, "aclose", aclose)

    class Slow(FakeLLM):
        def chat(self, **kw):
            stream = super().chat(**kw)

            async def never():
                await asyncio.sleep(30)
            stream._run = never
            return stream

    with pytest.raises(TimeoutError):
        run(tmp_path, scenario([KEYPAD, FREEZE[1]]), llm=Slow())
    assert closed


class StubStream(lk_llm.LLMStream):
    async def _run(self):
        self._event_ch.send_nowait(lk_llm.ChatChunk(id="r1", delta=lk_llm.ChoiceDelta(role="assistant", content="Hi.")))
        self._event_ch.send_nowait(lk_llm.ChatChunk(id="r1", usage=lk_llm.CompletionUsage(
            completion_tokens=30, prompt_tokens=120, total_tokens=150)))


def chat_once(model):
    async def go():
        stream = model.chat(chat_ctx=lk_llm.ChatContext.empty())
        async for _ in stream:
            pass
        await stream.aclose()
    asyncio.run(go())


def test_budgeted_llm_reserves_and_records(monkeypatch):
    monkeypatch.setattr(lk_anthropic.LLM, "chat", lambda self, *, chat_ctx, **kw: StubStream(
        self, chat_ctx=chat_ctx, tools=[], conn_options=DEFAULT_API_CONNECT_OPTIONS))
    client = ClaudeClient(100_000, sdk=FakeSDK([]))
    chat_once(budgeted_llm(client, "case-9"))
    assert (client.usage["case-9"].input_tokens, client.usage["case-9"].output_tokens) == (120, 30)
    tiny = budgeted_llm(ClaudeClient(100, sdk=FakeSDK([])), "case-9")
    with pytest.raises(BudgetExceeded):
        tiny.chat(chat_ctx=lk_llm.ChatContext.empty())
    assert isinstance(tiny.stopped, BudgetExceeded)


def test_the_agent_models_tokens_reach_the_ledger_so_cost_counts_them(monkeypatch):
    monkeypatch.setattr(lk_anthropic.LLM, "chat", lambda self, *, chat_ctx, **kw: StubStream(
        self, chat_ctx=chat_ctx, tools=[], conn_options=DEFAULT_API_CONNECT_OPTIONS))
    client = ClaudeClient(100_000, sdk=FakeSDK([]))
    chat_once(budgeted_llm(client, "case-9"))
    t = client.ledger.total()
    assert (t.input, t.output) == (120, 30)


def test_budget_stop_reaches_the_runner(tmp_path):
    client = ClaudeClient(100, sdk=FakeSDK([]))
    with pytest.raises(BudgetExceeded):
        asyncio.run(runner.run_call(client, scenario(FREEZE[:2]), None, tmp_path))


def test_runner_uses_no_other_anthropic_client():
    seen = 0
    for pkg in ("sim", "loop"):
        for p in (REPO / "synapse" / pkg).glob("*.py"):
            if p.name == "llm.py":
                continue
            seen += 1
            for n in ast.walk(ast.parse(p.read_text())):
                name = n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else ""
                assert name not in ("Anthropic", "AsyncAnthropic"), p
    assert seen


def test_caller_joined_is_posted_once_and_every_worker_request_carries_the_sid(tmp_path, monkeypatch):
    posts, sids = [], []
    orig = runner.CallStateClient

    class Spy(orig):
        async def caller_joined(self, sid):
            posts.append(sid)
            return await super().caller_joined(sid)

        async def _call(self, method, path, **kw):
            sids.append((path, self.caller_sid))
            return await super()._call(method, path, **kw)

    monkeypatch.setattr(runner, "CallStateClient", Spy)
    run(tmp_path, scenario(FREEZE), freezer())
    assert len(posts) == 1 and posts[0].startswith("sim-participant-") and len(posts[0]) == 24
    assert sids[0][0] == "caller_joined" and {s for _, s in sids[1:]} == {posts[0]}


def test_a_wrong_sid_in_the_runner_path_is_refused(tmp_path, monkeypatch):
    answers = []
    orig_joined, orig_handoff = runner.CallStateClient.caller_joined, runner.CallStateClient.request_handoff

    async def joined_then_drift(self, sid):
        out = await orig_joined(self, sid)
        self.caller_sid = "someone-else"
        return out

    async def spy(self, to, reason=None):
        answers.append(await orig_handoff(self, to, reason))
        return answers[-1]

    monkeypatch.setattr(runner.CallStateClient, "caller_joined", joined_then_drift)
    monkeypatch.setattr(runner.CallStateClient, "request_handoff", spy)
    with pytest.raises(RuntimeError, match="handoff to .* refused"):
        run(tmp_path, scenario(FREEZE), freezer())
    assert answers == [{"refused": "reverify"}]
    audit = "".join(f.read_text() for f in tmp_path.rglob("*.jsonl"))
    assert "caller_rejoined" in audit and "request_freeze" not in audit and "freeze_card" not in audit


def _failing_model(monkeypatch, status=500):
    import anthropic as sdk
    import httpx2
    from synapse.providers import factory
    n = []
    orig = sdk.AsyncAnthropic

    def handler(req):
        n.append(req.method == 'POST')
        return httpx2.Response(status, json={"type": "error", "error": {"type": "api_error", "message": "x"}})

    class Counted(orig):
        def __init__(self, **kw):
            kw.pop("http_client", None)
            super().__init__(api_key="x", base_url="http://model.test", http_client=httpx2.AsyncClient(
                transport=httpx2.MockTransport(handler)), **kw)
    monkeypatch.setattr(factory.anthropic, "AsyncAnthropic", Counted)
    return n


def test_one_agent_turn_makes_at_most_two_model_requests_when_every_one_fails(tmp_path, monkeypatch):
    n = _failing_model(monkeypatch)
    with pytest.raises(ClaudeUnavailable):
        asyncio.run(runner.run_call(ClaudeClient(100_000, sdk=FakeSDK([])), scenario(FREEZE[:2]), None, tmp_path))
    assert 0 < sum(n) <= 2


def test_a_model_outage_in_a_call_is_ungraded_not_a_failed_expectation(tmp_path, monkeypatch):
    from synapse.sim import grade
    from synapse.sim.grade import Outcome
    _failing_model(monkeypatch)
    sc = scenario(FREEZE[:2], bank={"cards": {DEBIT: "frozen"}})
    r = asyncio.run(grade.grade_once(ClaudeClient(100_000, sdk=FakeSDK([])), sc, None, tmp_path))
    assert r.outcome == Outcome.UNGRADED and r.score is None


def test_a_slow_first_token_is_ungraded_too(tmp_path, monkeypatch):
    from synapse.workers import base
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.05)
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 0.05)

    class SlowFirstToken(FakeLLM):
        def chat(self, **kw):
            stream = super().chat(**kw)
            real = stream._run

            async def late():
                await asyncio.sleep(0.4)
                await real()
            stream._run = late
            return stream

    with pytest.raises(ClaudeUnavailable):
        run(tmp_path, scenario(FREEZE[:2]), llm=SlowFirstToken(list(freezer())))

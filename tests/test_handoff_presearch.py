"""Hand-off pre-search (HANDOFF_PRESEARCH, workers.handoff_presearch): the front door starts the target knowledge agent's
search for the caller's question at the transfer tool call, and the new agent's first reply takes it. Off by default.
Used only for the same masked query, past rule, scope and target; cancelled otherwise; masked as the normal search is."""
import asyncio
import contextlib
import json
import types

import pytest
from fake_llm import call, say
from seed_agents import FrontDoor
from test_knowledge_agents import ISA, QI, Ordered, _caplog, kharness  # noqa: F401  the autouse log capture knowledge_log reads

from synapse.guard import cue_state, mask_display
from synapse.workers import base, handoff_presearch
from synapse.workers.knowledge_search import Searching, ground
from synapse.workers.lines import CONTINUE

ANSWER = "The Cash ISA pays 3.10% AER [1]."
ROUTE = "Connect me to the products team"


class Bodies(Ordered):
    """Ordered, with each /search request body kept."""

    def bodies(self) -> list[dict]:
        """What each request carried, but for the call id."""
        return [{k: v for k, v in json.loads(r.content).items() if k != "call_id"} for r in self.requests]


def handed_off(tmp_path, monkeypatch, *, flag="1", ask=QI, hold=0.3, results=None, earlier=None, refused=False, before_join=None):
    """The front door's model transfers to products_loans on `ask`. Returns the harness and the ordered log of 'search',
    'search cancelled' and 'join' (the new agent committing the hand-off)."""
    monkeypatch.setenv(handoff_presearch.ENV, flag)
    log: list = []
    turns = [earlier, ask] if earlier else [ask]
    h = kharness(tmp_path, knowledge=Bodies(log, hold, {QI: ISA, **(results or {})}), start=FrontDoor, active="front_door",
                 responses=[*([say(earlier, "Let me see.")] if earlier else []), call(mask_display(ask), "transfer", target="products_loans"), say(CONTINUE, ANSWER)])  # the model is shown the masked line
    h.deps.knowledge = h.knowledge.client(h.call_id, "front_door")
    if refused:
        async def refuse(target, reason=None):
            await asyncio.sleep(0.1)  # the search is under way when call-state says no
            return {"refused": "hop limit"}
        h.deps.client.request_handoff = refuse
    join = base.SynapseAgent._join

    async def logged(self, deps):
        log.append("join")
        if before_join:
            before_join(h)
        return await join(self, deps)
    monkeypatch.setattr(base.SynapseAgent, "_join", logged)
    for turn in turns:
        h.run(turn)
    return h, log


def test_off_by_default_the_search_starts_after_the_new_agent_joins(tmp_path, monkeypatch):
    monkeypatch.delenv(handoff_presearch.ENV, raising=False)
    assert not handoff_presearch.enabled()
    h, log = handed_off(tmp_path, monkeypatch, flag="0")
    assert log == ["join", "search"] and h.deps.presearch is None and h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER.")


def test_on_one_search_starts_at_the_transfer_and_the_new_agent_reuses_it(tmp_path, monkeypatch):
    h, log = handed_off(tmp_path, monkeypatch)
    assert log == ["search", "join"]  # before the new agent is up: the ground time overlaps the hand-off
    assert [c[0] for c in h.knowledge.calls] == [QI] and h.deps.presearch is None
    assert h.knowledge_log()[-1]["status"] == "cited" and h.assistant_texts()[-1].startswith("The Cash ISA pays 3.10% AER.")


def test_the_routing_line_searches_the_earlier_question_as_the_new_agent_would(tmp_path, monkeypatch):
    h, log = handed_off(tmp_path, monkeypatch, ask=ROUTE, earlier=QI)
    assert log == ["search", "join"] and [c[0] for c in h.knowledge.calls] == [QI]


@pytest.mark.parametrize("ask", [QI, "What is the ISA rate, my card is 4539 1488 0343 6467", "What did the ISA rate use to be in 2025",
                                 "What is the ISA rate, my memorable year is 1987"])
def test_the_request_is_the_one_the_normal_search_sends(tmp_path, monkeypatch, ask):
    """Same masked query, past range and tags with the flag on or off; the card number never leaves."""
    on, _ = handed_off(tmp_path, monkeypatch, ask=ask)
    off, _ = handed_off(tmp_path / "off", monkeypatch, flag="0", ask=ask)
    on_bodies = on.knowledge.bodies()
    assert [b.pop("speculative") for b in on_bodies] == [True]   # begun before the new agent needs it
    assert on_bodies == [{k: v for k, v in b.items() if k != "speculative"} for b in off.knowledge.bodies()] != []
    assert "4539" not in json.dumps(on.knowledge.bodies()) and "1987" not in json.dumps(on.knowledge.bodies())
    assert on.knowledge.bodies()[0]["tags"]  # the target's scope, not the front door's


def test_a_query_the_normal_path_would_not_search_is_not_searched_early(tmp_path, monkeypatch):
    h, log = handed_off(tmp_path, monkeypatch, ask="Get me a person")
    assert "search" not in log[:1] and h.knowledge.calls == []


def test_a_mask_that_changed_before_the_new_agent_asked_discards_it_and_searches_again(tmp_path, monkeypatch):
    """The strict cue window opens in the hand-off: the new agent's mask differs from the pre-searched one."""
    ask = "What is the ISA rate for 25 pounds"
    h, log = handed_off(tmp_path, monkeypatch, ask=ask, results={}, before_join=lambda h: cue_state.step(h.call_id, "Please say your PIN"))
    assert log == ["search", "join", "search cancelled", "search"]  # never two in flight to one provider
    assert len(h.knowledge.bodies()) == 1 and h.deps.presearch is None  # the cancelled one never completed; the new agent's own did


def test_a_refused_transfer_sends_no_search(tmp_path, monkeypatch):
    """The search starts only after call-state allows the transfer: the caller's words never go to a provider for one it refuses."""
    h, log = handed_off(tmp_path, monkeypatch, refused=True)
    assert h.knowledge.bodies() == [] and "search" not in log and "join" not in log and h.deps.presearch is None


def test_a_search_of_the_callers_later_words_waits_for_the_presearch_to_end(tmp_path):
    """The caller speaks during the hand-off: the new agent's own search (screened, the transcript search, a source agent's
    grounding: all _search) starts only after the parked one is cancelled and finished, never two in flight."""
    log: list = []
    h = kharness(tmp_path, knowledge=Bodies(log, 0.05, {QI: ISA}))
    deps, client = h.deps, h.knowledge.client(h.call_id, "products_loans")
    deps.knowledge = client

    class Agent(Searching):
        tags, _topic = (), ""

        def _mark(self, stage):
            pass

        def _count_sent(self):
            pass
    agent = Agent()
    agent.session = types.SimpleNamespace(userdata=deps)

    async def go():
        task = asyncio.create_task(ground(client, QI, deps, (), "", lambda stage: None, lambda: None))
        deps.presearch = handoff_presearch.Presearch(handoff_presearch.key(deps, "products_loans", (), QI), task, 0.0)
        await asyncio.sleep(0.01)
        await agent._search(client, QI)
        assert task.done() and deps.presearch is None
    asyncio.run(go())
    assert log == ["search", "search cancelled", "search"]


def test_the_search_tool_waits_for_the_presearch_to_end_too(tmp_path):
    """The model's search_knowledge call is a search like any other: a parked hand-off search ends first (flag on, never two in flight)."""
    log: list = []
    h = kharness(tmp_path, knowledge=Bodies(log, 0.05, {QI: ISA}))
    deps = h.deps
    deps.knowledge = h.knowledge.client(h.call_id, "products_loans")
    ctx = types.SimpleNamespace(userdata=deps, session=h.session, with_filler=lambda *a, **k: contextlib.nullcontext())

    async def go():
        task = asyncio.create_task(ground(deps.knowledge, QI, deps, (), "", lambda stage: None, lambda: None))
        deps.presearch = handoff_presearch.Presearch(handoff_presearch.key(deps, "products_loans", (), QI), task, 0.0)
        await asyncio.sleep(0.01)
        await h.session.current_agent.grounding.search_knowledge(ctx, "isa rate")
        assert task.done() and deps.presearch is None
    asyncio.run(go())
    assert log == ["search", "search cancelled", "search"]


def test_the_budget_counts_from_the_start_of_the_search(tmp_path, monkeypatch):
    """A search that outlasts the prefetch budget ends at that budget after it started, not after the hand-off."""
    h, log = handed_off(tmp_path, monkeypatch, hold=60.0)
    assert log == ["search", "join", "search cancelled"] and h.knowledge_log()[-1]["status"] == "unavailable"
    assert h.deps.presearch is None


def _presearch(label, tags, raw, task):
    deps = types.SimpleNamespace(call_id="c", presearch=None)
    return deps, handoff_presearch.Presearch(handoff_presearch.key(deps, label, tags, raw), task, 0.0)


def test_claim_gives_the_task_for_the_same_key_only_and_cancels_any_other():
    async def go():
        deps, p = _presearch("products_loans", ("cards",), QI, asyncio.create_task(asyncio.sleep(10)))
        deps.presearch = p
        assert await handoff_presearch.claim(deps, handoff_presearch.key(deps, "products_loans", ("cards",), QI)) is p
        assert deps.presearch is None and not p.task.cancelled()
        p.task.cancel()
        for label, tags, raw in [("general_help", ("cards",), QI), ("products_loans", ("rates",), QI), ("products_loans", ("cards",), QI + " today")]:
            deps, p = _presearch("products_loans", ("cards",), QI, asyncio.create_task(asyncio.sleep(10)))
            deps.presearch = p
            assert await handoff_presearch.claim(deps, handoff_presearch.key(deps, label, tags, raw)) is None
            assert p.task.cancelled() and deps.presearch is None
    asyncio.run(go())


def test_the_flag_is_in_the_latency_budget_off():
    from synapse.workers import latency_budget
    assert latency_budget.CODE["handoff_presearch"][0] is False and latency_budget.COMPOSE_ENV["HANDOFF_PRESEARCH"][0] == "0"

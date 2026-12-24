"""The model's search_knowledge tool shares the turn's one search budget with the prefetch (knowledge_search.PREFETCH_BUDGET,
counted from the turn's start): each tool search is sent what is left, and none is sent under MIN_SEARCH_S. Fakes only."""
import asyncio
import types

import pytest
from fake_llm import call, say
from test_knowledge_agents import Q, SWIFT, SWIFT_P, kharness, tool_out

from synapse.workers import knowledge_search
from synapse.workers.knowledge_search import ground

FIRST, SECOND = "fee list", "other fee"
NONE = {"status": "not_in_context", "passages": []}
TOPIC_PASSAGE = {"status": "ok", "passages": [{"document": "Premier account", "text": "The Premier account costs 12 a month."}]}


def tool_harness(tmp_path, monkeypatch, budget, hold=0.0, floor=0.5, second=True):
    """A turn whose model searches FIRST, then (if `second`) SECOND; `budgets` holds what each tool search was sent."""
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", budget)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", floor)
    responses = [call(Q, "search_knowledge", query=FIRST)]
    if second:
        responses += [call(tool_out(SWIFT_P, start=2), "search_knowledge", query=SECOND)]   # the prefetch's passage is [1]
    h = kharness(tmp_path, knowledge={Q: SWIFT, FIRST: SWIFT, SECOND: SWIFT},
                 responses=responses + [say(tool_out(SWIFT_P, start=3 if second else 2), "A SWIFT payment costs £15 [1].")])
    plain, budgets = h.deps.knowledge.search, {}

    async def search(q, **kw):
        if q in (FIRST, SECOND):
            budgets[q] = kw.get("budget_s")
            await asyncio.sleep(hold)
        return await plain(q, **kw)
    h.deps.knowledge.search = search
    h.budgets = budgets
    return h


def test_a_tool_search_is_sent_what_is_left_of_the_turn_budget(tmp_path, monkeypatch):
    h = tool_harness(tmp_path, monkeypatch, budget=3.0, second=False)
    h.run(Q)
    assert h.budgets[FIRST] == pytest.approx(3.0, abs=0.5) and h.budgets[FIRST] <= 3.0


def test_a_second_tool_search_is_sent_what_the_first_left(tmp_path, monkeypatch):
    h = tool_harness(tmp_path, monkeypatch, budget=3.0, hold=0.6)
    h.run(Q)
    assert h.budgets[SECOND] <= h.budgets[FIRST] - 0.6 and h.budgets[SECOND] > 1.0


def test_a_tool_search_under_the_floor_is_not_sent_and_ends_as_unavailable(tmp_path, monkeypatch):
    rows = []
    monkeypatch.setattr(knowledge_search, "audit_rows", lambda call_id, agent, r, resource=None: rows.extend((*x, resource) for x in r))
    h = tool_harness(tmp_path, monkeypatch, budget=1.2, hold=0.8, floor=0.9)   # the first leaves 0.4 s, under the 0.9 floor
    h.run(Q)
    assert FIRST in h.budgets and SECOND not in h.budgets
    assert [r[:3] for r in rows] == [("tools.call", "success", "tool_ok"), ("tools.call", "error", "tool_unavailable")]


def test_no_budget_info_sends_no_budget(tmp_path, monkeypatch):
    h = tool_harness(tmp_path, monkeypatch, budget=3.0, second=False)
    monkeypatch.setattr(knowledge_search.Searching, "_left_s", lambda self: None)
    h.run(Q)
    assert h.budgets[FIRST] is None


class Budgeted:
    def __init__(self, hold):
        self.hold, self.budgets = hold, []

    async def search(self, query, tags=(), past=None, budget_s=None, speculative=False):
        self.budgets.append(budget_s)
        await asyncio.sleep(self.hold if len(self.budgets) == 1 else 0)
        return TOPIC_PASSAGE if len(self.budgets) == 1 else NONE


def test_a_topic_search_never_takes_the_whole_budget_so_the_plain_one_is_still_sent(monkeypatch):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 2.0)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)
    client = Budgeted(hold=0.0)
    asyncio.run(ground(client, "and what about the fee? my card is 4539 0343 6467 1234", types.SimpleNamespace(call_id="c1"), (),
                       "premier account fee", lambda stage: None, lambda: None))
    assert len(client.budgets) == 2 and client.budgets[0] <= 2.0 - 0.5 and client.budgets[1] >= 0.5

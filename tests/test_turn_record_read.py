"""One call-record read per caller turn, and no wait for the cards lookup on the turn path."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import llm

from seed_agents import FrontDoor
from synapse.workers import base, lines
from synapse.workers.base import CallDeps
from synapse.workers.tools import lookup


def wire(monkeypatch, *, pinned=True, flag=None):
    reads = []

    async def get_record():
        reads.append(1)
        return {"tier": "unverified"}

    async def guard_flag(kind, reasons):
        pass
    deps = CallDeps("c1", SimpleNamespace(get_record=get_record, guard_flag=guard_flag), None)
    agent = FrontDoor()
    monkeypatch.setattr(FrontDoor, "connector_grants", lambda s: ())
    monkeypatch.setattr(FrontDoor, "session", SimpleNamespace(userdata=deps, history=None))
    if pinned:
        monkeypatch.setattr(base, "live_view", lambda p, live: ((), None, ""))
        agent.pinned = SimpleNamespace(policy={})
    if flag is not None:
        monkeypatch.setattr(base, "guard_turn", flag)
    return agent, reads


def turn(agent, text="hello"):
    asyncio.run(agent._screen_turn(llm.ChatContext.empty(), llm.ChatMessage(role="user", content=[text])))


@pytest.mark.parametrize("pinned", [True, False])
def test_a_turn_reads_the_record_once(monkeypatch, pinned):
    agent, reads = wire(monkeypatch, pinned=pinned)
    turn(agent)
    assert len(reads) == 1


def test_a_flagged_turn_reads_again_after_the_flag_lands(monkeypatch):
    agent, reads = wire(monkeypatch, flag=lambda *a, **k: True)
    turn(agent)
    assert len(reads) == 2


def test_a_tier_noted_while_the_turn_ran_is_not_judged_from_the_earlier_record(monkeypatch):
    agent, reads = wire(monkeypatch)

    def keypad_note_lands(*a, **k):
        agent._chat_ctx.items.append(llm.ChatMessage(role="system", content=["verified"], extra={"tier": "verified"}))
        return False
    monkeypatch.setattr(base, "guard_turn", keypad_note_lands)
    turn(agent)
    assert len(reads) == 2


def test_an_agent_with_connector_tools_reads_again_after_the_offer(monkeypatch):
    agent, reads = wire(monkeypatch)

    async def offer(*args):
        pass
    monkeypatch.setattr(FrontDoor, "connector_grants", lambda s: ("fx_rates",))
    monkeypatch.setattr(FrontDoor, "_offer_connector_tools", offer)
    turn(agent)
    assert len(reads) == 2


def cards_host(release: asyncio.Event, last4="1111"):
    async def list_cards():
        await release.wait()
        return {"cards": [{"card": "card-1", "kind": "debit", "last4": last4, "status": "active"}]}
    return SimpleNamespace(_cards=None, _cards_task=None,
                           session=SimpleNamespace(userdata=SimpleNamespace(call_id="c1", client=SimpleNamespace(list_cards=list_cards))))


def test_the_turn_does_not_wait_for_the_cards_and_gets_them_later():
    async def run():
        release = asyncio.Event()
        host = cards_host(release)
        assert await lookup.cards_facts(host, "verified", wait=False) == ""
        release.set()
        await host._cards_task
        assert "1111" in await lookup.cards_facts(host, "verified", wait=False)
    asyncio.run(run())


def test_rows_that_land_in_the_background_rebuild_the_caller_data_and_rules_once():
    async def run():
        release, told = asyncio.Event(), []
        host = cards_host(release)

        async def tell(ctx):
            told.append(1)
        host._tell_verification = tell
        await lookup.cards_facts(host, "verified", wait=False)
        release.set()
        await host._cards_task
        assert told == [1]
        host._cards = None  # a waiting caller rebuilds by itself: no second rebuild from the lookup
        await lookup.cards_facts(host, "verified")
        assert told == [1]
    asyncio.run(run())


def test_a_lookup_that_ends_after_the_verification_was_dropped_is_discarded():
    async def run():
        release = asyncio.Event()
        host = cards_host(release)
        await lookup.cards_facts(host, "verified", wait=False)
        late = host._cards_task
        assert await lookup.cards_facts(host, "unverified") == ""
        release.set()
        await late
        assert host._cards is None
    asyncio.run(run())


def test_other_callers_still_wait_for_the_cards():
    async def run():
        release = asyncio.Event()
        release.set()
        assert await lookup.cards_facts(cards_host(release), "verified") == lines.CARDS_FACT + "card-1: debit card ending 1111, active"
    asyncio.run(run())

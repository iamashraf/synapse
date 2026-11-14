"""The account tools and order_replacement_card: reads, and a state-changing action that runs only after a spoken yes."""
import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from synapse.workers import account_tools, lost_card, lines
from synapse.workers.confirm import ActionOutcome

CARDS = {"cards": [{"card": "card-1", "kind": "debit", "last4": "1111", "status": "active"}]}
TXNS = {"transactions": [{"txn": "txn-1", "posted": "2026-11-11", "amount": "-189.99", "description": "Northwind Electronics"}]}


class Client:
    def __init__(self):
        self.did = []

    async def get_balance(self):
        return {"balance": "1,250.40"}

    async def list_transactions(self):
        return TXNS

    async def list_cards(self):
        return CARDS

    async def open_dispute(self, txn, reason=""):
        self.did.append(("dispute", txn, reason))
        return {"disputed": txn}

    async def order_card(self, card):
        self.did.append(("order", card))
        return {"card": card, "ordered": True}


def ctx(client):
    said = []
    session = SimpleNamespace(say=said.append)
    deps = SimpleNamespace(client=client, freeze_lock=asyncio.Lock(), call_id="c1", channel="voice")
    return SimpleNamespace(userdata=deps, session=session, with_filler=lambda *a, **k: contextlib.nullcontext()), said


@pytest.fixture
def agent():
    a = lost_card.LostCard.__new__(lost_card.LostCard)
    a._claim = None
    a._asked, a._dropped, a._told, a._cards = set(), False, False, None
    return a


def call(a, name, c, *args):
    return asyncio.run(getattr(lost_card.LostCard, name)._func(a, c, *args))


def yes(monkeypatch, outcome=None):
    seen = {}

    class Fake:
        def __init__(self, readback, confirm, act, **kw):
            seen["readback"], self.act = readback, act

        def __await__(self):
            async def go():
                return outcome or ActionOutcome(True, await self.act(), True)
            return go().__await__()
    monkeypatch.setattr(account_tools, "ConfirmedAction", Fake)
    return seen


def test_balance_and_transactions(agent):
    c, _ = ctx(Client())
    assert "1,250.40" in call(agent, "check_balance", c)
    assert "txn-1: 2026-11-11, -189.99, Northwind Electronics" in call(agent, "list_transactions", c)


def test_dispute_needs_a_listed_transaction_and_a_yes(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    assert "unknown transaction" in call(agent, "open_dispute", c, "txn-1", "not mine")
    call(agent, "list_transactions", c)
    seen = yes(monkeypatch)
    call(agent, "open_dispute", c, "txn-1", "not mine")
    assert client.did == [("dispute", "txn-1", "not mine")]
    assert "Northwind Electronics" in seen["readback"] and said == [lines.dispute_done()]


def test_dispute_without_a_yes_does_nothing(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    call(agent, "list_transactions", c)
    yes(monkeypatch, ActionOutcome(False, None, True))
    with pytest.raises(StopResponse):
        call(agent, "open_dispute", c, "txn-1", "not mine")
    assert client.did == [] and said == [lines.action_not_confirmed()]


def test_order_replacement_card_reads_back_the_card_then_orders_it(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    seen = yes(monkeypatch)
    call(agent, "order_replacement_card", c, "card-1")
    assert client.did == [("order", "card-1")] and "debit card ending one one one one" in seen["readback"]
    assert said == [lines.order_done("debit", "1111")]


def test_order_replacement_card_refuses_an_unknown_handle_and_a_no(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    assert "unknown card" in call(agent, "order_replacement_card", c, "card-9")
    yes(monkeypatch, ActionOutcome(False, None, True))
    agent._claim = None
    with pytest.raises(StopResponse):
        call(agent, "order_replacement_card", c, "card-1")
    assert client.did == [] and said == [lines.action_not_confirmed()]

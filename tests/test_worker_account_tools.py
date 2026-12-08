"""The account tools, open_dispute and order_replacement_card: reads, then a dispute or an order that runs only after a spoken yes."""
import asyncio
import contextlib
from types import SimpleNamespace

import pytest
from livekit.agents import StopResponse

from session_harness import LostCard
from synapse.workers.defined_agent import DefinedAgent
from synapse.workers import lines
from synapse.workers.tools import account, dispute, order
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

    async def request_dispute(self, txn, reason):
        self.did.append(("ask", txn, reason))
        return ({"txn": txn, "amount": "189.99", "description": "Northwind Electronics", "posted": "2026-11-11"}
                if txn == "txn-1" else {"refused": "unknown transaction"})

    async def confirm_dispute(self, txn):
        self.did.append(("yes", txn))
        return {"confirmed": True}

    async def open_dispute(self, txn, reason=""):
        self.did.append(("dispute", txn))
        return {"txn": txn, "opened": True}

    async def request_order_card(self, card):
        self.did.append(("ask", card))
        return {"card": card, "kind": "debit", "last4": "1111"} if card == "card-1" else {"refused": "unknown card"}

    async def confirm_order_card(self, card):
        self.did.append(("yes", card))
        return {"confirmed": True}

    async def order_card(self, card):
        self.did.append(("order", card))
        return {"card": card, "ordered": True}


def ctx(client):
    said = []
    session = SimpleNamespace(say=said.append)
    deps = SimpleNamespace(client=client, freeze_lock=asyncio.Lock(), call_id="c1", engine=None, lines=lines.for_channel("voice"))
    session.userdata = deps
    return SimpleNamespace(userdata=deps, session=session, with_filler=lambda *a, **k: contextlib.nullcontext()), said


@pytest.fixture
def agent():
    a = DefinedAgent.__new__(DefinedAgent)
    a._claim = None
    a._asked, a._dropped, a._told, a._cards = set(), False, False, None
    return a


def call(a, name, c, *args):
    tool = next(t for m in (account, order, dispute) if (t := getattr(m, name, None)))
    return asyncio.run(tool._func(a, c, *args))


def yes(monkeypatch, outcome=None):
    seen = {}

    class Fake:
        def __init__(self, readback, confirm, act, **kw):
            seen["readback"], self.confirm, self.act = readback, confirm, act

        def __await__(self):
            async def go():
                if outcome:
                    return outcome
                r = await self.confirm()
                return ActionOutcome(True, r if "refused" in r else await self.act(), True)
            return go().__await__()
    for m in (order, dispute):
        monkeypatch.setattr(m, "ConfirmedAction", Fake)
    return seen


def test_balance_and_transactions(agent):
    c, _ = ctx(Client())
    assert "1,250.40" in call(agent, "check_balance", c)
    assert "txn-1: 2026-11-11, -189.99, Northwind Electronics" in call(agent, "list_transactions", c)


def test_the_model_is_offered_open_dispute_but_not_its_confirm_or_run(agent):
    offered = {t.id for t in LostCard().tools}
    assert "open_dispute" in offered and "request_dispute" not in offered and "confirm_dispute" not in offered


def test_order_replacement_card_reads_back_the_card_then_orders_it(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    seen = yes(monkeypatch)
    call(agent, "order_replacement_card", c, "card-1")
    assert client.did == [("ask", "card-1"), ("yes", "card-1"), ("order", "card-1")] and "debit card ending one one one one" in seen["readback"]
    assert said == [lines.order_done("debit", "1111")]


def test_order_replacement_card_refuses_an_unknown_handle_and_a_no(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    assert "unknown card" in call(agent, "order_replacement_card", c, "card-9")
    yes(monkeypatch, ActionOutcome(False, None, True))
    agent._claim = None
    with pytest.raises(StopResponse):
        call(agent, "order_replacement_card", c, "card-1")
    assert client.did == [("ask", "card-9"), ("ask", "card-1")] and said == [lines.action_not_confirmed()]


def test_the_same_card_ordered_twice_in_one_turn_is_asked_once_even_after_a_no(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    yes(monkeypatch, ActionOutcome(False, None, True))

    async def both():
        f = order.order_replacement_card._func
        return await asyncio.gather(f(agent, c, "card-1"), f(agent, c, "card-1"), return_exceptions=True)
    assert all(isinstance(r, StopResponse) for r in asyncio.run(both()))
    assert client.did == [("ask", "card-1")] and said == [lines.action_not_confirmed()]


def test_an_unanswered_order_drops_the_turns_other_orders_and_says_so_once(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    yes(monkeypatch, ActionOutcome(False, None, False))

    async def three():
        f = order.order_replacement_card._func
        return await asyncio.gather(f(agent, c, "card-1"), f(agent, c, "card-2"), f(agent, c, "card-3"), return_exceptions=True)
    asyncio.run(three())
    assert client.did == [("ask", "card-1")] and said == [lines.action_not_confirmed(), lines.ORDER_OTHER_DROPPED] and lines.ORDER_OTHER_DROPPED in lines.fixed_lines()


def test_order_end_to_end_through_call_state(tmp_path):
    """The real confirmation task and the real call-state: asked, the yes recorded, then the order runs, once."""
    import shutil
    from fake_llm import call as asks
    from session_harness import lost_card_harness
    from synapse.flow import store
    flows = shutil.copytree(store.FLOWS_ROOT, tmp_path / "flows")
    h = lost_card_harness(tmp_path, flows_root=flows, responses=[asks("replace my debit card", "order_replacement_card", card="card-1"),
                                                                 asks("replace it again", "order_replacement_card", card="card-1")])
    for text in ("replace my debit card", "Yes please", "replace it again"):
        h.run(text)
    assert [a for a in h.allowed_actions() if "order" in a] == ["request_order_card", "confirm_order_card", "order_card"]
    assert h.app.state.bank.execute("SELECT COUNT(*) FROM card_orders").fetchone()[0] == 1
    assert lines.order_done("debit", "1111") in h.assistant_texts()
    assert h.app.state.calls[h.call_id]["pending"] is None


@pytest.mark.parametrize("ordered,line", [(True, lines.order_done("debit", "1111")), (False, lines.action_failed()),
                                          (None, lines.order_unknown())])
def test_an_order_that_times_out_after_the_yes_says_what_the_bank_says(agent, monkeypatch, ordered, line):
    class Late(Client):
        async def order_card(self, card):
            raise TimeoutError

        async def list_cards(self):
            if ordered is None:
                raise TimeoutError
            return {"cards": [{**CARDS["cards"][0], "ordered": ordered}]}
    c, said = ctx(Late())
    yes(monkeypatch)
    with contextlib.suppress(StopResponse):
        call(agent, "order_replacement_card", c, "card-1")
    assert said == [line]


def test_open_dispute_reads_back_the_payment_then_opens_it(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    seen = yes(monkeypatch)
    out = call(agent, "open_dispute", c, "txn-1", "not me")
    assert client.did == [("ask", "txn-1", "not me"), ("yes", "txn-1"), ("dispute", "txn-1")]
    assert seen["readback"] == lines.dispute_readback("189.99", "Northwind Electronics", "2026-11-11")
    assert said == [lines.dispute_done()] and "already told the caller" in out.output


def test_open_dispute_refuses_an_unknown_handle_and_a_no_opens_nothing(agent, monkeypatch):
    client = Client()
    c, said = ctx(client)
    assert "unknown transaction" in call(agent, "open_dispute", c, "txn-9", "x")
    yes(monkeypatch, ActionOutcome(False, None, True))
    agent._claim = None
    with pytest.raises(StopResponse):
        call(agent, "open_dispute", c, "txn-1", "x")
    assert [d[0] for d in client.did] == ["ask", "ask"] and said == [lines.action_not_confirmed()]

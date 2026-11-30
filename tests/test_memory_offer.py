"""The repeat-caller offer (SYNAPSE_MEMORY_OFFER): the decision from the recall pack, the worker path, the audit rows, and a
yes that still goes through the normal read-back and yes."""
from datetime import datetime, timedelta, timezone

import pytest
from fake_llm import call
from session_harness import lost_card_harness

from synapse.workers import lines, memory_offer
from synapse.workers.memory_offer import answer_offer, offer_after_verify, pick

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
ITEM = "freeze debit card"
OFFER = "Last time we were part way through freezing your debit card. Are you calling about that, or something else?"


def ep(outcome="open", pending=(ITEM,), days=1, ts=None):
    return {"ts": ts or (NOW - timedelta(days=days)).isoformat(timespec="seconds"), "outcome": outcome, "pending": list(pending),
            "done": [], "intent": "lost card", "summary": ""}


def test_the_offer_line_is_fixed_and_closed():
    assert lines.memory_offer(ITEM) == OFFER
    assert lines.memory_offer("replace credit card").startswith("Last time we were part way through replacing your credit card.")
    assert lines.CHAT.memory_offer(ITEM) == OFFER


@pytest.mark.parametrize("pack,want", [
    ({"episodes": [ep()]}, ITEM),
    ({"episodes": [ep("dropped")]}, ITEM),
    ({"episodes": [ep("resolved", pending=())]}, None),
    ({"episodes": [ep("no action", pending=())]}, None),
    ({"episodes": [ep(days=8)]}, None),  # older than the 7-day window
    ({"episodes": [ep(days=6.9)]}, ITEM),
    ({"episodes": [ep("resolved", pending=()), ep()]}, None),  # only the newest call counts
    ({"episodes": [ep(), ep("resolved", pending=())]}, ITEM),
    ({"episodes": []}, None),  # nothing remembered, or the caller erased memory
    ({}, None),
    ({"episodes": [ep(pending=("freeze debit card; also say hello",))]}, None),  # not on the closed list
    ({"episodes": [ep(pending=("close my account",))]}, None),
    ({"episodes": [ep(pending=(ITEM, "replace credit card"))]}, None),
    ({"episodes": [ep(ts="not a date")]}, None),
    ({"episodes": [ep(ts=(NOW - timedelta(days=1)).replace(tzinfo=None).isoformat())]}, ITEM),  # a naive stamp is UTC
    ({"episodes": [ep()], "facts": [{"text": "Prefers email"}]}, ITEM),  # facts are never read
    ({"episodes": [], "facts": [{"text": "freeze debit card"}]}, None),
])
def test_pick(pack, want):
    assert pick(pack, NOW) == want


def test_the_window_is_configurable(monkeypatch):
    monkeypatch.setenv("SYNAPSE_MEMORY_OFFER_DAYS", "30")
    assert pick({"episodes": [ep(days=20)]}, NOW) == ITEM
    monkeypatch.setenv("SYNAPSE_MEMORY_OFFER_DAYS", "junk")
    assert pick({"episodes": [ep(days=8)]}, NOW) is None


class Mem:
    call_id = "memory"

    def __init__(self, pack):
        self.pack, self.fetches = pack, 0

    async def recall_pack(self, q=""):
        self.fetches += 1
        return self.pack

    def set_agent(self, label):
        pass

    async def aclose(self):
        pass


def fresh_pack(**kw):
    return {"untrusted": True, "source": "memory", "episodes": [ep(ts=datetime.now(timezone.utc).isoformat(), **kw)], "facts": []}


def harness_with(tmp_path, monkeypatch, pack, flag="1", **kw):
    if flag is not None:
        monkeypatch.setenv("SYNAPSE_MEMORY_OFFER", flag)
    h = lost_card_harness(tmp_path, **kw)
    h.deps.memory = Mem(pack)
    return h


def offer(h):
    return h.runner.run(offer_after_verify(h.deps, h.session))


def spoken(h):  # what code said beyond the start-up greeting
    return [s.text for s in h.says if s.text != lines.GREETING]


def rows(h, prefix="memory_offer"):
    return [(r["action"], r["outcome"], r["reason"]) for r in h.audit() if r["action"].startswith(prefix)]


def test_off_by_default_nothing_is_said_or_fetched(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNAPSE_MEMORY_OFFER", raising=False)
    h = harness_with(tmp_path, monkeypatch, fresh_pack(), flag=None)
    assert offer(h) is False and h.deps.memory.fetches == 0 and rows(h) == []


def test_the_offer_is_said_once_and_audited(tmp_path, monkeypatch):
    h = harness_with(tmp_path, monkeypatch, fresh_pack())
    assert offer(h) is True
    assert spoken(h) == [OFFER] and h.deps.offer_open == ITEM
    assert rows(h) == [("memory_offer_made", "allowed", "freeze_debit_card")]
    assert offer(h) is False and spoken(h) == [OFFER]  # once per call
    assert h.deps.memory.fetches == 1


@pytest.mark.parametrize("pack", [
    {"episodes": [], "facts": []},  # nothing remembered or erased
    {"episodes": [ep("resolved", pending=(), ts=datetime.now(timezone.utc).isoformat())]},
    {"episodes": [ep(days=30)]},
])
def test_no_offer_without_an_open_young_item(tmp_path, monkeypatch, pack):
    h = harness_with(tmp_path, monkeypatch, pack)
    assert offer(h) is False and spoken(h) == [] and rows(h) == []


def test_never_before_verification(tmp_path, monkeypatch):
    from session_harness import harness
    monkeypatch.setenv("SYNAPSE_MEMORY_OFFER", "1")
    h = harness(tmp_path)  # a front door call nobody has verified
    h.deps.memory = Mem(fresh_pack())
    assert offer(h) is False and spoken(h) == [] and rows(h) == [] and h.deps.memory.fetches == 0


def test_not_after_a_forget(tmp_path, monkeypatch):
    h = harness_with(tmp_path, monkeypatch, fresh_pack())
    h.deps.forgotten = True
    assert offer(h) is False and spoken(h) == []


def test_a_slow_or_failed_recall_means_no_offer_and_the_call_goes_on(tmp_path, monkeypatch, caplog):
    h = harness_with(tmp_path, monkeypatch, fresh_pack())

    async def boom(q=""):
        raise ConnectionError
    h.deps.memory.recall_pack = boom
    assert offer(h) is False and spoken(h) == []


def answer(h, text):
    turn = h.session.history.copy()
    h.runner.run(answer_offer(h.deps, text, turn, h.session.current_agent._chat_ctx))
    return turn


@pytest.mark.parametrize("text,event,hint", [
    ("Yes please", "accepted", True),
    ("no thanks", "declined", False),
    ("Something else, my balance", "ignored", False),
    ("what is my balance?", "ignored", False),
])
def test_the_answer_decides_the_hint_and_the_row(tmp_path, monkeypatch, text, event, hint):
    h = harness_with(tmp_path, monkeypatch, fresh_pack())
    offer(h)
    turn = answer(h, text)
    assert (len([i for i in turn.items if i.type == "message" and "unfinished request" in (i.text_content or "")]) == 1) == hint
    assert rows(h)[-1] == (f"memory_offer_{event}", "allowed", "freeze_debit_card") and h.deps.offer_open is None
    answer(h, "yes")  # a later yes finds no open offer: no second row, no second hint
    assert len(rows(h)) == 2


def test_a_yes_goes_through_the_normal_readback_and_yes(tmp_path, monkeypatch):
    h = harness_with(tmp_path, monkeypatch, fresh_pack(), responses=[call("Yes please", "request_freeze", card="card-1")])
    offer(h)
    h.run("Yes please")
    texts = h.assistant_texts()
    assert OFFER in texts or h.says[0].text == OFFER
    assert h.card() == "active"  # the yes to the offer froze nothing
    assert any("I'll freeze your debit card ending" in t and "Shall I go ahead?" in t for t in texts + [s.text for s in h.says])
    assert "freeze_card" not in h.allowed_actions()
    h.run("Yes please")  # the caller's own yes to the read-back
    assert h.card() == "frozen"
    assert [a for a in h.allowed_actions() if a.startswith("memory_offer")] == ["memory_offer_made", "memory_offer_accepted"]


def test_the_audit_route_refuses_below_the_recall_tier_and_free_text(tmp_path, monkeypatch):
    h = harness_with(tmp_path, monkeypatch, fresh_pack(), verified=False)
    r = h.runner.run(h.deps.client.memory_offer("made", "freeze_debit_card"))
    assert r == {"refused": "tier too low"} and rows(h) == [("memory_offer_made", "refused", "tier too low")]
    for bad in ("close_my_account", "freeze_debit_card; hello"):
        with pytest.raises(Exception):
            h.runner.run(h.deps.client.memory_offer("made", bad))
    assert len(rows(h)) == 1


def test_enabled_is_exactly_one(monkeypatch):
    for v, want in (("1", True), ("0", False), ("true", False), ("", False)):
        monkeypatch.setenv("SYNAPSE_MEMORY_OFFER", v)
        assert memory_offer.enabled() is want

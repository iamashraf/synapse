"""The merged latency lanes through voice turns with a tool round: first-clause release, the topic follow-up search
sent first, one record read per turn with the cards lookup in the background. Each lane has its own test file; this one
checks they hold together in a real session. A knowledge agent holds a clause for its whole sentence (its citation and
figures are judged on it), so the clause release is checked on the lost-card agent and the search on the knowledge agent."""
import asyncio
import dataclasses
import gc
import logging
import re

from fake_llm import FakeLLM, FakeLLMStream, call, say
from knowledge_fakes import psg
from session_harness import END_OF_TURN_S, harness
from test_knowledge_agents import PREMIER, PREMIER_P, kharness, ok, tool_out
from test_knowledge_follow_up import BOTH, HANG, Gated, Q, TOPIC

from livekit.agents import llm
from synapse.guard import topics
from synapse.workers.caller_data import is_caller_data
from synapse.guard.floor import FLOOR
from synapse.workers import lines
from synapse.studio.load_agent import load_agent
from synapse.workers.defined_agent import DefinedAgent

CARDS_P = psg("fees-cards#1", text="Card use abroad costs 2.75%.", document="Card fees")
ANSWER = ok(CARDS_P) | {"gate_score": 0.5}
HEAD = "Thanks for waiting on that,"
ASK = "Can you look at my cards please"
# the sentence is not complete when its clause is released: CLAUSE_LOOKAHEAD characters of it have streamed past the head
CARD_TURN_1 = [HEAD + " let me take a proper look through your cards", " for you now. "]
CARD_TURN_2 = ["The rate on your debit card is 2.", "75% on each payment abroad, ", "and it is active. Anything else?"]
SAID_1, SAID_2 = "Thanks for waiting on that, let me take a proper look through your cards for you now.", "The rate on your debit card is 2.75% on each payment abroad, and it is active. Anything else?"
ROUND_2 = ["Card use abroad costs 2.", "75% on every payment [1]. ", "Premier cards are free [2]."]
SPOKEN_2 = "Card use abroad costs 2.75% on every payment. Premier cards are free."
ANY_TOOL_OUTPUT = "*any tool output*"  # the key of a scripted reply to a tool result whose text the test does not know
ROW = lines.CARDS_FACT  # the lead of the cards lookup's text in the caller-data block


def agent_class(label, blocked=()):
    """A seeded agent, pinned with a caller-data policy (so each turn reads the live policy from the record), the cards
    lookup granted, and optionally a guardrail that blocks topics."""
    pinned = load_agent(label).args[0]
    pinned = dataclasses.replace(pinned, grants=tuple(sorted({*pinned.grants, "list_cards"})), policy={},
                                 guard=dataclasses.replace(FLOOR, blocked_topics=frozenset(blocked), refusal="cannot_advise") if blocked else None)
    return lambda **kw: DefinedAgent(pinned, **kw)


class PiecesLLM(FakeLLM):
    """A FakeLLM whose scripted reply arrives in pieces (`parts`), then an optional tool call; `hold` keeps the stream open
    after the first piece. `on_request(n)` is called as each request is made."""

    def __init__(self, responses):
        super().__init__(responses)
        self.on_request, self.before_tool = (lambda n: None), None

    def chat(self, *, chat_ctx, tools=None, conn_options=None, **kw):
        self.on_request(len(self.requests))
        self.requests.append(chat_ctx.copy())
        return PiecesStream(self, chat_ctx=chat_ctx, tools=tools or [], conn_options=conn_options)


class PiecesStream(FakeLLMStream):
    async def _run(self) -> None:
        key = self._key()
        resp = self._fake.next_response(key) or self._fake.next_response(ANY_TOOL_OUTPUT)
        for piece in getattr(resp, "parts", None) or [resp.content]:
            self._send(delta=piece)
            await asyncio.sleep(0)
            if getattr(resp, "hold", False):
                await asyncio.sleep(30)
        if resp.tool_calls:
            if self._fake.before_tool:
                await self._fake.before_tool()
            self._send(tool_calls=resp.tool_calls)

    def _key(self) -> str:  # the caller-data block and config updates come after the tool result in a tool round's request
        items = [i for i in self.chat_ctx.items if not is_caller_data(i) and i.type in ("message", "function_call_output")]
        item = items[-1]
        return item.output if item.type == "function_call_output" else item.text_content


def scripted(key, parts, tool=None, hold=False):
    r = call(key, *tool[:1], **tool[1]) if tool else say(key, "")
    r.parts, r.hold, r.content = parts, hold, "".join(parts)
    return r


def watch_record_reads(h):
    """h.reads: for each read of the call record, how many model requests had been made when it happened."""
    h.reads, plain = [], h._real_client.get_record

    async def get_record(*a, **kw):
        h.reads.append(len(h.llm.requests))
        return await plain(*a, **kw)
    h._real_client.get_record = get_record


def cards_land_mid_turn(h, rows=None):
    """The cards lookup answers once the model has its first request and is done before the tool round's request is made.
    `rows` stands in for the bank's answer (call-state refuses the lookup to the knowledge agent: it is not its tool)."""
    release, plain = asyncio.Event(), h._real_client.list_cards

    async def list_cards(*a, **kw):
        await release.wait()
        return rows or await plain(*a, **kw)

    async def landed():
        await h.session.current_agent._cards_task
    h._real_client.list_cards = list_cards
    h.llm.on_request = lambda n: release.set() if n == 0 else None
    h.llm.before_tool = landed


def start_lost_card(tmp_path, responses, *, blocked=(), audio=0.05):
    """A verified caller on the lost-card agent: not a knowledge agent, so a reply's first clause is released early."""
    h = harness(tmp_path, start=agent_class("lost_card", blocked), active="lost_card", verified=True, audio=audio,
                llm=PiecesLLM(responses))
    watch_record_reads(h)
    return h


def start_knowledge(tmp_path, responses):
    """A verified caller on the knowledge agent; the topic follow-up search answers, so the plain one, which would hang, is never sent."""
    fake = Gated(HANG, ANSWER)
    fake.plan["premier rates"] = PREMIER
    h = kharness(tmp_path, knowledge=fake, start=agent_class("products_loans"), active="products_loans", verified=True,
                 audio=0.05, llm=PiecesLLM(responses))
    h.deps.knowledge = fake.client(h.call_id, "products_loans")
    h.session.current_agent.grounding._topic = TOPIC
    watch_record_reads(h)
    return h, fake


async def begin(h, text):
    """A caller turn as h.run starts it, but without waiting for the cards lookup before the model's first token."""
    msg = llm.ChatMessage(role="user", content=[text], metrics={"end_of_turn_delay": END_OF_TURN_S})
    await h.session.current_agent.on_user_turn_completed(h.session.history.copy(), msg)
    return h.session.run(user_input=text)


async def turn(h, text):
    await (await begin(h, text))
    await h._quiet()


def seen(request: llm.ChatContext) -> str:
    return " ".join((i.text_content or "") if i.type == "message" else str(getattr(i, "output", "")) for i in request.items)


def reply_requests(h) -> list[str]:
    """What the voice was asked to say for the model's reply: the greeting and the search filler are not the reply."""
    return [r for r in h.tts.requests if r.strip() not in {lines.GREETING, *lines.FILLER_FIRST, *lines.FILLERS}]


def squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def spoken(h) -> str:
    return re.sub(r"\s+", "", "".join(reply_requests(h)))  # the voice gets its pieces with or without the space between them


def test_a_clause_then_a_tool_round_through_all_the_lanes(tmp_path):
    h = start_lost_card(tmp_path, [
        scripted(ASK, CARD_TURN_1, tool=("list_cards", {})),
        scripted(ANY_TOOL_OUTPUT, CARD_TURN_2)])
    cards_land_mid_turn(h)
    h.runner.run(turn(h, ASK))
    parts = reply_requests(h)
    assert parts[0].strip() == HEAD  # the clause went to the voice before its sentence was complete
    assert spoken(h) == squash(f"{SAID_1} {SAID_2}")  # and the whole reply is the model's, unsplit
    assert not any(r.rstrip().endswith("2.") for r in parts) and any("2.75%" in r for r in parts)
    assert h.reads == [0, 1], h.reads  # one record read before the first model request; the one after is the cards rows' rebuild
    first, second = (seen(r) for r in h.llm.requests)
    assert ROW not in first and ROW in second  # the turn did not wait for the cards; the tool round's request has them


def test_a_whole_sentence_is_judged_before_a_knowledge_reply_is_spoken(tmp_path):
    """A knowledge agent's reply is checked as a whole sentence (the clause is held), through the search, the topic
    follow-up, the tool round and the cards lookup."""
    h, fake = start_knowledge(tmp_path, [
        scripted(Q, [], tool=("search_knowledge", {"query": "premier rates"})),
        scripted(tool_out(PREMIER_P, start=2), ROUND_2)])
    cards_land_mid_turn(h, {"cards": [{"card": "card-1", "kind": "debit", "last4": "1111", "status": "active"}]})
    h.runner.run(turn(h, Q))
    assert fake.sent == [BOTH, "premier rates"] and fake.cancelled == []  # the topic search went first and answered; then the tool round's search
    parts = reply_requests(h)
    assert spoken(h) == squash(SPOKEN_2)
    assert not any(r.rstrip().endswith("2.") for r in parts) and any("2.75%" in r for r in parts)
    assert h.reads == [0, 1], h.reads
    first, second = (seen(r) for r in h.llm.requests)
    assert ROW not in first and ROW in second


def test_a_blocked_topic_sentence_is_not_spoken_though_its_clause_was_ready(tmp_path):
    h = start_lost_card(tmp_path, [scripted(ASK, [HEAD + " and looking at your account I think you should buy", " bitcoin now ", "for the best returns. Done."])],
                        blocked={"investment_advice"})
    h.runner.run(turn(h, ASK))
    said = spoken(h)
    assert "bitcoin" not in said and HEAD not in said and "returns" not in said
    assert squash(topics.REFUSAL_LINES["cannot_advise"]) in said


def test_a_barge_in_while_the_clause_plays_leaves_no_task_behind(tmp_path, caplog):
    caplog.set_level(logging.ERROR, logger="asyncio")
    h = start_lost_card(tmp_path, [scripted(ASK, CARD_TURN_1, hold=True)], audio=0.5)

    async def go():
        before = set(asyncio.all_tasks())
        run = await begin(h, ASK)
        async with asyncio.timeout(10):
            while not reply_requests(h):
                await asyncio.sleep(0.01)
        await h.session.interrupt(force=True)
        await run
        await h._quiet()
        return [t for t in asyncio.all_tasks() - before if not t.done() and "synapse" in t.get_coro().cr_code.co_filename]
    left = h.runner.run(go())
    assert reply_requests(h)[0].strip() == HEAD  # the head was out: the barge-in came mid-reply
    assert [t.get_coro().cr_code.co_qualname for t in left] == []
    h.close()
    gc.collect()
    assert not [r.getMessage() for r in caplog.records if "destroyed" in r.getMessage()]

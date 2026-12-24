"""One scenario set across the offline-built pieces together: the subject change, the sequential search, the per-provider one-at-a-time
rule, the search mask, the alias and the ack. Each piece has its own tests; these check that they hold side by side on one call.
FakeKnowledge and kharness are the harness of test_knowledge_agents; the gauge below counts the /search requests in flight."""
import asyncio
import json
import pathlib
import types

import httpx
import pytest
from fake_llm import say
from test_handoff_presearch import handed_off
from test_knowledge_agents import EVERYDAY_FEE, PREMIER_FEE, QEVERY, QPREM, FakeKnowledge, _caplog, kharness, placement  # noqa: F401

from synapse.guard import mask_search, mask_speech
from synapse.knowledge.answers import search_query
from synapse.workers import common, handoff_presearch, latency_budget, lines, pace, prefix_warm
from synapse.workers import knowledge_search
from synapse.workers.knowledge_client import KnowledgeUnavailable
from synapse.workers.knowledge_search import Searching, ground

CARD = "4539 1488 0343 6467"
ROOT = pathlib.Path(__file__).resolve().parent.parent


class Gauge(FakeKnowledge):
    """Each /search takes `holds[query]` seconds (none by default) and counts the requests in flight; `replies` answers a query with
    a response or an error instead."""

    def __init__(self, results, holds=None, replies=None):
        super().__init__(results)
        self.holds, self.replies, self.inflight, self.peak, self.started = holds or {}, replies or {}, 0, 0, []

    async def ahandle(self, request):
        if request.url.path != "/search":
            return self.handle(request)
        self.inflight += 1
        self.started.append(json.loads(request.content)["query"])
        self.peak = max(self.peak, self.inflight)
        try:
            await asyncio.sleep(self.holds.get(json.loads(request.content)["query"], 0))
            if (r := self.replies.get(json.loads(request.content)["query"])) is not None:
                if isinstance(r, Exception):
                    raise r
                return r
            return self.handle(request)
        finally:
            self.inflight -= 1

    def client(self, call_id, agent):
        from synapse.workers.knowledge_client import KnowledgeClient
        return KnowledgeClient(call_id, "tok", agent=agent, base_url="http://k", transport=httpx.MockTransport(self.ahandle))

    def sent(self) -> list[str]:
        return self.started


@pytest.fixture(autouse=True)
def _ack_at_the_default(monkeypatch):
    monkeypatch.setenv("SPEECH_ACK_DELAY", "0.8")
    monkeypatch.setenv("SPEECH_KNOWLEDGE_ACK", "1")   # off by default: these scenarios run with the ack on


def acks(h) -> int:
    return h.tts.requests.count(lines.ACK_WAIT)


# (a) a new subject after Premier


def test_a_new_subject_after_premier_is_searched_plain_alone_and_the_premier_passage_is_never_cited(tmp_path, placement):
    both = f"{QEVERY} {QPREM}"
    fk = Gauge({QPREM: PREMIER_FEE, QEVERY: EVERYDAY_FEE, both: PREMIER_FEE}, holds={QPREM: 0.3, QEVERY: 0.3, both: 0.3})
    h = kharness(tmp_path, knowledge=fk, audio=0.2,
                 responses=[say(QPREM, "The Premier account costs £12 a month [1]."), say(QEVERY, "The Everyday account has no monthly charge [2].")])
    h.run(QPREM); h.run(QEVERY)
    h.close()
    assert fk.sent() == [QPREM, QEVERY] and fk.peak == 1   # the topic search is never sent, and never two in flight to the provider
    assert h.knowledge_log()[-1]["passages"] == ["current-account-everyday#1"]
    assert "Premier" not in h.assistant_texts()[-1] and acks(h) == 0


# (b) a follow-up that names no product: topic first, masked in both queries, the ack only while the search runs


def follow_up(tmp_path, hold):
    line = f"and what about the fee? my card is {CARD}"
    fk = Gauge({QPREM: PREMIER_FEE})
    h = kharness(tmp_path, knowledge=fk, audio=0.2,
                 responses=[say(QPREM, "The Premier account costs £12 a month [1]."), say(line, "The fee is £12 a month [1].")])
    joined = search_query(mask_search(f"{line} {QPREM}", h.call_id))
    fk.results[joined], fk.holds[joined] = PREMIER_FEE, hold
    h.run(QPREM); h.run(line)
    h.close()
    return h, fk, line


def test_a_follow_up_joins_the_topic_first_and_a_card_number_is_withheld_in_both_queries_one_search_at_a_time(tmp_path, placement):
    h, fk, line = follow_up(tmp_path, 0.3)
    sent = fk.sent()
    plain = "and what about the fee? my card is [number withheld]"   # the topic's passage shares no content word with the line, so the plain search follows it
    assert sent == [QPREM, f"{plain} {QPREM}", plain]
    assert not any(part in json.dumps(r.content.decode()) for r in fk.requests for part in ("4539", "0343", "6467")) and fk.peak == 1
    assert h.knowledge_log()[-1]["searches"] == 2


def test_the_ack_plays_at_point_eight_only_when_the_search_is_still_running(tmp_path):
    slow, fk, _ = follow_up(tmp_path, 1.2)
    assert acks(slow) == 1 and slow.knowledge_log()[-1]["ack_at_ms"] in range(750, 900) and fk.peak == 1
    quick, _, _ = follow_up(tmp_path / "quick", 0.3)
    assert acks(quick) == 0 and quick.knowledge_log()[-1]["ack_at_ms"] is None


# (c) a hand-off with the pre-search on and a subject-changing line


def test_a_hand_off_with_a_subject_changing_line_searches_only_after_the_transfer_is_allowed(tmp_path, monkeypatch):
    h, log = handed_off(tmp_path, monkeypatch, ask=QEVERY, earlier=QPREM, results={QEVERY: EVERYDAY_FEE, QPREM: PREMIER_FEE})
    assert log == ["search", "join"] and [c[0] for c in h.knowledge.calls] == [QEVERY] and h.deps.presearch is None


def test_a_refused_transfer_sends_nothing_even_for_a_subject_changing_line(tmp_path, monkeypatch):
    h, log = handed_off(tmp_path, monkeypatch, ask=QEVERY, earlier=QPREM, refused=True)
    assert h.knowledge.calls == [] and "search" not in log and h.deps.presearch is None


def test_the_caller_speaking_during_the_hand_off_never_makes_a_second_search_in_flight(tmp_path):
    fk = Gauge({QEVERY: EVERYDAY_FEE, QPREM: PREMIER_FEE}, holds={QEVERY: 0.5, QPREM: 0.1})
    h = kharness(tmp_path, knowledge=fk)
    deps, client = h.deps, fk.client(h.call_id, "products_loans")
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
        task = asyncio.create_task(ground(client, QEVERY, deps, (), "", lambda stage: None, lambda: None))
        deps.presearch = handoff_presearch.Presearch(handoff_presearch.key(deps, "products_loans", (), QEVERY), task, 0.0)
        await asyncio.sleep(0.01)
        await agent._search(client, QPREM)   # the caller's later words
        assert task.done() and deps.presearch is None
    asyncio.run(go())
    assert fk.sent() == [QEVERY, QPREM] and fk.peak == 1


# (d) the alias is applied after the mask


def test_the_alias_applies_after_the_mask_so_a_card_number_and_a_year_stay_withheld_in_the_one_search(tmp_path):
    heard = f"What did the Premiere account cost in 2025, my card is {CARD}"
    fk = Gauge({})
    h = kharness(tmp_path, knowledge=fk, responses=[say(heard, "I don't have that information.")])
    h.run(heard)
    h.close()
    sent = fk.sent()[0]
    assert "Premier " in sent and "Premiere" not in sent and not {"2025", "4539", "6467"} & set(sent.split())
    assert sent == search_query(mask_search(heard.replace("Premiere", "Premier"), "c1")) and fk.peak == 1


# (e) the decline line by cause, after a search that ran past the ack


@pytest.mark.parametrize("reply,line", [(httpx.Response(503, json={"reason": "deadline"}), lines.KNOWLEDGE_SLOW),
                                        (httpx.Response(503, json={"reason": "breaker_open"}), lines.KNOWLEDGE_DOWN)], ids=["deadline", "breaker_open"])
def test_a_decline_after_a_slow_search_says_the_line_for_its_cause_and_offers_a_person(tmp_path, reply, line):
    fk = Gauge({QPREM: PREMIER_FEE}, holds={QEVERY: 1.2}, replies={QEVERY: reply})
    h = kharness(tmp_path, knowledge=fk, audio=0.2, responses=[say(QPREM, "The Premier account costs £12 a month [1].")])
    h.run(QPREM); h.run(QEVERY)
    assert h.assistant_texts()[-1] == line + " " + lines.HUMAN_OFFER and acks(h) == 1 and fk.peak == 1


# (f) the flags default off where specified


def test_the_hand_off_flags_and_the_ack_default_off_in_code_budget_and_compose(monkeypatch):
    for env in ("HANDOFF_PRESEARCH", "WARM_AT_HANDOFF", "SPEECH_KNOWLEDGE_ACK"):
        monkeypatch.delenv(env, raising=False)
    assert not handoff_presearch.enabled() and not prefix_warm.WARM_AT_HANDOFF
    assert pace.settings({}).knowledge_ack is False
    code, env = latency_budget.CODE, latency_budget.COMPOSE_ENV
    assert code["handoff_presearch"][0] is False and code["warm_at_handoff"][0] is False and code["knowledge_ack"][0] is False
    assert (env["HANDOFF_PRESEARCH"][0], env["WARM_AT_HANDOFF"][0], env["SPEECH_KNOWLEDGE_ACK"][0]) == ("0", "0", "0")
    text = (ROOT / "deploy" / "compose.yaml").read_text()
    for default in ("HANDOFF_PRESEARCH: ${HANDOFF_PRESEARCH:-0}", "WARM_AT_HANDOFF: ${WARM_AT_HANDOFF:-0}", "SPEECH_KNOWLEDGE_ACK: ${SPEECH_KNOWLEDGE_ACK:-0}"):
        assert default in text


# (g) the mask, the subject change and the pre-search together: a card number and a tool-issued reference


def issued_deps(opt_in):
    from test_masking_issued_ids import deps, issue
    d = deps(opt_in)
    issue(d, "ORD-4821", "order number")
    return d


def test_a_card_number_in_a_follow_up_is_withheld_in_every_search_and_in_speech_and_a_tool_issued_reference_only_on_an_opt_in(tmp_path):
    line = f"and what about the fee? my card is {CARD}"
    fk = Gauge({QPREM: PREMIER_FEE})
    h = kharness(tmp_path, knowledge=fk, audio=0.2,
                 responses=[say(QPREM, "The Premier account costs £12 a month [1]."), say(line, f"The fee is £12 a month [1]. I heard {CARD}.")])
    joined = search_query(mask_search(f"{line} {QPREM}", h.call_id))
    fk.results[joined] = PREMIER_FEE
    h.run(QPREM); h.run(line)
    h.close()
    assert len(fk.sent()) >= 2 and fk.peak == 1
    assert not any(part in r.content.decode() for r in fk.requests for part in ("4539", "0343", "6467"))
    assert not any(part in " ".join(h.assistant_texts()) for part in ("4539", "0343", "6467"))
    spoken = "Order number 4821 is shipped."
    assert mask_speech(spoken, common.call_vocab(issued_deps(False)), common.speakable_ids(issued_deps(False))) == "Order number is shipped."
    d = issued_deps(True)
    assert mask_speech(spoken, common.call_vocab(d), common.speakable_ids(d)) == spoken
    assert "4539" not in mask_speech(f"Order number 4821 and card {CARD}.", common.call_vocab(d), common.speakable_ids(d))


# (h) the follow-up's searches share one budget: each gets what is left, and a spent budget declines by its cause

TOPIC_PASSAGE = {"status": "ok", "passages": [{"document": "Premier account", "text": "The Premier account costs 12 a month."}]}
FOLLOW_UP = f"and what about the fee? my card is {CARD}"   # the card words name nothing the topic's passage has, so the plain search follows


class Budgeted:
    """A client whose n-th search takes `steps[n][0]` seconds and then answers or raises `steps[n][1]`; it keeps the budget each was sent."""

    def __init__(self, steps):
        self.steps, self.budgets = steps, []

    async def search(self, query, tags=(), past=None, budget_s=None, speculative=False):
        hold, result = self.steps[len(self.budgets)]
        self.budgets.append(budget_s)
        await asyncio.sleep(hold)
        if isinstance(result, Exception):
            raise result
        return result


def ground_follow_up(monkeypatch, steps):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 1.0)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)   # these sizes test the sharing of one budget; the real floor is 1.5 s
    client, deps = Budgeted(steps), types.SimpleNamespace(call_id="c1")

    async def go():
        began = asyncio.get_running_loop().time()
        try:
            return await ground(client, FOLLOW_UP, deps, (), QPREM, lambda stage: None, lambda: None), None
        except Exception as e:
            return None, e
        finally:
            elapsed.append(asyncio.get_running_loop().time() - began)
    elapsed: list[float] = []
    result, error = asyncio.run(go())
    return client, result, error, elapsed[0]


def test_each_search_of_a_follow_up_is_sent_what_is_left_of_the_one_budget(monkeypatch, clock_bound):
    client, result, error, elapsed = ground_follow_up(monkeypatch, [(0.3, TOPIC_PASSAGE), (0.1, {"status": "not_in_context", "passages": []})])
    assert error is None and len(client.budgets) == 2
    assert not clock_bound or elapsed <= 1.0
    assert client.budgets[0] == pytest.approx(0.5, abs=0.05) and client.budgets[1] == pytest.approx(0.7, abs=0.1)   # the topic search keeps the plain one's floor back


@pytest.mark.parametrize("plain,line", [((5.0, None), lines.KNOWLEDGE_SLOW),
                                        ((0.0, KnowledgeUnavailable("status 503", "breaker_open")), lines.KNOWLEDGE_DOWN)], ids=["plain_runs_out", "plain_breaker_open"])
def test_a_rejected_topic_search_then_a_plain_one_that_fails_declines_by_its_cause_within_the_budget(monkeypatch, plain, line, clock_bound):
    client, result, error, elapsed = ground_follow_up(monkeypatch, [(0.3, TOPIC_PASSAGE), plain])
    assert result is None and knowledge_search.down_line(error) == line
    assert not clock_bound or elapsed <= 1.05
    assert client.budgets[1] < 1.0 - 0.25   # the plain search was sent what the topic search left


def test_a_spent_budget_sends_no_plain_search_and_declines_slow(monkeypatch, clock_bound):
    client, result, error, elapsed = ground_follow_up(monkeypatch, [(0.8, TOPIC_PASSAGE)])
    assert result is None and isinstance(error, TimeoutError) and len(client.budgets) == 1
    assert not clock_bound or elapsed <= 1.0
    assert knowledge_search.down_line(error) == lines.KNOWLEDGE_SLOW


@pytest.mark.parametrize("plain,line", [(httpx.Response(503, json={"reason": "deadline"}), lines.KNOWLEDGE_SLOW),
                                        (httpx.Response(503, json={"reason": "breaker_open"}), lines.KNOWLEDGE_DOWN)], ids=["deadline", "breaker_open"])
def test_the_caller_never_hears_the_rejected_topic_passage_when_the_plain_search_fails(tmp_path, monkeypatch, plain, line):
    monkeypatch.setattr(knowledge_search, "PREFETCH_BUDGET", 1.5)
    monkeypatch.setattr(knowledge_search, "MIN_SEARCH_S", 0.5)
    fk = Gauge({QPREM: PREMIER_FEE})
    h = kharness(tmp_path, knowledge=fk, audio=0.2, responses=[say(QPREM, "The Premier account costs £12 a month [1].")])
    joined = search_query(mask_search(f"{FOLLOW_UP} {QPREM}", h.call_id))
    fk.results[joined], fk.holds[joined] = PREMIER_FEE, 0.3
    fk.replies[search_query(mask_search(FOLLOW_UP, h.call_id))] = plain
    h.run(QPREM); h.run(FOLLOW_UP)
    h.close()
    assert h.assistant_texts()[-1] == line + " " + lines.HUMAN_OFFER and fk.peak == 1 and len(fk.sent()) == 3

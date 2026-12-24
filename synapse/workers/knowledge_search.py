"""The knowledge search of one agent's replies: the prefetch the turn hook waits for, the early search beside the record read,
the one begun on the final transcript (knowledge_spec), the masking every query gets before it leaves, and the search's
own stage on the turn. workers.knowledge.Grounding mixes it in."""
import asyncio
import json
import logging
import re
import time

from livekit.agents import RunContext, function_tool, llm

from synapse.errlog import task_failed
from synapse.guard import mask_search, search_strict, whole_enough
from synapse.knowledge.answers import (
    EMPTY_QUERY,
    MAX_SEARCHES_PER_REPLY,
    SEARCH_LIMIT,
    asks_about_past,
    asks_for_human,
    is_ack,
    is_follow_up,
    is_routing,
    is_unclear,
    names_new_subject,
    search_query,
    search_result_text,
    select_current,
    shares_content_word,
    worth_searching,
)
from synapse.knowledge.pastrange import PastRange, past_range, utc_today
from synapse.knowledge.quote import Formatted
from synapse.workers import lines
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.common import audit_rows, call_vocab
from synapse.workers.knowledge_client import (
    NOT_IN_CONTEXT,
    TIMEOUT,
    TRANSIENT_REASONS,
    KnowledgeClient,
    KnowledgeUnavailable,
    NoPastEdition,
    PastUnavailable,
)
from synapse.workers.knowledge_spec import Speculation, Started

log = logging.getLogger("synapse.workers.knowledge")  # one logger for the grounding of a reply, whichever part logs
BLOCK_ID = "knowledge-block:"  # id prefix of the passage message this agent adds to a reply's context
PREFETCH_BUDGET = TIMEOUT + 0.5  # the whole prefetch, follow-up search included: two searches must not stack
MIN_SEARCH_S = 1.5  # below the time a provider usefully needs (its hop back alone takes 0.2 s) a second search is wasted: it is not sent
UNAVAILABLE = "unavailable"
SEARCH_SUBJECT = "Synapse"   # who the documents are about; frozen cite_passages and the seed agent prompts name it too (tests/test_domain_pack.py)
SEARCH_TOOL_DOC = (f"Search the reference documents. Call it when you have no passages for a question about {SEARCH_SUBJECT}.\n\n"
                   "Args:\n    query: a short question or a few keywords\n")   # the tool's docstring, which the model is sent


def _doc(text: str):
    def put(fn):
        fn.__doc__ = text
        return fn
    return put
_SECRET_WORD = re.compile(r"\b(?:memorable|security|pin|digits?|password|secret|answer|born|birth|dob|verify|verification)\b", re.IGNORECASE)   # a year said anywhere beside these may be a secret one: withheld, on doubt
_WEAK_WORD = frozenset({"card", "account", "number", "code", "sort"})   # common in plain fee questions: withhold only when this close to the year
_YEAR_TOKEN = re.compile(r"(?:19|20)\d{2}")
_NEAR = 2   # 4 would withhold "the card fee in 2025"


def _secret_near_year(raw: str) -> bool:
    words = re.findall(r"\w+", raw.lower())
    years = [i for i, w in enumerate(words) if _YEAR_TOKEN.fullmatch(w)]
    return any(abs(i - j) <= _NEAR for i in years for j, w in enumerate(words) if w in _WEAK_WORD)


def down_line(e: Exception) -> str:
    """The fixed line for a search that gave no answer: no edition reaches back to the period (a plain answer), the past could not be read, or the service is down."""
    if isinstance(e, NoPastEdition):
        return f"{lines.PAST_NONE} {e.note}".strip()
    if isinstance(e, PastUnavailable):
        return lines.PAST_DOWN
    transient = isinstance(e, TimeoutError) or getattr(e, "reason", "") in TRANSIENT_REASONS   # our own budget ran out, or the service said so
    return lines.KNOWLEDGE_SLOW if transient else lines.KNOWLEDGE_DOWN


def last_user(items: list) -> int | None:
    return next((i for i in range(len(items) - 1, -1, -1) if items[i].type == "message" and items[i].role == "user"
                 and not items[i].id.startswith(BLOCK_ID)), None)


def earlier_question(items: list) -> str:
    """The newest caller line of `items` that the documents could answer: a routing request ("connect me to...") is not one."""
    return next((t for m in reversed(items) if m.type == "message" and m.role == "user" and not m.id.startswith(BLOCK_ID)
                 and worth_searching(t := m.text_content or "") and not is_routing(t)), "")


def masked_query(raw: str, deps: CallDeps) -> str:
    return mask_search(raw, deps.call_id, call_vocab(deps))


def past_of(raw: str, deps: CallDeps) -> PastRange | None:
    """The period the caller's own words name. Where the mask is strict (a date of birth, a PIN) or the line names a secret (a strict word anywhere, a weak one beside the year), the dates stay in the caller's words: only that it is a past question is sent."""
    past = past_range(raw, utc_today())
    return PastRange() if past and (_SECRET_WORD.search(raw) or _secret_near_year(raw) or search_strict(raw, deps.call_id, call_vocab(deps))) else past


def joins_topic(masked: str, topic: str) -> bool:
    """A follow-up that names no product other than the last topic's leans on that topic: a line naming a new one changes the subject."""
    return bool(topic) and is_follow_up(masked) and not names_new_subject(masked, topic)


async def ground(client: KnowledgeClient, raw: str, deps: CallDeps, tags: tuple[str, ...], topic: str, mark, sent,
                 speculative: bool = False) -> tuple[list[dict], float]:
    """The caller's words; for a follow-up ("am I qualified for it" names none) the same words with the last topic go first,
    and the plain words only when that search is below the floor or fails, or finds nothing that shares a content word with the
    line (answers.shares_content_word), one after the other: a provider takes one at a time. Together they take at most PREFETCH_BUDGET:
    each gets what is left, and when under MIN_SEARCH_S is left the second search is not sent: the none already held is used, and with none held it is a TimeoutError (as when the budget ends mid-search).
    Only a line that reads as a follow-up (answers.is_follow_up) and names no product new to the topic sends the topic search:
    any other gets one search, its none final. `sent` is called before each /search request.
    Returns the replies to observe, the one to use last, and the wall time they came; nothing of this turn's draft is
    touched, so it can run early. The words are masked for search here, the one place a query leaves the process."""
    masked = masked_query(raw, deps)
    past = past_of(raw, deps)   # from the caller's own words: the masked query has lost a year
    queries = [search_query(masked)]
    joined = joins_topic(masked, topic)
    if joined:
        # the whole query masked: the topic was masked for the record, not for search
        queries.insert(0, search_query(masked_query(f"{raw} {topic}", deps)))
    mark("search_sent")
    bodies = []
    loop = asyncio.get_running_loop()
    end = loop.time() + PREFETCH_BUDGET
    for i, query in enumerate(queries):
        if (left := end - loop.time()) < MIN_SEARCH_S and i:   # the first search always goes
            if bodies:   # a topic none: the plain search has no time, the none is the answer
                break
            raise TimeoutError("search budget spent")
        reserve = MIN_SEARCH_S * (len(queries) - 1 - i)   # the topic search leaves the plain one its floor: it never takes the whole budget
        sent()
        try:
            async with asyncio.timeout(left):
                body = await client.search(query, tags=tags, past=past, budget_s=min(max(left - reserve, MIN_SEARCH_S), left, TIMEOUT), speculative=speculative)
        except Exception as e:
            if i == len(queries) - 1 and not bodies:   # a none already in hand is a valid answer: a failed last search does not discard it
                raise
            log.warning("call %s: a knowledge search failed: %s", deps.call_id, type(e).__name__)   # the plain search is still asked
            continue
        if joined and i == 0 and body["status"] != NOT_IN_CONTEXT and not shares_content_word(masked, topic, body["passages"]):
            continue   # the last topic's passage answers nothing the line says: not kept, so a failed plain search is not covered by it
        bodies.append(body)
        if body["status"] != NOT_IN_CONTEXT:
            break
    mark("ground_returned")
    return bodies, time.time()


async def end_presearch(deps: CallDeps) -> None:
    """A hand-off's search still in flight ends before any other search starts: one at a time per provider."""
    from synapse.workers import handoff_presearch  # it imports this module
    await handoff_presearch.drop(deps)


class Searching:
    """The search half of Grounding, the model's search tool with it. The host gives session, agent, label, tags, sources,
    prefetching, checking, _asked, _question, _topic, _closes, _filler, _filler_after_delay, _observe, _refusal and _searches."""

    def _init_search(self) -> None:
        self._prefetched: dict | None = None  # {"id", "texts", "result"} for the question the hook or llm_node last looked at
        self._early: tuple[str, asyncio.Task, float, str] | None = None  # (message id, search, loop time it started, where) from screened
        self._spec = Speculation(self._may_search_early, lambda raw: self._search(self.session.userdata.knowledge, raw, True), self._requests,
                                 lambda raw: whole_enough(raw, call_vocab(self.session.userdata)))
        self._down_line = ""  # why the last search gave no answer, as a line: a past edition that could not be retrieved is never said as "there is none"
        self._spoken: Started | None = None  # the search the final transcript started for this turn's words, until screened takes it

    async def prefetch(self, text: str, filler: bool = True, early: tuple[asyncio.Task, float, str] | None = None) -> Formatted | str:
        """Search with the caller's words. A passage block, or NOT_IN_CONTEXT or UNAVAILABLE for a fixed line. `filler`
        is False inside llm_node, where a line would play after the answer. `early`: the search `screened` started for
        these words, when, and where (transcript or commit); the budget counts from then."""
        deps: CallDeps = self.session.userdata
        if deps.knowledge is None:
            return UNAVAILABLE
        began = early[1] if early else asyncio.get_running_loop().time()
        filler = asyncio.create_task(self._filler_after_delay(began)) if filler else None
        if filler:
            filler.add_done_callback(task_failed("knowledge filler"))
        ended = None
        try:
            async with asyncio.timeout_at(began + PREFETCH_BUDGET):
                try:
                    bodies, ended = await (early[0] if early else self._search(deps.knowledge, text))
                except KnowledgeUnavailable as e:
                    if not (early and e.reason == "busy"):
                        raise
                    early = None   # recorded as the turn's own search, which this is
                    bodies, ended = await self._search(deps.knowledge, text)   # the early one was speculative: refused at a taken slot, the turn's own waits its turn
        except Exception as e:
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            self._down_line = down_line(e)
            return UNAVAILABLE
        finally:
            if filler:
                filler.cancel()
            self._search_stage(began, ended, early[2] if early else "turn" if filler else "reply", self._requests(text))
        self._early_kept = early is not None
        for body in bodies:
            self._observe(body)
        if body["status"] == NOT_IN_CONTEXT:
            return NOT_IN_CONTEXT
        current = select_current(body["passages"], asks_about_past(self._asked or text, utc_today()))
        cap = getattr(getattr(self.agent, "pinned", None), "max_passages", None)  # the guardrail's cap, over the service's top_k
        formatted = self.sources.number(current[:cap] if cap else current)
        return formatted if formatted.text else NOT_IN_CONTEXT

    def _search_stage(self, began: float, ended: float | None, source: str, searches: int) -> None:
        """The search's own stage on the turn (the knowledge stage spans the whole reply), from its start (before the commit
        when the final transcript started it) to its reply, or to now for one that failed or ran out of time."""
        if (turns := getattr(getattr(self.session.userdata, "evidence", None), "turns", None)) is None:
            return
        now = time.time()
        turns.stage("knowledge_search", now - (asyncio.get_running_loop().time() - began), ended or now,
                    {"synapse.knowledge.search_from": source, "synapse.knowledge.searches": searches})

    def _requests(self, raw: str) -> int:
        """/search requests one _search sends at most: the follow-up topic adds the second, sent only when the first is below the floor."""
        return 2 if joins_topic(self._masked(raw), self._topic) else 1

    def _masked(self, raw: str) -> str:
        return masked_query(raw, self.session.userdata)

    def _past(self, raw: str) -> PastRange | None:
        return past_of(raw, self.session.userdata)

    def _left_s(self) -> float | None:
        """What is left of this turn's one search budget (counted from the turn's start, as the prefetch's is); None before a turn began."""
        return None if self._began is None else self._began + PREFETCH_BUDGET - time.monotonic()

    def _count_sent(self) -> None:
        self._sent += 1

    async def _search(self, client: KnowledgeClient, raw: str, speculative: bool = False) -> tuple[list[dict], float]:
        await end_presearch(self.session.userdata)
        return await ground(client, raw, self.session.userdata, self.tags, self._topic, self._mark, self._count_sent, speculative)

    async def _look_up(self, message_id: str, texts: set[str], raw: str, filler: bool = True) -> Formatted | str | None:
        """The prefetch for this question, kept so a repeat call for the same message does not search again."""
        early, self._early = self._early, None
        # one the turn cancelled (a guard flag) is not used: this search starts after the flag, as it would have without it
        early = early[1:] if early and early[0] == message_id and not (early[1].cancelled() or early[1].cancelling()) else None
        result = await self.prefetch(raw, filler, early) if self._searches_for(raw) else None
        self._prefetched = {"id": message_id, "texts": texts, "result": result}
        return result

    def _stored(self, message: llm.ChatMessage | None) -> dict | None:
        p = self._prefetched
        return p if p and message and (message.id == p["id"] or message.text_content in p["texts"]) else None

    @staticmethod
    def _searches_for(raw: str) -> bool:
        return worth_searching(raw) and not asks_for_human(raw)

    def _worth_early(self, raw: str, answering: bool) -> bool:
        return self.prefetching and not answering and self.session.userdata.knowledge is not None and not is_ack(raw) \
            and not is_unclear(raw) and self._searches_for(raw)

    def _may_search_early(self, raw: str) -> bool:
        """The final transcript's search: only where the turn's own early search would start for the same words."""
        deps: CallDeps = self.session.userdata
        if (engine := getattr(deps, "engine", None)) is not None and engine.may_take():  # a collect step's answer never leaves
            return False
        return self.agent.may_search_early(raw, deps) and self._worth_early(raw, self._closes and getattr(deps, "closing", "") == "asked")

    def _key(self) -> tuple[str, str]:
        """What a search's result depends on besides the words: the follow-up topic, and the tier the agent was last told
        (a change in the end-of-turn wait searches again; call-state lowers the tier per request)."""
        return self._topic, self.agent._told_tier()

    def transcribed(self, text: str) -> None:
        self._spec.transcribed(text, self._key())

    def stt_closed(self) -> None:
        """The agent's STT stream closed (a pause for a task, an exit): no words or search carry into a later turn."""
        self._spec.reset()
        if self._spoken is not None:
            self._spoken.task.cancel()
            self._spoken = None

    def screened(self, new_message) -> asyncio.Task | None:
        """The screen passed this turn: the search it will make (_turn) starts now, beside the record read, unless the final
        transcript already started it for exactly these words. Only the network part runs early; what it brings is observed
        when _turn takes it."""
        raw, answering = self._heard
        spoken, self._spoken = self._spoken, None
        if not self._worth_early(raw, answering):
            if spoken is not None:
                spoken.task.cancel()
            return None
        if spoken is not None:
            self._early = new_message.id, spoken.task, spoken.at, "transcript"
            return spoken.task
        task = asyncio.create_task(self._search(self.session.userdata.knowledge, raw, True))
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # an unused one's error is not "never retrieved"
        self._early = new_message.id, task, asyncio.get_running_loop().time(), "commit"
        return task

    def turn_start(self, new_message) -> asyncio.Task | None:
        raw = new_message.text_content or ""
        self._began, self._first, self._asked = time.monotonic(), None, raw
        self._heard_eot(new_message)
        try:
            answering = self._closes and self.session.userdata.closing == "asked"  # read before the base hook marks it answered
        except RuntimeError:
            answering = False
        self._heard = raw, answering
        requests = self._spec.sent
        self._spoken, outcome = self._spec.take(raw, self._key())
        if outcome != "none":  # ids and counts only: the hit rate and the extra /search load of the search begun on the transcript
            log.info(json.dumps({"event": "knowledge_spec", "call_id": self.session.userdata.call_id, "agent": self.label,
                                 "outcome": outcome, "requests": requests}))
        return self._spoken.task if self._spoken else None  # a turn dropped before screened takes it cancels it

    @function_tool
    @timed_tool
    @_doc(SEARCH_TOOL_DOC)
    async def search_knowledge(self, context: RunContext[CallDeps], query: str) -> str:
        deps: CallDeps = context.userdata

        def audited(outcome: str, code: str) -> None:  # codes only: the query never reaches the audit
            audit_rows(deps.call_id, self.label, [("tools.call", outcome, code)], resource="tool:search_knowledge")
        q = search_query(self._masked(query))  # the model's query may carry what the caller said
        if not q:
            audited("refused", "tool_bad_params")
            return EMPTY_QUERY
        if self._searches >= MAX_SEARCHES_PER_REPLY:
            audited("refused", "tool_cap")
            return SEARCH_LIMIT
        self._searches += 1
        body = None
        await end_presearch(deps)
        try:
            async with self.checking(context, self._filler, self._wait_s()):
                if deps.knowledge is None:
                    raise KnowledgeUnavailable("no client")
                left = self._left_s()
                if left is not None and left < MIN_SEARCH_S:   # as the prefetch: no time for a useful search, it is not sent
                    raise KnowledgeUnavailable("search budget spent", "timeout")
                self._mark("search_sent")
                self._sent += 1
                body = await deps.knowledge.search(q, tags=self.tags, past=self._past(self._asked or self._question),
                                                   budget_s=None if left is None else min(left, TIMEOUT))
                self._mark("ground_returned")
                self._observe(body)
        except Exception as e:
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            if isinstance(e, KnowledgeUnavailable):
                self._refusal = down_line(e)
        if body is None:
            audited("error", "tool_unavailable")
        else:
            audited("success", "tool_ok")
        # the caller's words decide whether a past edition is shown, never the model's query
        return search_result_text(body, self.sources, asks_about_past(self._asked or self._question, utc_today()))

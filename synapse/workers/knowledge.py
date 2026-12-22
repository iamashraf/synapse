"""The knowledge specialists: they answer from bank reference passages, and the code checks every sentence they say.

Passages are untrusted data. They reach the model only through format_passages (screened and quoted), as a user
message or a tool result, and live for one reply. The model never decides whether a fixed line is spoken: code does."""
import asyncio
import functools
import hashlib
import importlib
import json
import logging
import math
import os
import re
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import NamedTuple

import httpx
from livekit.agents import RunContext, StopResponse, function_tool, llm
from livekit.agents.telemetry import tracer
from opentelemetry import trace

from synapse.guard.profile import MaxSentencesCheck, TopicCheck
from synapse.errlog import task_failed
from synapse.knowledge.answers import (EMPTY_QUERY, MAX_SEARCHES_PER_REPLY, NO_PASSAGES, OLD_SEARCH, SEARCH_LIMIT, Sources, asks_about_past,
                                       asks_for_advice, asks_for_human, is_ack, is_farewell, is_routing, is_unclear, search_query, search_result_text, select_current, worth_searching)
from synapse.guard import KEEP_MAX, mask_display, public_numbers
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.passages import DOMAIN_TAGS
from synapse.knowledge.settings import MAX_TOP_K, RetrievalSettings
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.knowledge.escalation import AttachedPassage, KnowledgeAttachment, offer_trigger, regulated_topic
from synapse.knowledge.quote import Formatted
from synapse.tls.clients import async_transport
from synapse.tracing import AGENT_HEADER
from synapse.workers import lines, pace
from synapse.workers.escalation_lines import ESCALATION, escalation_line
from synapse.workers.human import speak_answer
from synapse.workers.output import CodeSaysOffer
from synapse.workers.base import INSTRUCTIONS_ID, CallDeps, timed_tool
from synapse.workers.closing import can_close, close, say_goodbye
from synapse.workers.common import VAD_PREFIX_PADDING, _trace_headers, audit_rows, record_dropped

log = logging.getLogger(__name__)
TIMEOUT = knowledge_timeout_s()
RETRY_AFTER = 0.2
PREFETCH_BUDGET = TIMEOUT + 0.5  # the whole prefetch, follow-up search included: two searches must not stack
# A waiting line is about 1.8 s of audio and the answer queues behind it (1.83 s at the median, n10d): said before a
# reply that starts sooner than this, it only makes the answer later
FILLER_WORTH_S = 1.5
MAX_PASSAGES = MAX_TOP_K  # an agent's top_k may be set up to this on the Answer search page
MAX_ANSWER_BYTES = 65536
RECORD_TIMEOUT = 2.0
NO_CHECK = {"citation": "not_run", "figures": "not_run", "advice": "not_run", "currency": "not_run"}
PASSAGE_KEYS = ("passage_id", "document", "heading_path", "effective_date", "superseded_by", "text")
BLOCK_ID = "knowledge-block:"  # id prefix of the passage message this agent adds to a reply's context
FEEDBACK_ANSWER = ("The caller is answering your question about how the call was. If that is all they say, do not search and do not "
                   "repeat an earlier answer: call end_call. If they ask a new question, answer it and do not call end_call.")
NOT_IN_CONTEXT, UNAVAILABLE = "not_in_context", "unavailable"


def placement(value: str) -> str:
    if value not in ("prefetch", "llm_node"):
        raise ValueError(f"KNOWLEDGE_PLACEMENT must be prefetch or llm_node, not {value!r}")
    return value


PLACEMENT = placement(os.environ.get("KNOWLEDGE_PLACEMENT", "prefetch"))


class KnowledgeUnavailable(Exception):
    pass


class KnowledgeClient:
    def __init__(self, call_id: str, worker_token: str, *, agent: str, base_url: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, caller_sid: Callable[[], str | None] = lambda: None):
        self.call_id = call_id
        self._sid = caller_sid

        async def sid_header(request: httpx.Request) -> None:
            if sid := self._sid():
                request.headers["X-Caller-Sid"] = sid
        base_url = base_url or os.environ.get("KNOWLEDGE_URL", "http://127.0.0.1:8802")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, sid_header]}, transport=transport or async_transport(base_url), timeout=TIMEOUT)

    async def aclose(self) -> None:
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    async def record(self, r: dict) -> None:
        """Post one answer record. Never raises: a record that cannot be stored is logged and the reply is unharmed.
        One retry on a transport error, which is safe because the service adds each answer_id once."""
        try:
            for attempt in range(2):
                try:
                    resp = await self._http.post("/answers", json=r, timeout=RECORD_TIMEOUT)
                    break
                except httpx.TransportError:
                    if attempt:
                        raise
            if resp.status_code != 200:
                log.warning("call %s: answer record not stored: status %d", self.call_id, resp.status_code)
        except Exception as e:
            log.warning("call %s: answer record not stored: %s", self.call_id, type(e).__name__)

    async def search(self, query: str, tag: str | None = None, tags: tuple[str, ...] = (), cache_key: str | None = None) -> dict:
        """The service's answer, checked. The tier asked for is always verified: the service lowers it to the caller's
        real tier from call state. One retry on a connect error only: a timeout is not retried, it only delays the fixed line."""
        body = {"call_id": self.call_id, "query": query, "tier": "verified"}
        if tag:
            body["tag"] = tag
        if tags:
            body["tags"] = list(tags)
        if cache_key:
            body["cache_key"] = cache_key
        for attempt in range(2):
            try:
                r = await self._http.post("/search", json=body)  # the request hook adds X-Caller-Sid
                break
            except httpx.TransportError as e:
                if attempt or not isinstance(e, httpx.ConnectError):
                    raise KnowledgeUnavailable("transport error") from None
                await asyncio.sleep(RETRY_AFTER)
        if r.status_code == 422:
            raise ValueError("the knowledge service refused the request")
        if r.status_code != 200 or len(r.content) > MAX_ANSWER_BYTES:
            raise KnowledgeUnavailable(f"status {r.status_code}")
        try:
            data = r.json()
            if data["status"] not in ("ok", NOT_IN_CONTEXT):
                raise KeyError("status")
            passages = data["passages"]
            if len(passages) > MAX_PASSAGES:
                raise ValueError("too many passages")
            for p in passages:
                if any(k not in p for k in PASSAGE_KEYS) or not all(isinstance(p[k], str) for k in ("passage_id", "document", "heading_path", "text")):
                    raise KeyError("passage")
                date.fromisoformat(p["effective_date"])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise KnowledgeUnavailable("bad answer") from None
        return data


def currency_check(shown, past: bool) -> str:
    """A superseded passage shown for a question that did not ask about the past is a failure."""
    return "fail" if not past and any(p.get("superseded_by") for p in shown) else "pass"


def checks_for(status: str, failures, shown, past: bool) -> dict[str, str]:
    if status in ("refused_in_code", "model_error", "ack", UNAVAILABLE):
        return dict(NO_CHECK)
    return {"citation": "fail" if "uncited" in failures or "source" in failures else "pass", "figures": "fail" if "figures" in failures else "pass",
            "advice": "fail" if "advice" in failures else "pass", "currency": currency_check(shown, past)}


LABEL = {"refused_in_code": "refused_below_floor", "replaced": "uncited", "model_error": "model_error"}  # the caller page's name for a reply with no source


def _no_tokens() -> dict[str, int]:
    return {"input": 0, "cache_read": 0, "cache_creation": 0, "output": 0}


_SPEECH_VAR = ("livekit.agents.voice.agent_activity", "_SpeechHandleContextVar")
_WARNED_NO_SPEECH_HANDLE = False


def _speech_var():
    """The library's private context variable that holds the reply's speech handle, or None (one warning) when a library
    upgrade removed or changed it."""
    global _WARNED_NO_SPEECH_HANDLE
    try:
        module, name = _SPEECH_VAR
        return getattr(importlib.import_module(module), name)
    except Exception as e:
        if not _WARNED_NO_SPEECH_HANDLE:
            _WARNED_NO_SPEECH_HANDLE = True
            log.warning("no offer is armed: the library's speech handle lookup failed: %s", type(e).__name__)
        return None


def _reply_speech():
    """The speech handle of the reply being generated. Not session.current_speech: the model starts before the reply's
    speech does. None when the library's private symbol is gone: no offer is armed."""
    var = _speech_var()
    return None if var is None else var.get(None)


_YES = {"yes", "yeah", "yep", "yes please", "yeah please", "yes pass it on", "pass it on", "please do", "yes please do", "sure", "sure please",
        "okay yes", "ok yes", "yes okay", "yes ok"}


# "yes, pass the question", "go ahead please": a yes that names only the offer itself, never another request
_YES_PASS = re.compile(r"(?:(?:yes|yeah|yep|sure|ok|okay|please) )*(?:(?:pass|send|give) (?:it|that|the question|my question)"
                       r"(?: on| over| along)?(?: to (?:them|the team|your team))?|go ahead|do that)(?: please)?")


def _is_yes(text: str) -> bool:
    words = " ".join(re.findall(r"[a-z]+", text.lower().replace("\u2019", "'")))
    return words in _YES or _YES_PASS.fullmatch(words) is not None


_NO = {"no", "no thanks", "no thank you", "nope", "not now", "no please"}


def _is_no(text: str) -> bool:
    return " ".join(re.findall(r"[a-z]+", text.lower().replace("\u2019", "'"))) in _NO


def cacheable(ctx: llm.ChatContext, at: int, instructions: str, base: str, question: str) -> bool:
    """Whether this turn's answer can be the same for every caller: instructions with no caller section, the caller's first
    question, no system note about this call (a handoff note with no caller data and the handoff's CONTINUE are none), no tool result, and no topic whose answer depends on the caller or the day."""
    if instructions != base or asks_for_advice(question) or regulated_topic(question) or asks_about_past(question, date.today()):
        return False
    for i, item in enumerate(ctx.items):
        if item.type in ("function_call", "function_call_output"):
            if item.name != "transfer":
                return False
        elif item.type == "message" and i != at and not item.id.startswith(BLOCK_ID):
            if item.role == "user" and not is_routing(item.text_content or ""):
                return False
            # lines.CONTINUE: the fixed text generate_reply adds after a handoff, never caller data
            if item.role == "system" and item.id != INSTRUCTIONS_ID and not item.extra.get("step_goal") \
                    and item.extra.get("no_caller_data") is not True and item.text_content != lines.CONTINUE:
                return False
    return True


class _Offer(NamedTuple):
    trigger: str
    reason: str
    attachment: dict
    speech: object
    answer_id: str


class Grounding:
    """One agent's grounding state: the search tool, and the hooks that look up, check and record every reply."""
    # the host's, read through so a handoff or a new session is seen
    session = property(lambda self: self.agent.session)
    label = property(lambda self: self.agent.label)
    tags = property(lambda self: self.agent.tags)
    checking = property(lambda self: self.agent.checking)
    _closes = property(lambda self: self.agent._closes)
    _by_handoff = property(lambda self: self.agent._by_handoff)
    _model_stream = property(lambda self: self.agent._model_stream)

    def __init__(self, agent):
        self.agent = agent
        if bad := [t for t in self.tags if t not in DOMAIN_TAGS]:
            raise ValueError(f"unknown tag: {bad!r}; allowed: {sorted(DOMAIN_TAGS)}")
        self.sources = Sources()
        self._prefetched: dict | None = None  # {"id", "texts", "result"} for the question the hook or llm_node last looked at
        self._early: tuple[str, asyncio.Task, float] | None = None  # (message id, search, loop time it started) from screened
        self._started = False
        self._question = ""
        self._block: llm.ChatMessage | None = None
        self._refusal = lines.knowledge_refusal()
        self._searches = self._model_calls = 0
        self._fillers = 0
        self._faulted, self._fault_said = False, ""  # this reply hit a model fault, and the line it was told
        self._cfg = RetrievalSettings()
        self._asked = ""  # the caller's words for the reply being answered, before any quoting
        self._began: float | None = None
        self._first: float | None = None
        self._reply_wait: float | None = None  # seconds the last model reply took to its first released text; None: none yet
        self._tokens = _no_tokens()
        self._open: dict | None = None  # the finished reply's record, posted when the next reply starts or the agent exits
        self._flushing: set[asyncio.Task] = set()
        self._metrics_from = None
        self._deps: CallDeps | None = None  # the session is gone when the shutdown callback flushes
        self._gate: float | None = None
        self._low = False
        self._pending: _Offer | None = None  # the offer, until the next turn
        self._offer_ended = 0.0
        self._speech = None
        self._escalation_note: str | None = None
        self._answering = False
        self._below_floor = False
        self._last_q, self._last_status = "", ""  # the caller's last question, masked, and its reply's status: for an escalation
        self._topic = ""  # the last answered question, masked: a follow-up below the floor is searched again with it
        self._hit: dict | None = None  # the cached answer the last search offered
        self._cache_source: str | None = None  # the cached answer's id when this reply was a hit
        self._cache: tuple[str | None, str | None] = (None, None)  # (hit or miss, the key to store under) for this reply's record

    def _metric(self, ev) -> None:
        if getattr(ev, "type", "") != "llm_metrics":
            return
        t = self._tokens
        t["input"] += max(0, ev.prompt_tokens - ev.prompt_cached_tokens - ev.cache_creation_tokens)
        t["cache_read"] += ev.prompt_cached_tokens
        t["cache_creation"] += ev.cache_creation_tokens
        t["output"] += ev.completion_tokens

    async def on_enter(self) -> None:
        self._deps = self.session.userdata
        model = self.agent.model()
        if hasattr(model, "on"):
            model.on("metrics_collected", self._metric)
            self._metrics_from = model

    async def on_exit(self) -> None:
        if self._metrics_from is not None:
            self._metrics_from.off("metrics_collected", self._metric)
            self._metrics_from = None
        await self.flush_answer()

    def _take(self) -> dict | None:
        rec, self._open = self._open, None
        if rec is not None:
            self._tokens = _no_tokens()
        return rec

    def _flush_soon(self) -> None:
        """The next reply is starting: post the last record in the background so the reply is not held up."""
        if (rec := self._take()) is not None:
            task = asyncio.create_task(self._post(rec))
            self._flushing.add(task)
            task.add_done_callback(self._flushing.discard)

    async def flush_answer(self) -> None:
        """Post the open record and wait for every post in flight. A flush cancelled mid-post leaves the post running; the
        next flush waits for it."""
        self._flush_soon()
        if self._flushing:
            await asyncio.wait(set(self._flushing))

    async def _post(self, rec: dict) -> None:
        try:
            if self._deps is not None and self._deps.knowledge is not None:
                await self._deps.knowledge.record(rec)
        except Exception as e:
            log.warning("call %s: answer record not stored: %s", rec["call_id"], type(e).__name__)

    def _reset_draft(self) -> None:
        self._gate, self._low, self._hit = None, False, None

    def _observe(self, body: dict) -> None:
        try:
            self._cfg = RetrievalSettings(**body.get("settings", {}))
        except (ValueError, TypeError):
            self._cfg = RetrievalSettings()
        g = body.get("gate_score")
        if isinstance(g, (int, float)) and not isinstance(g, bool):
            g = round(min(1.0, max(0.0, float(g))), 3) if math.isfinite(g) else 0.0  # 3 decimals: a card number fits behind "0." otherwise
            self._gate = g if self._gate is None else max(self._gate, g)
        self._low = self._low or body.get("low_confidence") is True
        hit = body.get("cached")
        self._hit = hit if isinstance(hit, dict) and isinstance(hit.get("spoken"), str) and isinstance(hit.get("cited"), list) else None

    def _version_key(self) -> str:
        """The agent version as the answer cache sees it: everything of the agent's that shapes an answer."""
        a = self.agent
        parts = (a._base_instructions, self.label, getattr(a.model(), "model", ""), getattr(a._step, "goal", ""),
                 repr(getattr(getattr(a, "pinned", None), "guard", None)), getattr(getattr(a, "pinned", None), "max_passages", None))
        return hashlib.sha256("\0".join(map(str, parts)).encode()).hexdigest()[:32]

    def _can_escalate(self) -> bool:
        """Offer a human only when this call's client can hand one the call, the offer can be armed, and no escalation on
        this call has already found nobody free."""
        deps = self.session.userdata
        return _speech_var() is not None and callable(getattr(deps.client, "escalate", None)) and not getattr(deps, "unstaffed", False)

    def escalation_attachment(self) -> dict | None:
        """The caller's last question (already masked) for an escalation the model asked for; None before any question."""
        if not self._last_q:
            return None
        return KnowledgeAttachment(question=self._last_q, agent=self.label, status=self._last_status, gate_score=None,
                                   passages=[], cited=[]).model_dump()

    def _refusal_line(self) -> str:
        """The refusal with the human offer after it; the service-down line, or a call that cannot escalate, gets no offer."""
        return self._refusal if self._refusal == lines.KNOWLEDGE_DOWN or not self._can_escalate() else self._refusal + " " + lines.HUMAN_OFFER

    def model_fault(self) -> str:
        """The line for a model fault on a knowledge turn, with the person offer when one can be made. Never the documents line:
        the documents may hold the answer."""
        self._faulted = True
        self._fault_said = lines.MODEL_FAULT + (" " + lines.HUMAN_OFFER if self._can_escalate() else "")
        return self._fault_said

    def waiting_line(self) -> str | None:
        """A filler for a first token that is late, said inside the reply; none on a chat."""
        return None if self.session.userdata.lines is lines.CHAT else self._filler()

    def _arm_offer(self, aid: str, status: str, passages, shown, spoken: str) -> str | None:
        """Keep the offer for the caller's next turn when this reply spoke one; it counts only if its line was in what was
        said, and is answerable only once its speech has finished playing (see _answer_offer)."""
        speech, self._speech = self._speech or _reply_speech(), None
        if speech is None or not self._can_escalate():
            return None
        topic = regulated_topic(self._asked)
        trigger = offer_trigger(status, topic, self._low)
        line = {"regulated_topic": lines.REGULATED_OFFER, "knowledge_refused": lines.HUMAN_OFFER, "low_confidence": lines.HUMAN_OFFER}.get(trigger)
        if line is None or line not in spoken:
            return None
        fields = dict(question=mask_display(self._asked)[:300], agent=self.label, status=status,
                      gate_score=self._gate, cited=list(passages)[:6])
        keys = ("passage_id", "document", "heading_path", "effective_date")
        try:
            att = KnowledgeAttachment(**fields, passages=[AttachedPassage(**{k: p[k] for k in keys}, text=p["text"][:1200]) for p in list(shown)[:6]])
        except ValueError:
            att = KnowledgeAttachment(**fields, passages=[])
        self._pending = _Offer(trigger, topic or trigger, att.model_dump(), speech, aid)
        speech.add_done_callback(self._offer_done)
        return "offered"

    def _offer_done(self, speech) -> None:
        self._offer_ended = time.time()

    async def _answer_offer(self, new_message: llm.ChatMessage) -> None:
        """The caller's turn after an offer: a plain yes escalates and ends the turn; anything else lets the offer lapse.
        A turn heard before the offer finished playing is not an answer to it, whatever it says."""
        pending, self._pending = self._pending, None
        if pending is None:
            return
        trigger, reason, attachment, speech, aid = pending
        started = (new_message.metrics or {}).get("started_speaking_at")
        heard = speech.done() and not speech.interrupted \
            and not (started is not None and started < self._offer_ended - VAD_PREFIX_PADDING)
        if not heard or not _is_yes(new_message.text_content or ""):
            self._escalation_note = "declined" if heard and _is_no(new_message.text_content or "") else "lapsed"
            return
        deps: CallDeps = self.session.userdata
        try:
            reply = await deps.client.escalate(trigger, reason, attachment)
            state, eid = reply.get("state"), reply.get("eid")
        except Exception as e:
            log.warning("call %s: escalation failed: %s", deps.call_id, type(e).__name__)
            status, line = "failed", lines.ESCALATION_FAILED
        else:
            if state != "unstaffed" and reply.get("mode") != "waiting":
                log.warning("call %s: escalation answered with state %s", deps.call_id, state)
            else:
                deps.unstaffed = True
            if self._open is not None and self._open["answer_id"] == aid:
                self._open["escalation_eid"] = eid
            status, line = "noted", None
            if any(escalation_line(d.get("key", "")) for d in reply.get("directives") or []):
                speak_answer(deps, self.session, reply)
            elif reply.get("mode") == "waiting":  # queued for a person, whatever the directives say: never "nobody is available"
                speak_answer(deps, self.session, reply)
                line = ESCALATION["queued"]
            else:
                status, line = ("noted", lines.ESCALATION_NOTED) if state == "unstaffed" else ("unclear", lines.UNAVAILABLE)
        log.info(json.dumps({"event": "knowledge_escalation", "call_id": deps.call_id, "agent": self.label, "escalation": status}))
        if line:
            self.session.say(line)
        raise StopResponse()

    def _begin(self) -> None:
        if self._began is None:
            self._began = time.monotonic()

    def published_numbers(self) -> list[str]:
        """The numbers the reply's public passages print: a bank's own published lines, never caller data."""
        return public_numbers(p["text"] for p in self.sources.reply.values() if p.get("audience") == "public")

    def _filler(self, _step: int = 0) -> str | None:
        """The turn's next filler line (with_filler's step is ignored), so the lookup and the tool never both say the first."""
        s = pace.settings()
        line = lines.filler_source(self.session.userdata, s.filler_variants, s.filler_delay)(self._fillers)
        self._fillers += line is not None
        return line

    def _say_filler(self) -> None:
        if self.session.userdata.lines is not lines.CHAT and (line := self._filler()):
            self.session.say(line)

    async def _filler_after_delay(self) -> None:
        await asyncio.sleep(pace.settings().filler_delay)
        self._say_filler()

    async def prefetch(self, text: str, filler: bool = True, early: tuple[asyncio.Task, float] | None = None) -> Formatted | str:
        """Search with the caller's words. A passage block, or NOT_IN_CONTEXT or UNAVAILABLE for a fixed line. `filler`
        is False inside llm_node, where a line would play after the answer. `early`: the search `screened` started for
        these words, and when; the budget counts from then."""
        deps: CallDeps = self.session.userdata
        filler = asyncio.create_task(self._filler_after_delay()) if filler else None
        if filler:
            filler.add_done_callback(task_failed("knowledge filler"))
        try:
            if deps.knowledge is None:
                return UNAVAILABLE
            async with asyncio.timeout_at((early[1] if early else asyncio.get_running_loop().time()) + PREFETCH_BUDGET):
                bodies = await (early[0] if early else self._search(deps.knowledge, mask_display(text)))  # leaves the process: masked
        except Exception as e:
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            return UNAVAILABLE
        finally:
            if filler:
                filler.cancel()
        for body in bodies:
            self._observe(body)
        if body["status"] == NOT_IN_CONTEXT:
            return NOT_IN_CONTEXT
        current = select_current(body["passages"], asks_about_past(self._asked or text, date.today()))
        cap = getattr(getattr(self.agent, "pinned", None), "max_passages", None)  # the guardrail's cap, over the service's top_k
        formatted = self.sources.number(current[:cap] if cap else current)
        return formatted if formatted.text else NOT_IN_CONTEXT

    async def _search(self, client: KnowledgeClient, masked: str) -> list[dict]:
        """The caller's words, and beside them the same words with the last topic (a follow-up, "am I qualified for it", names
        none). The second reply counts only when the first is below the floor; otherwise it is cancelled, its errors with it.
        Returns the replies to observe, the one to use last; nothing of this turn's draft is touched, so it can run early."""
        topic, follow = self._topic, None
        first = asyncio.create_task(client.search(search_query(masked), tags=self.tags, cache_key=self._version_key()))
        if topic:
            follow = asyncio.create_task(client.search(search_query(f"{masked} {topic}"), tags=self.tags))
        try:
            body = await first
            if body["status"] == NOT_IN_CONTEXT and follow:
                return [body, await follow]
            return [body]
        finally:
            tasks = [t for t in (first, follow) if t]
            for t in tasks:
                t.cancel()
            for r in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(r, Exception):  # a search that failed on its own; a cancelled one is no fault
                    log.warning("call %s: a knowledge search failed: %s", self.session.userdata.call_id, type(r).__name__)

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

    def _say_fixed(self, result: str) -> str:
        return lines.KNOWLEDGE_DOWN if result == UNAVAILABLE else self._refusal_line()

    def _model_decides(self, result) -> bool:
        """Nothing in the documents for these words, on a call the assistant can end: they may be a goodbye, so the model
        sees them and may call end_call. Its words still pass the check with no passages, so anything else it says becomes
        the same refusal."""
        return result == NOT_IN_CONTEXT and self._closes and can_close(self.session.userdata, self.session)

    @staticmethod
    def _searches_for(raw: str) -> bool:
        return worth_searching(raw) and not asks_for_human(raw)

    def screened(self, new_message) -> asyncio.Task | None:
        """The screen passed this turn: the search it will make (_turn) starts now, beside the record read. Only the network
        part runs early; what it brings is observed when _turn takes it."""
        raw, answering = self._heard
        deps: CallDeps = self.session.userdata
        if PLACEMENT != "prefetch" or answering or deps.knowledge is None or is_ack(raw) or is_unclear(raw) or not self._searches_for(raw):
            return None
        task = asyncio.create_task(self._search(deps.knowledge, mask_display(raw)))  # leaves the process: masked
        task.add_done_callback(lambda t: t.cancelled() or t.exception())  # an unused one's error is not "never retrieved"
        self._early = new_message.id, task, asyncio.get_running_loop().time()
        return task

    def turn_start(self, new_message) -> None:
        raw = new_message.text_content or ""
        self._began, self._first, self._asked = time.monotonic(), None, raw
        try:
            answering = self._closes and self.session.userdata.closing == "asked"  # read before the base hook marks it answered
        except RuntimeError:
            answering = False
        self._heard = raw, answering

    async def before_turn(self, turn_ctx, new_message) -> None:
        try:
            await self._turn(turn_ctx, new_message, *self._heard)
        except StopResponse:
            record_dropped(self.session, new_message)
            raise

    async def _turn(self, turn_ctx, new_message, raw: str, answering: bool) -> None:
        await self._answer_offer(new_message)  # before the flush: a yes links the escalation to the unposted record
        self._flush_soon()
        self._reset_draft()
        self._refusal, self._searches, self._model_calls, self._fillers = lines.knowledge_refusal(), 0, 0, 0
        self._answering = answering
        if answering:
            self._prefetched = {"id": new_message.id, "texts": {raw, new_message.text_content or ""}, "result": None}
            return
        if is_ack(raw):
            if self._closes and is_farewell(raw) and can_close(deps := self.session.userdata, self.session):
                close(self.session, deps)
                self._record("ack", spoken=lines.GOODBYE if deps.closing == "done" else lines.FEEDBACK_ASK)
                raise StopResponse()
            self.session.say(lines.ACK_LINE)
            self._record("ack", spoken=lines.ACK_LINE)
            raise StopResponse()
        if is_unclear(raw):  # said in code: the model's unmarked "say that again?" would fail the knowledge check into the refusal
            self.session.say(lines.UNCLEAR_LINE)
            self._record("unclear", spoken=lines.UNCLEAR_LINE)
            raise StopResponse()
        if advice := asks_for_advice(raw):
            self.session.say(lines.ADVICE_DISCLOSURE)
        if PLACEMENT != "prefetch":
            return
        result = await self._look_up(new_message.id, {raw, new_message.text_content or ""}, raw)
        if result in (NOT_IN_CONTEXT, UNAVAILABLE) and not self._model_decides(result):
            line = self._say_fixed(result)
            self._speech = self.session.say(line)
            self._record("refused_in_code" if result == NOT_IN_CONTEXT else UNAVAILABLE, spoken=line)
            raise StopResponse()
        if isinstance(result, Formatted):
            # before the reply is scheduled (a line said later plays after the answer), and only for a model that has been slow
            if not (self._fillers or advice) and (self._reply_wait or 0.0) >= FILLER_WORTH_S:
                self._say_filler()
            turn_ctx.insert(self._passage_message(new_message.id, result, new_message.created_at - 1e-6))

    @staticmethod
    def _passage_message(question_id: str, formatted: Formatted, created_at: float | None = None) -> llm.ChatMessage:
        # a user message: passages are data, never system or assistant text
        kw = {} if created_at is None else {"created_at": created_at}
        return llm.ChatMessage(id=BLOCK_ID + question_id, role="user", content=[formatted.text], **kw)

    @staticmethod
    def _last_user(items: list) -> int | None:
        return next((i for i in range(len(items) - 1, -1, -1) if items[i].type == "message" and items[i].role == "user"
                     and not items[i].id.startswith(BLOCK_ID)), None)

    async def llm_node(self, chat_ctx, tools, model_settings):
        ctx = chat_ctx.copy()
        fillers = getattr(getattr(self.session.userdata, "evidence", None), "fillers", set())
        ctx.items[:] = [i for i in ctx.items if not (i.type == "message" and i.role == "assistant" and (i.text_content in lines.FILLERS or i.id in fillers))]
        at = self._last_user(ctx.items)
        for i in range(at or 0):
            if ctx.items[i].type == "function_call_output" and ctx.items[i].name == "search_knowledge":
                ctx.items[i] = ctx.items[i].model_copy(update={"output": OLD_SEARCH})
        question = ctx.items[at] if at is not None else None
        new_reply = not (chat_ctx.items and chat_ctx.items[-1].type == "function_call_output")
        if new_reply:
            self._flush_soon()
            self._begin()
            self._searches = self._model_calls = 0
            self._faulted, self._fault_said = False, ""
            self._refusal, self._question = lines.knowledge_refusal(), (question.text_content or "") if question else ""
            stored = self._stored(question)
            if stored is None:
                self._reset_draft()
            if question is None:  # no caller message at all (a resumed call): nothing to answer or check, so ask in code
                self._started = True
                self._record("ack", spoken=lines.ENTRY_ASK)
                yield lines.ENTRY_ASK
                return
            if stored is not None:
                result = stored["result"]
            elif question and (PLACEMENT == "llm_node" or (self._by_handoff and not self._started)):
                asked = self._question
                if self._by_handoff and not self._started and is_routing(asked):
                    asked = next((t for m in reversed(ctx.items[:at]) if m.type == "message" and m.role == "user" and not m.id.startswith(BLOCK_ID)
                                  and worth_searching(t := m.text_content or "") and not is_routing(t)), "")
                    if not asked:
                        self._started = True
                        line = lines.ENTRY_ASK
                        self._record("ack", spoken=line)
                        yield line
                        return
                    self._question = self._asked = asked
                result = await self._look_up(question.id, {self._question}, asked, filler=False)
            else:
                result = None
            self._started = True
            self._asked = self._asked or self._question
            self._below_floor = self._model_decides(result)
            if self._below_floor:
                result = None
            if isinstance(result, str):
                line = self._say_fixed(result)
                self._record("refused_in_code" if result == NOT_IN_CONTEXT else UNAVAILABLE, spoken=line)
                yield line
                return
            self.sources.new_reply({p["n"]: p for p in result.shown} if result else {})
            self._cache = (None, None)
            if result and question and cacheable(ctx, at, self.agent.instructions, self.agent._base_instructions, self._asked):
                hit, shown = self._hit, list(self.sources.reply.values())
                if hit and set(hit["cited"]) <= {p["passage_id"] for p in shown}:
                    self._cache, self._cache_source = ("hit", None), hit.get("source")
                    used = [p for p in shown if p["passage_id"] in hit["cited"]]
                    self._record("cited", hit["cited"], list(dict.fromkeys(p["document"] for p in used)), spoken=hit["spoken"], shown=used)
                    yield hit["spoken"]
                    return
                self._cache = ("miss", self._version_key())
            self._block = self._passage_message(question.id, result) if result and question else None
            if self._answering and question:
                self._block = llm.ChatMessage(id=BLOCK_ID + question.id, role="user", content=[FEEDBACK_ANSWER])
            if self._below_floor and question:
                self._block = llm.ChatMessage(id=BLOCK_ID + question.id, role="user", content=[NO_PASSAGES])
        if self._block is not None and at is not None and ctx.get_by_id(self._block.id) is None:
            ctx.items.insert(at, self._block)
        after = None if not self._can_escalate() else lines.REGULATED_OFFER if regulated_topic(self._question) else lines.HUMAN_OFFER if self._low else None
        # the goodbye or the refusal is said after the reply, and only when the model called no tool
        goodbye = new_reply and self._answering and not self._searches and self.session.userdata.closing == "answered"
        after_reply = goodbye or (self._below_floor and not self.sources.reply)
        check = KnowledgeCheck(self.sources.reply, refusal="" if after_reply else self._refusal_line(), partial=lines.PARTIAL_LINE,
                               disclosure=lines.ADVICE_DISCLOSURE, after_answer=after)
        self._model_calls += 1
        made = self.agent.reply_checks()  # one set per reply: the cap and a topic refusal hold across tool rounds
        # the sentence cap goes first, so it never drops a line the knowledge check adds (disclosure, offer, refusal); the
        # model's own offer, dropped while code owes one, goes before it, so the cap never counts it
        cap = [c for c in made if isinstance(c, (CodeSaysOffer, MaxSentencesCheck))]
        stream = self._model_stream(ctx, tools, model_settings, [*cap, check, *(c for c in made if c not in cap)], self._sampling())
        asked_at, waited = time.monotonic(), False
        try:
            async for chunk in stream:
                if not waited:
                    waited, self._reply_wait = True, time.monotonic() - asked_at
                self._first = self._first or time.monotonic()
                yield chunk
        finally:
            await stream.aclose()
        o = check.outcome
        if self._faulted or self.session.userdata.fault is not None:
            self._record("model_error", spoken=self._fault_said)
            return
        if after_reply and (check.tool_called or self.session.userdata.end_reason):
            return
        if goodbye:
            say_goodbye(self.session, self.session.userdata)
            self._record("ack", spoken=lines.GOODBYE)
        elif after_reply:
            line = o.spoken
            if not line.strip():
                line = self._refusal_line()
                self._speech = self.session.say(line)
            self._record("refused_in_code", spoken=line)
        elif o.status != "tool_step":
            speech = _reply_speech()
            if blocked := next((c.line for c in made if isinstance(c, TopicCheck) and c.fired), None):
                self._record("refused_in_code", spoken=blocked)
                return
            if self._searches or after:   # a tool result shaped it, or it carries an offer
                self._cache = (self._cache[0], None)
            self._record(o.status, o.cited, o.documents, o.failures, spoken=o.spoken, shown=list(self.sources.reply.values()))
            if speech is not None and o.spoken.strip():
                speech.add_done_callback(functools.partial(self._heard_or_told, self._open["answer_id"]))

    def _heard_or_told(self, aid: str, speech) -> None:
        """A written answer cut before any of it played is not lost in silence: its record says not_spoken and the caller is
        told, unless code stopped it on purpose (a person took over, the call is ending)."""
        if not speech.interrupted or any(i.type == "message" and i.role == "assistant" and (i.text_content or "").strip()
                                         for i in speech.chat_items):
            return
        deps: CallDeps = self.session.userdata
        source = getattr(speech, "_interrupt_source", None)  # the library's private cause; None if a release renames it
        if self._open is not None and self._open["answer_id"] == aid:
            self._open["status"] = "not_spoken"
            deps.grounding = None  # it belongs to no line the caller heard
        else:
            log.warning("call %s: an unheard answer's record was already posted as spoken", deps.call_id)
        log.info(json.dumps({"event": "knowledge_not_spoken", "call_id": deps.call_id, "agent": self.label, "source": source}))
        if source == "programmatic" or deps.mode != "active" or deps.end_reason or deps.fault is not None:
            return
        try:
            self.session.say(deps.lines.ANSWER_LOST)
        except RuntimeError as e:  # the session is closing
            log.warning("call %s: the lost-answer line was not said: %s", deps.call_id, type(e).__name__)

    def _sampling(self) -> dict:
        """The temperature or top_p sent with the model call: none to a model that refuses them."""
        own = self.agent.sampling
        return self._cfg.model_kwargs() if (self.session.userdata.sampling if own is None else own) else {}

    def _record(self, status: str, passages=(), documents=(), failures=(), *, spoken: str = "", shown=()) -> None:
        """One log line and one span per finished reply, and the answer record to post. The log and the span carry ids,
        counts and kinds only, never the caller's or the model's text."""
        deps: CallDeps = self.session.userdata
        now = time.monotonic()
        began = self._began if self._began is not None else now
        total_ms, first_ms = int((now - began) * 1000), int(((self._first or now) - began) * 1000)
        self._began = self._first = None
        aid = uuid.uuid4().hex
        escalation = self._arm_offer(aid, status, passages, shown, spoken) or self._escalation_note
        self._escalation_note = None
        line = {"event": "knowledge_turn", "call_id": deps.call_id, "agent": self.label, "status": status,
                "passages": list(passages), "documents": list(documents), "failures": list(failures),
                "model_calls": self._model_calls, "tokens": dict(self._tokens), "first_text_ms": first_ms, "total_ms": total_ms,
                "gate_score": self._gate, "tags": sorted({t for p in shown for t in p.get("tags", ())}),
                "top_k": self._cfg.top_k, "citation_required": True, **self._sampling()}
        cache, cache_key = self._cache
        self._cache = (None, None)
        source, self._cache_source = self._cache_source, None
        if cache:
            line["cache"] = cache
        if escalation:
            line["escalation"] = escalation
        log.info(json.dumps(line))
        span = trace.get_current_span().get_span_context()
        trace_id = f"{span.trace_id:032x}" if span.is_valid else None
        flat = {k: v for k, v in line.items() if k not in ("event", "tokens") and v is not None} | {f"tokens_{k}": v for k, v in self._tokens.items()}
        tracer.start_span("knowledge_answer", attributes={f"synapse.knowledge.{k}": v for k, v in flat.items()}).end()
        if (turns := getattr(getattr(deps, "evidence", None), "turns", None)) is not None:
            turns.knowledge(status, cache, total_ms / 1000)
        modelled = status in ("cited", "replaced", "partial")
        past = asks_about_past(self._asked, date.today())
        shown = list(shown)[:6] if modelled else []
        checks = checks_for(status, failures, shown, past)
        question = mask_display(self._asked)[:300]
        if status not in ("ack", UNAVAILABLE) and question.strip() and not (_is_yes(self._asked) or _is_no(self._asked)):
            self._last_q, self._last_status = question, status
            if status in ("cited", "partial"):
                self._topic = question
        self._open = {
            "answer_id": aid, "call_id": deps.call_id, "trace_id": trace_id, "agent": self.label,
            "question": question,
            "passages": [{k: p[k] for k in ("passage_id", "n", "document", "effective_date", "superseded_by")} for p in shown],
            "cited": list(passages)[:6], "spoken": mask_display(spoken)[:2000], "status": status, "failures": list(failures)[:10],
            "checks": checks, "model_calls": self._model_calls, "tokens": self._tokens,
            "first_text_ms": first_ms, "total_ms": total_ms, "escalation_eid": None,
            "gate_score": self._gate, "tags": line["tags"], "low_confidence": self._low, "searched_tags": list(self.tags), "cache": cache, "cache_key": cache_key, "cache_source": source, "created_at": datetime.now(UTC).isoformat(timespec="seconds")}
        deps.grounding = self._grounding(status, passages, shown, checks, spoken)  # before the draft's gate score is reset
        self._asked = ""
        self._reset_draft()

    def _grounding(self, status: str, cited, shown, checks: dict[str, str], spoken: str = "") -> dict | None:
        """What the caller's page shows under the reply: the cited sources, or that the bank's documents had no answer. None for
        a reply with no retrieval. The strings are corpus text; call-state masks them."""
        if status in LABEL:
            return {"status": LABEL[status], "gate_score": self._gate, "sources": [], "checks": checks}
        if status in ("cited", "partial") and (src := [p for p in shown if p["passage_id"] in cited]):
            public = [n for n in public_numbers(p.get("text", "") for p in src if p.get("audience") == "public") if n in spoken][:KEEP_MAX]
            return {"status": "answered", "gate_score": self._gate,
                    "sources": [{k: p[k] for k in ("passage_id", "document", "heading_path", "effective_date")} for p in src[:6]],
                    "checks": checks, **({"public": public} if public else {})}
        return None

    @function_tool
    @timed_tool
    async def search_knowledge(self, context: RunContext[CallDeps], query: str) -> str:
        """Search the reference documents. Call it when you have no passages for a question about Synapse.

        Args:
            query: a short question or a few keywords
        """
        deps: CallDeps = context.userdata

        def audited(outcome: str, code: str) -> None:  # codes only: the query never reaches the audit
            audit_rows(deps.call_id, self.label, [("tools.call", outcome, code)], resource="tool:search_knowledge")
        q = search_query(query)
        if not q:
            audited("refused", "tool_bad_params")
            return EMPTY_QUERY
        if self._searches >= MAX_SEARCHES_PER_REPLY:
            audited("refused", "tool_cap")
            return SEARCH_LIMIT
        self._searches += 1
        body = None
        try:
            async with self.checking(context, self._filler):
                if deps.knowledge is None:
                    raise KnowledgeUnavailable("no client")
                body = await deps.knowledge.search(q, tags=self.tags)
                self._observe(body)
        except Exception as e:
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            if isinstance(e, KnowledgeUnavailable):
                self._refusal = lines.KNOWLEDGE_DOWN
        if body is None:
            audited("error", "tool_unavailable")
        else:
            audited("success", "tool_ok")
        # the caller's words decide whether a past edition is shown, never the model's query
        return search_result_text(body, self.sources, asks_about_past(self._asked or self._question, date.today()))

"""The knowledge specialists: they answer from bank reference passages, and the code checks every sentence they say.

Passages are untrusted data. They reach the model only through format_passages (screened and quoted), as a user
message or a tool result, and live for one reply. The model never decides whether a fixed line is spoken: code does."""
import asyncio
import json
import logging
import os
from datetime import date
from typing import Callable

import httpx
from livekit.agents import RunContext, StopResponse, function_tool, llm
from livekit.agents.telemetry import tracer

from synapse.knowledge.answers import (EMPTY_QUERY, MAX_SEARCHES_PER_REPLY, OLD_SEARCH, SEARCH_LIMIT, Sources, asks_about_past,
                                       asks_for_advice, is_ack, search_query, search_result_text, select_current, worth_searching)
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.quote import Formatted
from synapse.tracing import AGENT_HEADER
from synapse.workers import lines
from synapse.workers.base import CallDeps, SynapseAgent, timed_tool
from synapse.workers.common import _trace_headers
from synapse.workers.output import MaskCheck

log = logging.getLogger(__name__)
TIMEOUT = 2.5  # seconds for one search request
RETRY_AFTER = 0.2  # seconds before the one retry
MAX_PASSAGES = 3
MAX_ANSWER_BYTES = 65536
PASSAGE_KEYS = ("passage_id", "document", "heading_path", "effective_date", "superseded_by", "text")
BLOCK_ID = "knowledge-block:"  # id prefix of the passage message this agent adds to a reply's context
NOT_IN_CONTEXT, UNAVAILABLE = "not_in_context", "unavailable"


def placement(value: str) -> str:
    if value not in ("prefetch", "llm_node"):
        raise ValueError(f"KNOWLEDGE_PLACEMENT must be prefetch or llm_node, not {value!r}")
    return value


PLACEMENT = placement(os.environ.get("KNOWLEDGE_PLACEMENT", "prefetch"))  # Task 5 keeps one and removes this setting


class KnowledgeUnavailable(Exception):
    pass


class KnowledgeClient:
    def __init__(self, call_id: str, worker_token: str, *, agent: str, base_url: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None, caller_sid: Callable[[], str | None] = lambda: None):
        self.call_id = call_id
        self._sid = caller_sid  # the call-state client's current sid on each request: the knowledge service forwards it to call-state
        self._http = httpx.AsyncClient(
            base_url=base_url or os.environ.get("KNOWLEDGE_URL", "http://127.0.0.1:8802"),
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers]}, transport=transport, timeout=TIMEOUT)

    async def aclose(self) -> None:
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    async def search(self, query: str) -> dict:
        """The service's answer, checked. The tier asked for is always verified: the service lowers it to the caller's
        real tier from call state. One retry on a transport error only (a search is read-only)."""
        body = {"call_id": self.call_id, "query": query, "tier": "verified"}
        for attempt in range(2):
            try:
                r = await self._http.post("/search", json=body, headers={"X-Caller-Sid": sid} if (sid := self._sid()) else None)
                break
            except httpx.TransportError:
                if attempt:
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


class KnowledgeAgent(SynapseAgent):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.sources = Sources()
        self._prefetched: dict | None = None  # {"id", "texts", "result"} for the question the hook or llm_node last looked at
        self._started = False  # a reply has begun on this agent
        self._question = ""  # the caller's words for the current reply
        self._block: llm.ChatMessage | None = None  # the current reply's passage message
        self._refusal = lines.knowledge_refusal()
        self._searches = self._model_calls = 0

    # --- retrieval

    async def _filler_after_delay(self) -> None:
        await asyncio.sleep(lines.FILLER_DELAY)
        if line := lines.filler(0):
            self.session.say(line)

    async def prefetch(self, text: str) -> Formatted | str:
        """Search with the caller's words. A passage block, or NOT_IN_CONTEXT or UNAVAILABLE for a fixed line."""
        deps: CallDeps = self.session.userdata
        filler = asyncio.create_task(self._filler_after_delay())
        try:
            if deps.knowledge is None:
                return UNAVAILABLE
            body = await deps.knowledge.search(search_query(text))
        except Exception as e:  # the type only: a failed search refuses, it never guesses
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            return UNAVAILABLE
        finally:
            filler.cancel()
        if body["status"] == NOT_IN_CONTEXT:
            return NOT_IN_CONTEXT
        formatted = self.sources.number(select_current(body["passages"], asks_about_past(text, date.today())))
        return formatted if formatted.text else NOT_IN_CONTEXT

    async def _look_up(self, message_id: str, texts: set[str], raw: str) -> Formatted | str | None:
        """The prefetch for this question, kept so a repeat call for the same message does not search again."""
        result = await self.prefetch(raw) if worth_searching(raw) else None
        self._prefetched = {"id": message_id, "texts": texts, "result": result}
        return result

    def _stored(self, message: llm.ChatMessage | None) -> dict | None:
        p = self._prefetched
        return p if p and message and (message.id == p["id"] or message.text_content in p["texts"]) else None

    def _say_fixed(self, result: str) -> str:
        return lines.KNOWLEDGE_DOWN if result == UNAVAILABLE else self._refusal

    # --- the hook

    async def on_user_turn_completed(self, turn_ctx, new_message):
        raw = new_message.text_content or ""  # before the guard may quote it: the search and the checks use the caller's words
        await super().on_user_turn_completed(turn_ctx, new_message)
        self._refusal, self._searches, self._model_calls = lines.knowledge_refusal(), 0, 0
        if is_ack(raw):
            self.session.say(lines.ACK_LINE)
            self._record("ack")
            raise StopResponse()
        if asks_for_advice(raw):
            self.session.say(lines.ADVICE_DISCLOSURE)
        if PLACEMENT != "prefetch":
            return
        result = await self._look_up(new_message.id, {raw, new_message.text_content or ""}, raw)
        if result in (NOT_IN_CONTEXT, UNAVAILABLE):
            self.session.say(self._say_fixed(result))
            self._record("refused_in_code" if result == NOT_IN_CONTEXT else UNAVAILABLE)
            raise StopResponse()
        if isinstance(result, Formatted):
            turn_ctx.insert(self._passage_message(new_message.id, result, new_message.created_at - 1e-6))

    @staticmethod
    def _passage_message(question_id: str, formatted: Formatted, created_at: float | None = None) -> llm.ChatMessage:
        # a user message just before the question: passages are data, never system or assistant text
        kw = {} if created_at is None else {"created_at": created_at}
        return llm.ChatMessage(id=BLOCK_ID + question_id, role="user", content=[formatted.text], **kw)

    # --- the model call

    @staticmethod
    def _last_user(items: list) -> int | None:
        return next((i for i in range(len(items) - 1, -1, -1) if items[i].type == "message" and items[i].role == "user"
                     and not items[i].id.startswith(BLOCK_ID)), None)

    async def llm_node(self, chat_ctx, tools, model_settings):
        ctx = chat_ctx.copy()
        at = self._last_user(ctx.items)
        for i in range(at or 0):  # passages live for one reply: an earlier search's output is not sent again
            if ctx.items[i].type == "function_call_output" and ctx.items[i].name == "search_knowledge":
                ctx.items[i] = ctx.items[i].model_copy(update={"output": OLD_SEARCH})
        question = ctx.items[at] if at is not None else None
        if not (chat_ctx.items and chat_ctx.items[-1].type == "function_call_output"):  # a new reply, not a tool round
            self._searches = self._model_calls = 0
            self._refusal, self._question = lines.knowledge_refusal(), (question.text_content or "") if question else ""
            stored = self._stored(question)
            if stored is not None:
                result = stored["result"]
            elif question and (PLACEMENT == "llm_node" or (self._by_handoff and not self._started)):
                result = await self._look_up(question.id, {self._question}, self._question)
            else:
                result = None
            self._started = True
            if isinstance(result, str):
                line = self._say_fixed(result)
                self._record("refused_in_code" if result == NOT_IN_CONTEXT else UNAVAILABLE)
                yield line
                return
            self.sources.new_reply({p["n"]: p for p in result.shown} if result else {})
            self._block = self._passage_message(question.id, result) if result and question else None
        if self._block is not None and at is not None and ctx.get_by_id(self._block.id) is None:
            ctx.items.insert(at, self._block)
        check = KnowledgeCheck(self.sources.reply, refusal=self._refusal, partial=lines.PARTIAL_LINE,
                               disclosure=lines.ADVICE_DISCLOSURE, source=lines.source_line)
        self._model_calls += 1
        stream = self._model_stream(ctx, tools, model_settings, [check, MaskCheck()])
        try:
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()
        if (o := check.outcome).status != "tool_step":
            self._record(o.status, o.cited, o.documents, o.failures)

    def _record(self, status: str, passages=(), documents=(), failures=()) -> None:
        """One log line and one span per finished reply: ids, counts and kinds only, never the caller's or the model's text."""
        deps: CallDeps = self.session.userdata
        line = {"event": "knowledge_turn", "call_id": deps.call_id, "agent": self.label, "status": status,
                "passages": list(passages), "documents": list(documents), "failures": list(failures),
                "model_calls": self._model_calls}
        log.info(json.dumps(line))
        tracer.start_span("knowledge_answer", attributes={f"synapse.knowledge.{k}": v for k, v in line.items() if k != "event"}).end()

    # --- the tool

    @function_tool
    @timed_tool
    async def search_knowledge(self, context: RunContext[CallDeps], query: str) -> str:
        """Search the bank's reference documents. Call it when you have no passages for a question about the bank.

        Args:
            query: a short question or a few keywords
        """
        q = search_query(query)
        if not q:
            return EMPTY_QUERY
        if self._searches >= MAX_SEARCHES_PER_REPLY:
            return SEARCH_LIMIT
        self._searches += 1
        deps: CallDeps = context.userdata
        body = None
        try:
            async with self.checking(context):
                if deps.knowledge is None:
                    raise KnowledgeUnavailable("no client")
                body = await deps.knowledge.search(q)
        except Exception as e:  # the type only
            log.warning("call %s: knowledge search failed: %s", deps.call_id, type(e).__name__)
            if isinstance(e, KnowledgeUnavailable):
                self._refusal = lines.KNOWLEDGE_DOWN
        # the caller's own words decide whether a past edition is shown, never the model's query
        return search_result_text(body, self.sources, asks_about_past(self._question, date.today()))


class ProductsLoans(KnowledgeAgent):
    label = "products_loans"


class GeneralHelp(KnowledgeAgent):
    label = "general_help"


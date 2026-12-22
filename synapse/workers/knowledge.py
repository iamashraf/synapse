"""The knowledge specialists: they answer from bank reference passages, and the code checks every sentence they say.

Passages are untrusted data. They reach the model only through format_passages (screened and quoted), as a user
message or a tool result, and live for one reply. The model never decides whether a fixed line is spoken: code does."""
import asyncio
import functools
import json
import logging
import os
import time
from datetime import date

from livekit.agents import RunContext, StopResponse, function_tool, llm

from synapse.guard import mask_display, public_numbers
from synapse.guard.profile import MaxSentencesCheck, TopicCheck
from synapse.knowledge.answers import (EMPTY_QUERY, MAX_SEARCHES_PER_REPLY, NO_PASSAGES, OLD_SEARCH, SEARCH_LIMIT, Sources,
                                       asks_about_past, asks_for_advice, is_ack, is_farewell, is_routing, is_unclear, search_query,
                                       search_result_text, worth_searching)
from synapse.knowledge.check import KnowledgeCheck
from synapse.knowledge.escalation import AttachedPassage, KnowledgeAttachment, offer_trigger, regulated_topic
from synapse.knowledge.passages import DOMAIN_TAGS
from synapse.knowledge.quote import Formatted
from synapse.workers import lines, pace
from synapse.workers.base import CallDeps, timed_tool
from synapse.workers.closing import can_close, close, say_goodbye
from synapse.workers.common import VAD_PREFIX_PADDING, audit_rows, record_dropped
from synapse.workers.escalation_lines import ESCALATION, escalation_line
from synapse.workers.human import speak_answer
from synapse.workers.knowledge_client import NOT_IN_CONTEXT, KnowledgeUnavailable
from synapse.workers.knowledge_offer import _is_no, _is_yes, _Offer, _reply_speech, _speech_var
from synapse.workers.knowledge_record import Recording
from synapse.workers.knowledge_search import UNAVAILABLE, Searching
from synapse.workers.output import CodeSaysOffer

log = logging.getLogger(__name__)
# A waiting line is about 1.8 s of audio and the answer queues behind it (1.83 s at the median, n10d): said before a
# reply that starts sooner than this, it only makes the answer later
FILLER_WORTH_S = 1.5
BLOCK_ID = "knowledge-block:"  # id prefix of the passage message this agent adds to a reply's context
FEEDBACK_ANSWER = ("The caller is answering your question about how the call was. If that is all they say, do not search and do not "
                   "repeat an earlier answer: call end_call. If they ask a new question, answer it and do not call end_call.")


def placement(value: str) -> str:
    if value not in ("prefetch", "llm_node"):
        raise ValueError(f"KNOWLEDGE_PLACEMENT must be prefetch or llm_node, not {value!r}")
    return value


PLACEMENT = placement(os.environ.get("KNOWLEDGE_PLACEMENT", "prefetch"))











class Grounding(Searching, Recording):
    """One agent's grounding state: the search tool, and the hooks that look up, check and record every reply."""
    # the host's, read through so a handoff or a new session is seen
    session = property(lambda self: self.agent.session)
    label = property(lambda self: self.agent.label)
    tags = property(lambda self: self.agent.tags)
    checking = property(lambda self: self.agent.checking)
    _closes = property(lambda self: self.agent._closes)
    _by_handoff = property(lambda self: self.agent._by_handoff)
    _model_stream = property(lambda self: self.agent._model_stream)
    prefetching = property(lambda self: PLACEMENT == "prefetch")  # read at use: tests and KNOWLEDGE_PLACEMENT set the module's value

    def __init__(self, agent):
        self.agent = agent
        if bad := [t for t in self.tags if t not in DOMAIN_TAGS]:
            raise ValueError(f"unknown tag: {bad!r}; allowed: {sorted(DOMAIN_TAGS)}")
        self.sources = Sources()
        self._init_search()
        self._init_record()
        self._started = False
        self._question = ""
        self._block: llm.ChatMessage | None = None
        self._refusal = lines.knowledge_refusal()
        self._searches = self._model_calls = 0
        self._fillers = 0
        self._faulted, self._fault_said = False, ""  # this reply hit a model fault, and the line it was told
        self._asked = ""  # the caller's words for the reply being answered, before any quoting
        self._reply_wait: float | None = None  # seconds the last model reply took to its first released text; None: none yet
        self._pending: _Offer | None = None  # the offer, until the next turn
        self._offer_ended = 0.0
        self._speech = None
        self._escalation_note: str | None = None
        self._answering = False
        self._below_floor = False
        self._last_q, self._last_status = "", ""  # the caller's last question, masked, and its reply's status: for an escalation
        self._topic = ""  # the last answered question, masked: a follow-up below the floor is searched again with it


    async def on_enter(self) -> None:
        self._deps = self.session.userdata
        model = self.agent.model()
        if hasattr(model, "on"):
            model.on("metrics_collected", self._metric)
            self._metrics_from = model

    async def on_exit(self) -> None:
        self.stt_closed()
        if self._metrics_from is not None:
            self._metrics_from.off("metrics_collected", self._metric)
            self._metrics_from = None
        await self.flush_answer()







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
        """The refusal, or the service-down line, with the human offer after it (errors go to a person); none on a call that cannot escalate."""
        return self._refusal + " " + lines.HUMAN_OFFER if self._can_escalate() else self._refusal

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








    def _say_fixed(self, result: str) -> str:
        if result == UNAVAILABLE:
            self._refusal = lines.KNOWLEDGE_DOWN
        return self._refusal_line()

    def _model_decides(self, result) -> bool:
        """Nothing in the documents for these words, on a call the assistant can end: they may be a goodbye, so the model
        sees them and may call end_call. Its words still pass the check with no passages, so anything else it says becomes
        the same refusal."""
        return result == NOT_IN_CONTEXT and self._closes and can_close(self.session.userdata, self.session)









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
            self._record(o.status, o.cited, o.documents, o.failures, spoken=o.spoken, shown=list(self.sources.reply.values()))
            if speech is not None and o.spoken.strip():
                speech.add_done_callback(functools.partial(self._heard_or_told, self._open["answer_id"]))


    def _sampling(self) -> dict:
        """The temperature or top_p sent with the model call: none to a model that refuses them."""
        own = self.agent.sampling
        return self._cfg.model_kwargs() if (self.session.userdata.sampling if own is None else own) else {}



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
        q = search_query(self._masked(query))  # the model's query may carry what the caller said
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

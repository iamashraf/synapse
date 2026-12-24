"""The record of one agent's knowledge replies: the retrieval settings and gate score a search reported, the token count,
the log line, span and answer record of each finished reply, the grounding the caller's page shows, and the post of the
record to the knowledge service. workers.knowledge.Grounding mixes it in."""
import asyncio
import json
import logging
import math
import time
import uuid
from datetime import UTC, datetime

from livekit.agents.telemetry import tracer
from opentelemetry import trace

from synapse.guard import KEEP_MAX, mask_display, mask_keeping_numbers, public_numbers, said_numbers
from synapse.knowledge.answerlog import SERVED_LABEL
from synapse.knowledge.answers import asks_about_past
from synapse.knowledge.pastrange import utc_today
from synapse.knowledge.settings import RetrievalSettings
from synapse.workers.base import CallDeps
from synapse.workers.common import call_vocab
from synapse.workers.knowledge_offer import _is_no, _is_yes
from synapse.workers.knowledge_search import UNAVAILABLE

log = logging.getLogger("synapse.workers.knowledge")  # one logger for the grounding of a reply, whichever part logs
STAGES = ("search_sent", "ground_returned", "model_request", "first_token")  # the marks; first release and the end are the existing first_text and total
NO_CHECK = {"citation": "not_run", "figures": "not_run", "advice": "not_run", "currency": "not_run"}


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


class Recording:
    """The record half of Grounding. The host gives session, agent, label, sources, _asked, _model_calls, _arm_offer,
    _escalation_note, _last_q, _last_status and _topic."""

    def _init_record(self) -> None:
        self._cfg = RetrievalSettings()
        self._began: float | None = None
        self._first: float | None = None
        self._at: dict[str, float] = {}  # monotonic time of each STAGES mark of this reply (and "ack"), the first one kept
        self._eot_ms: int | None = None
        self._sent = 0  # /search requests since the last record: a search begun early counts toward the turn that takes it
        self._early_kept = False
        self._tokens = _no_tokens()
        self._open: dict | None = None  # the finished reply's record, posted when the next reply starts or the agent exits
        self._flushing: set[asyncio.Task] = set()
        self._metrics_from = None
        self._deps: CallDeps | None = None  # the session is gone when the shutdown callback flushes
        self._gate: float | None = None
        self._low = False
        self._served: dict[str, str] = {}   # which provider answered, by which route and why: the last search of the reply that said

    def _metric(self, ev) -> None:
        if getattr(ev, "type", "") != "llm_metrics":
            return
        t = self._tokens
        t["input"] += max(0, ev.prompt_tokens - ev.prompt_cached_tokens - ev.cache_creation_tokens)
        t["cache_read"] += ev.prompt_cached_tokens
        t["cache_creation"] += ev.cache_creation_tokens
        t["output"] += ev.completion_tokens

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
        self._gate, self._low, self._hit, self._served = None, False, None, {}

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
        # only a reply that names its provider: the knowledge service before provider modes sends `route` alone, and its answer log refuses the three as unknown keys.
        # Replaced, not merged: each search of a reply says its own.
        self._served = {k: v for k in ("provider", "route", "route_why") if isinstance(v := body.get(k), str) and SERVED_LABEL.fullmatch(v)} if "provider" in body else {}   # a bad value is left out, never fails the record

    def _mark(self, stage: str) -> None:
        self._at.setdefault(stage, time.monotonic())

    def _heard_eot(self, message) -> None:
        """The wait the library measured between the caller's last speech and the final transcript; a typed line has none."""
        v = (getattr(message, "metrics", None) or {}).get("end_of_turn_delay")
        self._eot_ms = int(max(0.0, v) * 1000) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None

    def _begin(self) -> None:
        if self._began is None:
            self._began = time.monotonic()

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

    def _record(self, status: str, passages=(), documents=(), failures=(), *, spoken: str = "", shown=(), dropped: int = 0, dropped_figure: int = 0) -> None:
        """One log line and one span per finished reply, and the answer record to post. The log and the span carry ids,
        counts and kinds only, never the caller's or the model's text."""
        deps: CallDeps = self.session.userdata
        now = time.monotonic()
        began = self._began if self._began is not None else now
        total_ms, first_ms = int((now - began) * 1000), int(((self._first or now) - began) * 1000)
        at = lambda t: None if t is None else max(0, int((t - began) * 1000))  # a search the final transcript started is before the turn: 0
        stages = {f"stage_{k}_ms": at(self._at.get(k)) for k in STAGES} | {"stage_first_release_ms": at(self._first), "stage_end_ms": total_ms}
        sent, ack = self._at.get("search_sent"), self._at.get("ack")
        stages |= {"end_of_turn_wait_ms": self._eot_ms, "ack_at_ms": None if sent is None or ack is None else max(0, int((ack - sent) * 1000)),
                   "searches": self._sent, "early_kept": self._early_kept}
        self._began = self._first = self._eot_ms = None
        self._at, self._sent, self._early_kept = {}, 0, False
        aid = uuid.uuid4().hex
        escalation = self._arm_offer(aid, status, passages, shown, spoken) or self._escalation_note
        self._escalation_note = None
        line = {"event": "knowledge_turn", "call_id": deps.call_id, "agent": self.label, "status": status,
                "passages": list(passages), "documents": list(documents), "failures": list(failures),
                "dropped": dropped, "dropped_figure": dropped_figure, "model_calls": self._model_calls, "tokens": dict(self._tokens), "first_text_ms": first_ms, "total_ms": total_ms, **stages,
                "gate_score": self._gate, "tags": sorted({t for p in shown for t in p.get("tags", ())}),
                "top_k": self._cfg.top_k, **self._sampling()}
        if escalation:
            line["escalation"] = escalation
        log.info(json.dumps(line))
        span = trace.get_current_span().get_span_context()
        trace_id = f"{span.trace_id:032x}" if span.is_valid else None
        flat = {k: v for k, v in line.items() if k not in ("event", "tokens") and v is not None} | {f"tokens_{k}": v for k, v in self._tokens.items()}
        tracer.start_span("knowledge_answer", attributes={f"synapse.knowledge.{k}": v for k, v in flat.items()}).end()
        if (turns := getattr(getattr(deps, "evidence", None), "turns", None)) is not None:
            turns.knowledge(status, total_ms / 1000, dropped, dropped_figure)
        modelled = status in ("cited", "replaced", "partial")
        past = asks_about_past(self._asked, utc_today())
        shown = list(shown)[:6] if modelled else []
        checks = checks_for(status, failures, shown, past)
        masker = lambda t: mask_display(t, vocab=call_vocab(deps))  # noqa: E731  the call's policy words, as the transcript save masks
        question = masker(self._asked)[:300]
        if status not in ("ack", UNAVAILABLE) and question.strip() and not (_is_yes(self._asked) or _is_no(self._asked)):
            self._last_q, self._last_status = question, status
            if status in ("cited", "partial"):
                self._topic = question
        self._open = {
            "answer_id": aid, "call_id": deps.call_id, "trace_id": trace_id, "agent": self.label,
            "question": question,
            "passages": [{k: p[k] for k in ("passage_id", "n", "document", "effective_date", "superseded_by")} | ({"doc_id": p["doc_id"]} if "doc_id" in p else {}) for p in shown],   # the id a purge is keyed on; the title is not one
            "cited": list(passages)[:6], "spoken": mask_keeping_numbers(spoken, self._published(shown), masker)[:2000], "status": status, "failures": list(failures)[:10], "dropped": dropped, "dropped_figure": dropped_figure,
            "checks": checks, "model_calls": self._model_calls, "tokens": self._tokens,
            "first_text_ms": first_ms, "total_ms": total_ms, **stages, "escalation_eid": None,
            "gate_score": self._gate, "tags": line["tags"], "low_confidence": self._low, "searched_tags": list(self.tags), **self._served, "created_at": datetime.now(UTC).isoformat(timespec="seconds")}
        deps.grounding = self._grounding(status, passages, shown, checks, spoken)  # before the draft's gate score is reset
        deps.published = tuple(dict.fromkeys((*deps.published, *self._published(shown))))[-KEEP_MAX:]
        self._asked = ""
        self._reset_draft()

    @staticmethod
    def _published(shown, spoken: str | None = None) -> list[str]:
        """The bank's published numbers: from every public passage the reply was shown (what MaskCheck keeps), never from the caller.
        With `spoken`, only those the reply says."""
        numbers = public_numbers(p.get("text", "") for p in shown if p.get("audience") == "public")
        return (numbers if spoken is None else said_numbers(numbers, spoken))[:KEEP_MAX]

    def _grounding(self, status: str, cited, shown, checks: dict[str, str], spoken: str = "") -> dict | None:
        """What the caller's page shows under the reply: the cited sources, or that the bank's documents had no answer. None for
        a reply with no retrieval. The strings are corpus text; call-state masks them."""
        if status in LABEL:
            return {"status": LABEL[status], "gate_score": self._gate, "sources": [], "checks": checks}
        if status in ("cited", "partial") and (src := [p for p in shown if p["passage_id"] in cited]):
            public = self._published(shown, spoken)
            return {"status": "answered", "gate_score": self._gate,
                    "sources": [{k: p[k] for k in ("passage_id", "document", "heading_path", "effective_date")} for p in src[:6]],
                    "checks": checks, **({"public": public} if public else {})}
        return None

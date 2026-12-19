"""The assistant's turn loop. One job is one turn of one session: forced-tool model calls over the stored history, each
tool call made as the session's admin, until `say` or a cap. Everything the model reads back goes through
render_tool_result. The worker holds no key, no report credential and no route to the money services, the gateway or call state."""
import contextvars
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from typing import Any, Protocol

from opentelemetry import trace

from synapse.audit.chain import AuditUnavailable
from synapse.errlog import warn_limited
from synapse.evals.client import MAX_TOKENS, BudgetExceeded, ClaudeClient, Usage
from synapse.policy.model import Subject
from synapse.providers.capabilities import ASSISTANT_MODELS
from synapse.providers.errors import ModelRejected, ModelUnavailable
from synapse.studio.assistant import tools
from synapse.studio.assistant.limits import SAY_MAX_SENTENCES, SAY_QUESTION_MAX_SENTENCES, AssistantLimits, cap_say
from synapse.studio.assistant.intake import stored
from synapse.studio.assistant.quoting import render_tool_result, render_user_turn
from synapse.studio.assistant.store import AssistantStore, Session
from synapse.studio.assistant.tools import ToolContext, ToolResult, current_role
from synapse.studio.blocks.common import canonical_json
from synapse import otel, usage
from synapse.tracing import trace_labels
from synapse.usage import price_of

IDENTITY = "studio-assistant"
JOB_KIND = "assistant_turn"
ALLOWED_MODELS = ASSISTANT_MODELS
log = logging.getLogger(__name__)
CAP_MESSAGE = "I have reached my limit for this chat. You can keep editing by hand."
DOWN_MESSAGE = "The assistant is unavailable right now. Nothing was changed."
NO_DRAFT_MESSAGE = "I could not draft this yet. Tell me what you want changed, or edit it by hand."
NO_KEY_MESSAGE = "The assistant is not set up: ask an admin to configure the assistant key. Nothing was changed."
ENDED_MESSAGE = "This chat has ended ({status}). Start a new chat to go on."
TURN_CAP_MESSAGES = {  # a per-turn cap ends the turn only: the chat stays open for a smaller ask
    "turn_tool_calls": "I stopped this turn at its limit of {value} tool calls. Ask for a smaller step, or split the request.",
    "wall_s": "I stopped this turn at its time limit of {value} seconds. Try again, or ask for a smaller step.",
}


def model_allowed(kind: str | None, model: str | None) -> bool:
    """A Claude model must be one the assistant was built for (ALLOWED_MODELS); an SDK that names no kind counts as Claude.
    Any other kind is the builder role's own entry, admitted by the role's start-up check (forced_tool, probe) in model.py."""
    return model in ALLOWED_MODELS or (kind is not None and not kind.startswith("anthropic"))


class NoKeyError(ModelUnavailable):
    """No usable key: a model outage that is the operator's to fix, so the turn says so (code no_key)."""
COMPACT_AT_BYTES = 64 * 1024
COMPACT_KEEP_TURNS = 4
NOTE_MAX_BYTES = 4 * 1024
NOTE_REPLACED = 3
COMPACTED_LINE = ("{n} earlier turns of this chat were left out to keep it short. If this chat has proposals, a state note lists them "
                  "(the oldest may be left out).")
STATE_LEAD = (f"Proposals in this chat so far, written by code from the proposal table. The newest {NOTE_REPLACED} accepted saves carry the values "
              "they replaced (for an undo; compare with blocks_read, a save may have been partial): ")


@dataclass(frozen=True)
class Job:
    id: str
    session: str
    message_id: int
    attempt: int = 1


@dataclass(frozen=True)
class ModelReply:
    tool: str  # a name from tools.TOOL_NAMES, or whatever the model invented
    args: dict
    tokens: int


@dataclass(frozen=True)
class TurnResult:
    status: str  # said, limit, unavailable, ended
    tool_calls: int
    tokens: int
    cap: str | None = None  # the limit that ended the turn: session_turns, session_tokens, daily_tokens_per_admin, turn_tool_calls or wall_s


class ForcedModel(Protocol):
    """A forced-tool call (tool_choice any). `model` is the model id, checked against ALLOWED_MODELS."""

    model: str

    def call(self, system: list[dict], messages: list[dict], tools: list[dict], *, budget_tokens: int) -> ModelReply: ...


class JobQueue(Protocol):
    """The job queue (synapse/studio/jobs.py); only these two calls are used."""

    def claim(self, kind: str, *, identity: str) -> Job | None: ...

    def report(self, job_id: str, status: str) -> None: ...


class Port(Protocol):
    """What the worker needs from the studio side: in-process here (LocalPort), over HTTP in the container."""

    def session(self, sid: str) -> Session | None: ...
    def history(self, sid: str) -> list[dict]: ...
    def state_note(self, sid: str) -> dict | None: ...
    def call_tool(self, sid: str, name: str, args: dict) -> ToolResult: ...
    def add_message(self, sid: str, role: str, payload: dict) -> int: ...
    def add_usage(self, sid: str, tokens: int, turns: int) -> Session: ...
    def daily_tokens(self, user: str) -> int: ...
    def set_status(self, sid: str, status: str) -> None: ...
    def staged_since(self, sid: str, message_id: int) -> bool: ...
    def answered_since(self, sid: str, message_id: int) -> bool: ...
    def heartbeat(self) -> None: ...


def _before(value) -> dict:
    """A replaced value for the note, whole or not at all: one over half the note's budget is named as left out, never cut."""
    return {"before_left_out": True} if len(canonical_json(value)) > NOTE_MAX_BYTES // 2 else {"before": value}


class LocalPort:
    def __init__(self, studio, assistant: AssistantStore, chain, stager, *, roles: Callable[[str], str | None], **services: Any):
        """`roles` gives a user's role now (the staff directory); None when the user is no longer staff."""
        self.studio, self.assistant, self.chain, self.stager, self.services = studio, assistant, chain, stager, services
        self.roles = roles

    def session(self, sid):
        return self.assistant.session(sid)

    def history(self, sid):
        """Every admin and say row of the session as API messages, verbatim: admin text is re-rendered (attachments quoted), a tool
        round of an earlier turn is left out (the model reads again; the state note carries what it cannot). Past COMPACT_AT_BYTES the
        sticky compaction leaves out the middle once: the first message and the newest COMPACT_KEEP_TURNS turns stay whole."""
        rows, cut = self.assistant.chat_messages(sid), self.assistant.compacted_through(sid)
        out = self._render(rows, cut)
        later = [m["id"] for m in rows if m["role"] == "admin" and m["id"] > cut]
        if len(later) >= 2 * COMPACT_KEEP_TURNS and len(canonical_json(out)) > COMPACT_AT_BYTES:
            cut = rows[[m["id"] for m in rows].index(later[-COMPACT_KEEP_TURNS]) - 1]["id"]
            try:
                self.assistant.set_compacted_through(sid, cut)
            except Exception as e:  # the cut is not stored: this turn still serves it, the next recomputes it
                warn_limited("assistant compaction", e)
            out = self._render(rows, cut)
        return out

    @staticmethod
    def _render(rows, cut):
        first = next((m for m in rows if m["role"] == "admin"), None)
        out: list[dict] = []
        for m in rows:
            if m["id"] <= cut and m is not first:
                continue
            if m["role"] == "admin":
                role, blocks = "user", render_user_turn(None, stored(m["payload"]))
            else:
                role, blocks = "assistant", [{"type": "text", "text": m["payload"]["say"]}]
            if out and out[-1]["role"] == role:
                out[-1]["content"] += blocks
            else:
                out.append({"role": role, "content": blocks})
            if m is first and cut:
                left = sum(1 for x in rows if x["role"] == "admin" and x["id"] <= cut and x is not first)
                if left:
                    out[-1]["content"].append({"type": "text", "text": COMPACTED_LINE.format(n=left)})
        return out

    def state_note(self, sid):
        """The proposals of this session, written by code from the proposal table (never from model text): a tool round of an
        earlier turn is not replayed, so an undo would otherwise rebuild the old body from memory. Over NOTE_MAX_BYTES the oldest
        entries are dropped whole."""
        s = self.assistant.session(sid)
        props = self.stager.proposals(Subject(IDENTITY, "internal", user=s.user, role="admin"), sid)
        newest_accepted = [p["id"] for p in props if p["status"] == "accepted"][-NOTE_REPLACED:]
        last_invalid = next((p["id"] for p in reversed(props) if p["status"] == "invalid"), None)
        entries = []  # (section, entry) in proposal order, so the oldest is first
        for p in props:
            e = {"kind": p["kind"], "name": p["name"]}
            if p["status"] == "accepted":
                d = self.studio.store.get_draft(p["kind"], p["name"])
                e["draft_rev"] = d.rev if d else None
                if p["id"] in newest_accepted:
                    e["replaced"] = [{"path": ".".join(c["path"]), **_before(c["before"])} for c in p["diff"]["changes"]]
            elif p["status"] == "staged":
                e["id"] = p["id"]
            elif p["status"] == "invalid":
                if p["id"] != last_invalid:
                    continue
                e["issues"] = [i["code"] for i in p["issues"]]
            entries.append((p["status"], e))
        left_out = 0
        while entries:
            note = {sec: [e for k, e in entries if k == sec] for sec in ("accepted", "staged", "rejected") if any(k == sec for k, _ in entries)}
            if any(k == "invalid" for k, _ in entries):
                note["invalid"] = next(e for k, e in reversed(entries) if k == "invalid")
            if left_out:
                note["left_out"] = left_out
            if len(render_tool_result("state", note).encode()) <= NOTE_MAX_BYTES:
                return note
            entries.pop(0)
            left_out += 1
        return {"left_out": left_out} if left_out else None

    def call_tool(self, sid, name, args):
        s = self.assistant.session(sid)
        role = current_role(self.roles, s.user)
        if role is None:
            self.audit_denied(sid, name, args)
            return ToolResult(False, code="forbidden")
        return tools.call_tool(self._ctx(s, role), name, args)

    def _ctx(self, s, role):
        # the call is the assistant's; its rights are the session admin's role as it is now, not as it was at session start
        return ToolContext(s, Subject(IDENTITY, "internal", user=s.user, role=role), self.studio, self.assistant,
                           self.chain, stager=self.stager, **self.services)

    def audit_denied(self, sid, name, args):
        try:
            tools.audit_refused(self._ctx(self.assistant.session(sid), None), name, args)
        except AuditUnavailable:
            pass

    def add_message(self, sid, role, payload):
        return self.assistant.add_message(sid, role, payload)

    def add_usage(self, sid, tokens, turns):
        return self.assistant.add_usage(sid, tokens, turns)

    def daily_tokens(self, user):
        return self.assistant.daily_tokens(user)

    def set_status(self, sid, status):
        self.assistant.set_status(sid, status)

    def staged_since(self, sid, message_id):
        return any(m["role"] == "tool" and m["payload"].get("staged")
                   for m in self.assistant.messages(sid, after=message_id, limit=100).items)

    def answered_since(self, sid, message_id):
        return any(m["role"] == "assistant" for m in self.assistant.messages(sid, after=message_id, limit=100).items)

    def heartbeat(self):
        self.assistant.beat()



def run_turn(job: Job, *, model: ForcedModel, port: Port, limits: AssistantLimits, clock: Callable[[], float],
             prompt: str, paid: list[int] | None = None) -> TurnResult:
    """`paid` follows [tokens charged, tool calls made], so a caller can still read them when the turn raises."""
    try:
        return _turn(job, model=model, port=port, limits=limits, clock=clock, prompt=prompt, paid=paid if paid is not None else [0, 0])
    except BaseException:  # a crash still answers, so the session is not left with a turn pending for ever
        try:
            if not port.answered_since(job.session, job.message_id):
                port.add_message(job.session, "assistant", {"say": DOWN_MESSAGE, "code": "unavailable"})
        except Exception as e:
            warn_limited("assistant down message", e)
        raise


def _timed(fn, timeout: float):
    """fn with a time limit. A hung call is abandoned (its thread ends when the call does); the turn goes on without it."""
    ex = ThreadPoolExecutor(max_workers=1)
    try:
        return ex.submit(contextvars.copy_context().run, fn).result(timeout=timeout)  # the usage scope crosses into the thread
    finally:
        ex.shutdown(wait=False)


def _soft(sid: str, cap: str, before: int, after: int, soft: int | None) -> None:
    """The first call that takes a total past its soft limit is logged and counted once; nothing else changes."""
    if soft is not None and before < soft <= after:
        log.warning("assistant session %s passed its soft %s limit (%d)", sid, cap, soft)
        otel.assistant_soft_limit(cap)


def result_text(name: str, res: ToolResult) -> str:
    """What the model reads back for a tool call."""
    return render_tool_result(name, res.data) if res.ok else json.dumps({"error": res.code})


def turn_start(port: Port, sid: str, use_id: str) -> list[dict]:
    """The round a turn starts with, after the admin's message: the catalogue.read call and its result, then the state note."""
    round_ = [{"type": "tool_result", "tool_use_id": use_id, "content": result_text("catalogue.read", port.call_tool(sid, "catalogue.read", {}))}]
    if (note := port.state_note(sid)) is not None:
        round_.append({"type": "text", "text": STATE_LEAD + render_tool_result("state", note)})
    return [{"role": "assistant", "content": [{"type": "tool_use", "id": use_id, "name": tools.wire_name("catalogue.read"), "input": {}}]},
            {"role": "user", "content": round_}]


def _turn(job: Job, *, model: ForcedModel, port: Port, limits: AssistantLimits, clock: Callable[[], float],
          prompt: str, paid: list[int]) -> TurnResult:
    sid, start, calls, tokens, nudged = job.session, clock(), 0, 0, False
    s = port.session(sid)
    if s is None or s.status != "open":
        return TurnResult("ended", 0, 0)

    def stop(status: str, text: str, code: str, cap: str | None = None) -> TurnResult:
        port.add_message(sid, "assistant", {"say": text, "code": code})  # the words are code's, never the model's
        if status == "limit":
            port.set_status(sid, "limit")
        return TurnResult(status, calls, tokens, cap)

    def turn_cap(cap: str) -> TurnResult:
        value = getattr(limits, cap)
        port.add_message(sid, "assistant", {"say": TURN_CAP_MESSAGES[cap].format(value=f"{value:g}"), "code": cap, "value": value})
        return TurnResult("limit", calls, tokens, cap)

    if s.turns >= limits.session_turns:
        return stop("limit", CAP_MESSAGE, "limit", "session_turns")
    n = port.add_usage(sid, 0, 1).turns
    system, messages, schemas = tools.builder_system(prompt), port.history(sid), tools.wire_schemas()
    if messages and messages[-1]["role"] == "user":
        messages += turn_start(port, sid, f"toolu_{job.id}_0")
    else:
        port.call_tool(sid, "catalogue.read", {})
    with usage.scoped(run_id=sid, turn=n):  # rows the model call writes (in _timed's thread too) join to this session and turn
        while True:
            s = port.session(sid)
            if s.status != "open":  # ended during this turn (a third refused call, or closed): the turn still answers
                return stop("ended", ENDED_MESSAGE.format(status=s.status), s.status)
            day = port.daily_tokens(s.user)
            if s.tokens >= limits.session_tokens or day >= limits.daily_tokens_per_admin:
                return stop("limit", CAP_MESSAGE, "limit", "session_tokens" if s.tokens >= limits.session_tokens else "daily_tokens_per_admin")
            if calls >= limits.turn_tool_calls:
                return turn_cap("turn_tool_calls")
            if clock() - start >= limits.wall_s:
                return turn_cap("wall_s")
            budget = min(limits.session_tokens - s.tokens, limits.daily_tokens_per_admin - day)  # at least 1 here: the check above returned otherwise
            # shortcut: reserves MAX_TOKENS only. The call that fits may count more (a cache miss writes at 1.25), so the hard cap is passed by at most one call. A worst-case reserve is a compaction miss: 64 KiB at ~2.5 bytes a token is ~26k, written at 1.25 is ~33k, plus MAX_TOKENS is ~34k of 60k, and it would end chats that warm calls (~4k) still fit; pinned by test_the_hard_cap_is_passed_by_at_most_one_call_and_no_call_follows
            if budget < MAX_TOKENS:  # a call cannot fit: the cap ends the chat here, not the model client's refusal (that one is the money gate's, "unavailable")
                return stop("limit", CAP_MESSAGE, "limit",
                            "session_tokens" if limits.session_tokens - s.tokens <= limits.daily_tokens_per_admin - day else "daily_tokens_per_admin")
            try:
                reply = _timed(lambda: model.call(system, messages, schemas, budget_tokens=budget), limits.model_timeout_s)
            except NoKeyError:
                return stop("unavailable", NO_KEY_MESSAGE, "no_key")
            except (ModelUnavailable, ModelRejected, BudgetExceeded, TimeoutError):
                return stop("unavailable", DOWN_MESSAGE, "unavailable")
            tokens += reply.tokens
            paid[0] = tokens
            after = port.add_usage(sid, reply.tokens, 0).tokens
            _soft(sid, "session_tokens", s.tokens, after, limits.session_tokens_soft)
            # day is read before the call: two chats of one admin at once can count a crossing twice or miss it (observe-only, accepted)
            _soft(sid, "daily_tokens_per_admin", day, day + reply.tokens, limits.daily_tokens_per_admin_soft)
            if clock() - start >= limits.wall_s:
                return turn_cap("wall_s")
            args = reply.args
            if reply.tool == "say" and isinstance(args.get("text"), str):
                asks = args.get("question") is True
                text, cut = cap_say(args["text"], SAY_QUESTION_MAX_SENTENCES if asks else SAY_MAX_SENTENCES, asks)
                if cut:  # the prompt asks for the limit; this holds it whatever the model sends
                    args = {**args, "text": text}
                    otel.count(__name__, "synapse.assistant.say_trimmed", unit="{say}")
            res = port.call_tool(sid, reply.tool, args)
            if reply.tool == "say" and res.code == "propose_first":  # a second open question: back to the model once, then code ends the turn
                if nudged:
                    return stop("said", NO_DRAFT_MESSAGE, "propose_first")
                nudged = True
            elif reply.tool == "say" and res.ok:
                return TurnResult("said", calls, tokens)
            # a refused say goes back to the model as any refused call does: it is counted, and the caps end the turn with a reply
            calls += 1
            paid[1] = calls
            staged = bool(res.ok and res.data and res.data.get("status") == "staged")
            port.add_message(sid, "tool", {"tool": reply.tool[:40], "ok": res.ok, "code": res.code, "staged": staged})
            text = result_text(reply.tool, res)
            use_id = f"toolu_{job.id}_{calls}"
            messages.append({"role": "assistant", "content": [{"type": "tool_use", "id": use_id, "name": tools.wire_name(reply.tool)[:64],
                                                               "input": args}]})
            messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": use_id, "content": text}]})


class AssistantWorker:
    def __init__(self, queue: JobQueue, port: Port, model: ForcedModel, *, prompt: str, limits: AssistantLimits,
                 clock: Callable[[], float], tracer: trace.Tracer | None = None):
        if not model_allowed(getattr(model, "kind", None), model.model):
            raise ValueError("the assistant runs on Sonnet 5.5, Haiku 5.5 or the builder role's own non-Claude entry")
        self.queue, self.port, self.model, self.prompt, self.limits, self.clock = queue, port, model, prompt, limits, clock
        self.tracer = tracer or trace.NoOpTracer()

    def run_once(self) -> bool:
        self.port.heartbeat()
        job = self.queue.claim(JOB_KIND, identity=IDENTITY)
        if job is None:
            return False
        if job.attempt > 1 and self.port.staged_since(job.session, job.message_id):
            self.queue.report(job.id, "done")  # a proposal is already staged; running the turn again would stage a second
        else:
            paid = [0, 0]
            # the Builder chat's trace in Langfuse: the chat id is its session; no exception text goes on the span
            with self.tracer.start_as_current_span("assistant.turn", attributes={"langfuse.session.id": job.session, "gen_ai.conversation.id": job.session, **trace_labels()},
                                                   record_exception=False, set_status_on_exception=False) as span:
                try:
                    result = run_turn(job, model=self.model, port=self.port, limits=self.limits, clock=self.clock, prompt=self.prompt, paid=paid)
                    status = result.status
                    self._counted(result.tokens)
                    self._rounds(result.tokens, result.tool_calls)
                    if result.cap:
                        otel.count(__name__, "synapse.assistant.cap_hits", attrs={"synapse.cap": result.cap}, unit="{hit}")
                except Exception as e:  # run_turn already told the admin; reporting ends the job, so the turn is not retried and paid twice
                    warn_limited("assistant turn", e)
                    status = "unavailable"
                    self._counted(paid[0])  # calls charged before the raise are in the ledger, so they count here too
                    self._rounds(*paid)
                span.set_attribute("synapse.outcome", status)
                otel.count(__name__, "synapse.assistant.turns", attrs={"synapse.assistant.status": status}, unit="{turn}")
            self.queue.report(job.id, status)
        return True

    @staticmethod
    def _rounds(tokens: int, calls: int) -> None:
        """A turn that made no model call ran no rounds (a refusal before the turn too): no sample."""
        if tokens > 0:
            otel.observe(__name__, "synapse.assistant.tool_rounds", calls, unit="{call}", buckets=(0, 1, 2, 3, 4, 6, 8, 12, 16))

    @staticmethod
    def _counted(tokens: int) -> None:
        """A turn that made no model call spent nothing: no sample, so the lowest bucket is not a pile of zeros."""
        if tokens > 0:
            otel.observe(__name__, "synapse.assistant.counted_tokens", tokens, unit="{token}",
                         buckets=(1000, 2500, 5000, 10000, 20000, 40000, 80000, 160000))


def counted_tokens(u: Usage, model: str) -> int:
    """What a call counts against the session cap: input + output + cache reads and writes weighted by the model's price
    ratios, rounded up once. No cache tokens: no price lookup. No price row or a free input: reads 1/10, writes 5/4."""
    if not (u.cache_read_tokens or u.cache_creation_tokens):
        return u.input_tokens + u.output_tokens
    w_read, w_write = Fraction(1, 10), Fraction(5, 4)
    try:
        p = price_of(model)
        if p.input:
            w_read, w_write = Fraction(str(p.cache_read)) / Fraction(str(p.input)), Fraction(str(p.cache_write)) / Fraction(str(p.input))
    except KeyError:
        pass
    return u.input_tokens + u.output_tokens + ceil(w_read * u.cache_read_tokens + w_write * u.cache_creation_tokens)


class ClaudeForced:
    """The forced-tool call over ClaudeClient (the role `builder`, any provider kind). Tool names go out with `_` for `.`."""

    def __init__(self, sdk: Any = None, *, timeout_s: float | None = None):
        from synapse.providers.factory import make_sdk  # lazy: building the SDK reads the provider config
        self._sdk = sdk if sdk is not None else make_sdk("builder")
        self.timeout_s = timeout_s  # the SDK's own limit, so a hung call ends and no abandoned thread keeps paying

    @property
    def model(self) -> str | None:
        resolved = getattr(self._sdk, "resolved", None)
        return resolved.model if resolved else None

    @property
    def kind(self) -> str | None:
        return getattr(getattr(self._sdk, "resolved", None), "kind", None)

    def call(self, system, messages, tools_, *, budget_tokens):
        if not model_allowed(self.kind, self.model):
            raise ValueError("model not allowed")
        client = ClaudeClient(budget_tokens, self._sdk, role="builder")
        r = client.create("assistant", max_tokens=MAX_TOKENS, system=system, tools=tools_, tool_choice={"type": "any"},
                          messages=messages, **({"timeout": self.timeout_s} if self.timeout_s else {}))
        block = next((b for b in r.content if b.type == "tool_use"), None)
        if block is None or not isinstance(block.input, dict):  # an emulated forced reply that was not valid JSON has input None
            raise ModelRejected("no tool call")
        return ModelReply(tools.from_wire(block.name), dict(block.input), counted_tokens(client.usage["assistant"], client.model))

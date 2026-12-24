"""Shared worker plumbing: call-state client, guarded tool results, session wiring."""
import asyncio
import gc
import json
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime

import httpx
from livekit.agents import ConversationItemAddedEvent, get_job_context
from livekit.agents.telemetry import set_tracer_provider, tracer
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.trace import Status, StatusCode

from synapse.guard import _ITEM_RE, _RUN, PREAMBLE, PUBLIC_VALUES_MAX, RESULT_MAX, cue_state, mask_display, mask_keeping_numbers, quote_untrusted, screen
from synapse.guard.levels import screen_at
from synapse.guard.slots import canonical, decide
from synapse.guard.vocab import label_key
from synapse.errlog import warn_limited
from synapse.evals.client import MODEL
from synapse.tracing import emit_span
from synapse.logsetup import stamp_trace_ids
from synapse.usage import ExecMode, UsageLedger, declare_process
from synapse.tls.clients import async_transport
from synapse.providers.factory import make_async_sdk
from synapse.providers.registry import span_tags
from synapse import otel
from synapse.tracing import (AGENT_HEADER, IDENTITY_HEADER, CallSpanProcessor, flush, inject_headers, make_provider, note_call_vocab,
                             note_identity_header, note_result_identity, use_free_models, use_moments)
from synapse.workers import lines
from synapse.workers.turn_trace import TurnTrace
from synapse.knowledge.settings import sampling_offered
from synapse.workers.providers_wiring import check_providers, require_ok

log = logging.getLogger(__name__)
# httpx logs every request's full URL, and memory recall puts caller keywords in the query string
for _name in ("httpx", "httpcore", "httpx2", "httpcore2", "anthropic", "openai"):
    logging.getLogger(_name).setLevel(logging.WARNING)

def _mask_value(v):
    if isinstance(v, dict):
        return {k: _mask_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_mask_value(x) for x in v]
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return mask_display(v if isinstance(v, str) else str(v))


class MaskPiiExtras(logging.Filter):
    """livekit logs raw caller text as `lk.pii.*` extras; mask each with the house masker before any handler formats it.
    Never raises and never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        for k in [k for k in record.__dict__ if isinstance(k, str) and k.startswith("lk.pii.")]:
            try:
                record.__dict__[k] = _mask_value(record.__dict__[k])
            except Exception as e:  # fail closed: the value is withheld, the line still goes out
                record.__dict__[k] = "[withheld]"
                warn_limited("log pii mask", e)
        return True


_PII_FILTER = MaskPiiExtras()


def install_pii_filter() -> None:
    """Attach to the loggers livekit logs through and to any root handler already present. Idempotent."""
    for name in ("livekit.agents", "dtmf-inputs"):
        lg = logging.getLogger(name)
        if _PII_FILTER not in lg.filters:
            lg.addFilter(_PII_FILTER)
    for h in logging.getLogger().handlers:
        if _PII_FILTER not in h.filters:
            h.addFilter(_PII_FILTER)


install_pii_filter()  # at import: the job processes import this module too

FLUSH_SECONDS = 2.0


def once(fn: Callable[[], Awaitable[None]]) -> Callable[[], asyncio.Future]:
    """Start fn() as a task on the first call; every call returns that same task."""
    task = None

    def start() -> asyncio.Future:
        nonlocal task
        if task is None:
            task = asyncio.ensure_future(fn())
        return task
    return start


CALL_LOCKED = {"refused": "call locked"}  # what a write tool answers once a caller turn locked the call; the eval harness answers the same
WITHHELD = "[content withheld: flagged as possible instructions]"


async def _trace_headers(request: httpx.Request) -> None:
    inject_headers(request.headers)


_SERVICE_ROUTE = re.compile(r"[a-z_]{1,32}")
_MEMORY_KIND = re.compile(r"[a-z_]{1,20}")
_DAY = re.compile(r"\d{4}-\d\d-\d\d")


class TurnEvidence:
    """Timings for the per-turn metrics line, collected since the last assistant line was logged. Seconds and counts only,
    keyed by the names of our own tools and routes: never a word of the call."""

    MAX = PUBLIC_VALUES_MAX

    def __init__(self) -> None:
        self.ledger = UsageLedger()  # never reset
        self.model = MODEL
        self.fillers: set[str] = set()  # item ids whose generated text was a filler
        self.prefix_sha: str | None = None  # the current agent's cached prefix, set at agent or step enter
        self.entries: dict[str, str] = {}  # LLM label -> providers entry, from the session's model
        self.turns = TurnTrace()  # never reset: the call's turn spans
        self.reset()

    def answers(self, item) -> bool:
        """An assistant line that answers the turn. A filler only fills the wait: the turn's timings stay for the answer."""
        return (item.type == "message" and item.role == "assistant" and item.text_content not in lines.FILLERS
                and getattr(item, "id", None) not in self.fillers)

    def reset(self) -> None:
        self.model_ttft: list[float] = []  # -1.0: the request produced no output
        self.model_cancelled = 0
        self.answered_by: str | None = None  # the model the turn's last request ran on: an agent may have its own
        self.model_tokens = [0, 0, 0, 0]  # uncached input, cache read, cache creation, output
        self.cost: float | None = 0.0  # USD; None: one request was unpriced
        self.tts_ttfb: list[float] = []
        self.stt_seconds: list[float] = []
        self.tools: dict[str, list[float]] = {}
        self.tool_runs: list[dict] = []  # each run in order: name, seconds and, for a connector tool, its attempts
        self.calls: dict[str, list[float]] = {}
        self.more = 0
        self.turn_ended_at: float | None = None
        self.end_of_turn: float | None = None
        self.memory_ids: list[str] = []  # "<kind>:<id>": opaque ids, never text
        self.memory_sources: list[dict] = []  # each item read: its kind and the day it was saved, never text

    def attach(self, session) -> None:
        """Listen to the library's per-request metrics of the session's model, voice and transcription."""
        for name in ("llm", "stt", "tts"):
            part = getattr(session, name, None)
            if name == "llm" and part is not None:
                self.model = getattr(part, "model", MODEL)
            self.listen(part)

    def listen(self, part) -> None:
        """Count one model's or voice's requests: the session's, or an agent's own."""
        if part is not None and hasattr(part, "on"):
            self.entries.update(getattr(part, "synapse_entries", {}))
            part.on("metrics_collected", self._metric)

    def _metric(self, ev) -> None:
        kind = getattr(ev, "type", "")
        if kind == "llm_metrics":
            self.answered_by = getattr(getattr(ev, "metadata", None), "model_name", None) or self.answered_by
            self.model_cancelled += bool(ev.cancelled)
            if hasattr(ev, "prompt_tokens"):
                before = self._cost()
                self.ledger.record_llm_metrics("voice", ev, self.model, prefix_sha=self.prefix_sha, entry=self.entries.get(getattr(ev, "label", ""), ""))
                cr, cc = max(0, ev.prompt_cached_tokens or 0), max(0, ev.cache_creation_tokens or 0)
                for i, n in enumerate((max(0, (ev.prompt_tokens or 0) - cr - cc), cr, cc, max(0, getattr(ev, "completion_tokens", 0) or 0))):
                    self.model_tokens[i] += n
                if before is not None and (now := self._cost()) is not None:
                    emit_span("turn.cost", {"synapse.cost.turn_usd": now - before, "synapse.cost.call_usd": now})
                    self.cost = None if self.cost is None else self.cost + now - before
                else:
                    self.cost = None
            self._add(self.model_ttft, ev.ttft)
            self._stage("llm", ev, {"synapse.turn.cancelled": bool(ev.cancelled),
                                    **({"synapse.turn.first_token_s": round(ev.ttft, 3)} if ev.ttft >= 0 else {}),
                                    **({"synapse.turn.model": m} if isinstance(m := getattr(getattr(ev, "metadata", None), "model_name", None), str) else {}),
                                    **({"synapse.turn.output_tokens": ev.completion_tokens or 0, "synapse.turn.cache_read_tokens": ev.prompt_cached_tokens or 0,
                                        "synapse.turn.cache_creation_tokens": ev.cache_creation_tokens or 0} if hasattr(ev, "prompt_tokens") else {})})
        elif kind == "tts_metrics":
            self._add(self.tts_ttfb, ev.ttfb)
            self._stage("tts", ev, {"synapse.turn.ttfb_s": round(ev.ttfb, 3)} if ev.ttfb >= 0 else {})
        elif kind == "stt_metrics":
            self._add(self.stt_seconds, ev.duration)

    def _stage(self, name: str, ev, attrs: dict) -> None:
        """A model or voice request as a turn stage: it ended at the metric's timestamp after its duration."""
        end, seconds = getattr(ev, "timestamp", None), getattr(ev, "duration", None)
        if isinstance(end, int | float) and isinstance(seconds, int | float):
            self.turns.stage(name, end - seconds, end, {"synapse.turn.total_s": round(seconds, 3), **attrs})

    def _cost(self) -> float | None:
        try:
            return self.ledger.cost_usd()
        except KeyError:
            return None

    def _add(self, items: list, seconds: float) -> None:
        if len(items) < self.MAX:
            items.append(round(float(seconds), 3))
        else:
            self.more += 1

    def tool(self, name: str, seconds: float, attempts: int | None = None, args: dict | None = None, result=None,
             outcome: str | None = None, started: float | None = None, shown: str | None = None, public: list[str] | None = None) -> None:
        """One tool run. Its arguments and result pass the personal-data hiding here (shown_args, shown_result)."""
        self._add(self.tools.setdefault(name, []), seconds)
        ended = time.time() - (0.0 if started is None else time.monotonic() - started - float(seconds))  # started is on the monotonic clock
        self.turns.stage(f"tool {name}", ended - float(seconds), ended, {"synapse.tool.name": name, **({"synapse.tool.outcome": outcome} if outcome else {}),
                                                                         **({"synapse.tool.attempts": attempts} if attempts is not None else {})})
        if len(self.tool_runs) < self.MAX:
            self.tool_runs.append({"_at": time.monotonic() - float(seconds) if started is None else started, "name": name, "s": round(float(seconds), 3), **({"attempts": attempts} if attempts is not None else {}),
                                   **({"args": shown_args(args)} if args else {}),
                                   **({"result": shown if shown is not None else shown_result(name, result)} if result is not None else {}),
                                   **({"public": public} if public and shown is not None else {}),  # declared-public values of `shown` (mcp_tools.public_values)
                                   **({"outcome": outcome} if outcome else {})})

    def _offsets(self) -> list[dict]:
        """The runs with each start as seconds after the turn's first one, so overlap (parallel calls) can be seen."""
        first = min((r["_at"] for r in self.tool_runs), default=0.0)
        return [{**{k: v for k, v in r.items() if k != "_at"}, "from_s": round(r["_at"] - first, 3)} for r in self.tool_runs]

    def call(self, route: str, seconds: float) -> None:
        route = route if _SERVICE_ROUTE.fullmatch(route) else "other"
        self._add(self.calls.setdefault(route, []), seconds)
        now = time.time()
        self.turns.stage(f"http {route}", now - seconds, now)

    def memory(self, kind: str | None, items: list[dict]) -> None:
        """The ids of the memory items a fetch returned; an item without an id is skipped. The kind goes with the id."""
        kind = kind if _MEMORY_KIND.fullmatch(kind or "") else "other"
        ids = [f"{kind}:{i}"[:80] for x in items if (i := x.get("id")) is not None]
        self.memory_ids += ids[:self.MAX - len(self.memory_ids)]
        days = [d[:10] if isinstance(d := x.get("ts"), str) and _DAY.match(d) else None for x in items if isinstance(x, dict)]
        self.memory_sources += [{"kind": kind, "at": d} for d in days][:self.MAX - len(self.memory_sources)]

    def turn_ended(self, message=None, agent: str = "") -> None:
        """The caller's turn was accepted: the first audio of its answer is timed from here. `message` is the turn's own,
        `agent` the id of the agent whose hook took it."""
        self.turn_ended_at = time.time()
        delay = (getattr(message, "metrics", None) or {}).get("end_of_turn_delay")
        self.end_of_turn = round(float(delay), 3) if isinstance(delay, int | float) else None
        if message is not None:
            self.turns.caller(message, agent)

    def take(self, item) -> dict:
        """What the assistant line `item` follows, then start again. `first_audio_s` is on the first line spoken after a turn only."""
        started = (getattr(item, "metrics", None) or {}).get("started_speaking_at")
        out = {"model_requests": len(self.model_ttft) + self.more, "model_ttft": self.model_ttft,
               "model_cancelled": self.model_cancelled, "input_tokens": self.model_tokens[0],
               "cache_read_tokens": self.model_tokens[1], "cache_creation_tokens": self.model_tokens[2],
               "output_tokens": self.model_tokens[3], "model": self.answered_by or self.model, "tts_ttfb_s": self.tts_ttfb, "stt_s": self.stt_seconds,
               "tool_s": self.tools, "tool_runs": self._offsets(), "call_s": self.calls, "memory_ids": self.memory_ids,
               "memory_sources": self.memory_sources}
        if isinstance(started, int | float) and self.turn_ended_at is not None:
            out["first_audio_s"] = round(started - self.turn_ended_at, 3)
        if self.end_of_turn is not None:
            out["end_of_turn_s"] = self.end_of_turn
        if self.cost is not None and out["model_requests"]:
            out["cost_usd"] = round(self.cost, 6)
        self.reset()
        return out


TIMING_MAX_S = 86400.0  # call-state's bound on one timing
TOKENS_MAX = 10_000_000  # call-state's bound on one turn's token count
COST_MAX_USD = 1000.0  # call-state's bound on one turn's cost
TOKEN_KEYS = ("input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens")
NEWER_TIMING_KEYS = ("cost_usd", "tools", "output_tokens", "model", "memory_reads", "memory_sources")  # what an older call-state refuses: the line is sent again without them
_TOOL_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
HANDLE = re.compile(r"(?:card|txn)-[0-9]{1,2}")  # this call's own handles: never a bank id or a card number
_ARG_KEY = re.compile(r"[a-z_]{1,32}")
_CODE = re.compile(r"[a-z_]{1,32}")
SHOWN_WITHHELD = "withheld"  # what Explain shows for a value it keeps; call-state compares it
TRANSFER_OUTCOMES = ("done", "failed")  # a transfer's evidence (base.timed_tool): public, it holds no customer data


def shown_args(args: dict) -> dict:
    """A tool call's arguments as Explain may show them: the names, and a value only when it is a flag or this call's own
    handle. Anything else the model typed (a reason, a query, a name) is withheld: it can be the caller's words."""
    return {k: v if type(v) is bool or isinstance(v, str) and HANDLE.fullmatch(v) else SHOWN_WITHHELD
            for k, v in list(args.items())[:8] if isinstance(k, str) and _ARG_KEY.fullmatch(k)}


def shown_result(name: str, result) -> str:
    """A public tool's result, masked and cut (as Langfuse gets it); every other tool's result is withheld."""
    from synapse.tracing import public_tool
    if name == "transfer" and result in TRANSFER_OUTCOMES:
        return result
    return mask_display(result if isinstance(result, str) else json.dumps(result, default=str))[:RESULT_MAX] if public_tool(name) else SHOWN_WITHHELD
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}")  # call-state's shape for the turn's model id
ATTEMPTS_MAX = 20  # call-state's bound on one tool run's attempts


def _tool_run(r) -> bool:
    return isinstance(r, dict) and isinstance(r.get("name"), str) and bool(_TOOL_NAME.fullmatch(r["name"])) and _seconds(r.get("s")) \
        and ("attempts" not in r or (type(r["attempts"]) is int and 0 <= r["attempts"] <= ATTEMPTS_MAX)) \
        and ("args" not in r or isinstance(r["args"], dict) and len(r["args"]) <= 8 and all(
            _ARG_KEY.fullmatch(k) and (type(v) is bool or v == SHOWN_WITHHELD or isinstance(v, str) and HANDLE.fullmatch(v)) for k, v in r["args"].items())) \
        and ("from_s" not in r or _seconds(r["from_s"])) \
        and ("result" not in r or isinstance(r["result"], str) and len(r["result"]) <= RESULT_MAX) \
        and ("outcome" not in r or isinstance(r["outcome"], str) and bool(_CODE.fullmatch(r["outcome"])))


def _seconds(v) -> bool:
    return isinstance(v, int | float) and math.isfinite(v) and 0 <= v <= TIMING_MAX_S


def turn_timings(evidence: dict) -> dict:
    """The transcript post's share of a turn's evidence (TurnEvidence.take). Numbers only. Any value call-state would refuse
    (a no-output -1.0, a negative, NaN, past the bound) is left out, so a timing can never cost the line its post."""
    def kept(key: str) -> list[float]:
        return [v for v in evidence.get(key, []) if _seconds(v)][:TurnEvidence.MAX]
    out = {"stt_s": kept("stt_s"), "llm_ttft_s": kept("model_ttft"), "tts_ttfb_s": kept("tts_ttfb_s")}
    for key in ("first_audio_s", "end_of_turn_s"):
        if _seconds(gap := evidence.get(key)):
            out[key] = gap
    if runs := [r for r in evidence.get("tool_runs") or [] if _tool_run(r)][:TurnEvidence.MAX]:
        out["tools"] = runs
    sources = [s for s in evidence.get("memory_sources") or [] if isinstance(s, dict) and _MEMORY_KIND.fullmatch(str(s.get("kind")))
               and (s.get("at") is None or isinstance(s["at"], str) and _DAY.fullmatch(s["at"]))][:TurnEvidence.MAX]
    if sources:
        out["memory_sources"] = sources
    kinds = [s["kind"] for s in sources] or [i.split(":", 1)[0] for i in evidence.get("memory_ids") or [] if isinstance(i, str)]
    if reads := {k: kinds.count(k) for k in dict.fromkeys(kinds) if _MEMORY_KIND.fullmatch(k)}:  # counts by kind, never the ids
        out["memory_reads"] = reads
    if evidence.get("model_requests"):
        out.update({k: v for k in TOKEN_KEYS if type(v := evidence.get(k)) is int and 0 <= v <= TOKENS_MAX})
        if isinstance(model := evidence.get("model"), str) and MODEL_ID.fullmatch(model):
            out["model"] = model
        if isinstance(cost := evidence.get("cost_usd"), float) and math.isfinite(cost) and 0 <= cost <= COST_MAX_USD:
            out["cost_usd"] = cost
    return out


async def _timer_start(request: httpx.Request) -> None:
    request.extensions["synapse_started"] = time.perf_counter()


def _timer(evidence: TurnEvidence | None):
    """A response hook: the time to the response headers, under the route's last path part: never the call id, the query or a body."""
    async def done(response: httpx.Response) -> None:
        started = response.request.extensions.get("synapse_started")
        route = response.request.url.path.rsplit("/", 1)[-1]
        if evidence is not None and started is not None and route not in ("partial", "speaking"):
            evidence.call(route, time.perf_counter() - started)
    return done


def _spend(evidence: TurnEvidence | None):
    """A request hook: the call's model spend so far (X-Synapse-Cost, USD; 0 on a local model priced free). Call-state puts
    what each move spent on the graph's agent node. An unpriced model sends nothing: unknown, never 0."""
    async def add(request: httpx.Request) -> None:
        if evidence is not None:
            try:
                request.headers["X-Synapse-Cost"] = f"{evidence.ledger.cost_usd():.6f}"
            except KeyError:
                pass
    return add


def _detail(r: httpx.Response) -> dict:
    """An error reply's JSON object, or {} when a proxy or gateway sent anything else: a refusal never becomes an exception."""
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _fence(owner):
    """A response hook: a 403 "bad token" means this worker's token was replaced, so it calls owner.on_fenced. Other 403s are left alone."""
    async def check(response: httpx.Response) -> None:
        if response.status_code == 403 and owner.on_fenced is not None:
            await response.aread()
            try:
                bad = response.json().get("detail") == "bad token"
            except (ValueError, AttributeError):
                bad = False
            if bad:
                owner.on_fenced(type(owner).__name__)
    return check


def _flow_query(flow: bool) -> dict:
    """The request keywords that ask call-state to add the new flow position to its answer."""
    return {"params": {"flow": "true"}} if flow else {}


REREPORT_EVERY = 2.0


def _relayed(transport):
    """With MCP_URL set the bank actions go through the MCP server (MCP spec section 7); everything else stays direct."""
    if not (url := os.environ.get("MCP_URL")):
        return transport
    from synapse.workers.mcp_tools import BankRelay
    return BankRelay(transport or httpx.AsyncHTTPTransport(), url)


def _export_identity(call_id: str):
    """call-state's verified identity of the call, for this process's trace export only: read off the response header, never
    into the body the worker uses. Never raises and never waits."""
    async def hook(response: httpx.Response) -> None:
        with suppress(Exception):
            note_identity_header(call_id, response.headers.get(IDENTITY_HEADER))
    return hook


class CallStateClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None):
        self.call_id = call_id
        self.on_fenced: Callable[[str], None] | None = None
        self.caller_sid: str | None = None  # the caller's current participant sid; sent on worker requests
        self.guard_unsent = False  # a flagged turn whose report to call-state failed
        self.locked = False  # a caller turn was flagged on this call
        self.refusals = 0
        self._posting: dict[str, asyncio.Future] = {}
        self._reports: set[asyncio.Future] = set()  # held: the loop keeps only a weak reference to a task
        self.flagged: set[str] = set()  # the kinds call-state has recorded for this call
        self._rereport: asyncio.Future | None = None
        self._rereport_at = -REREPORT_EVERY
        self._last_seq: dict[str, int] = {}  # who -> seq of the last line sent for them, for transcript_cut
        self.origin = "voice"  # "chat" | "voice": agent lines' origin
        self.typed_ids: set[str] = set()  # ids of typed turns fed and not yet recorded; any other caller turn is audio
        self._line_seq = 0  # next transcript seq; taken before each send, so a lost reply never makes the next line a repeat
        base_url = base_url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start, _spend(evidence)],
                         "response": [_timer(evidence), _fence(self), _export_identity(call_id)]},
            transport=_relayed(transport or async_transport(base_url)),
            timeout=5.0,
        )

    async def aclose(self):
        if self._rereport:
            self._rereport.cancel()
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    def set_model(self, model: str | None) -> None:
        """The model id the agents run on, reported with every call-state request (X-Synapse-Model): call-state labels the
        graph engine's call.delta rows and node spans with it, beside the prompt version, for the prompt audit."""
        if isinstance(model, str) and model:
            self._http.headers["X-Synapse-Model"] = model

    def _sid(self):
        return {"X-Caller-Sid": self.caller_sid} if self.caller_sid else {}

    async def _call(self, method, path, *, caller=False, **kw):
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", headers=self._sid() if caller else None, **kw)
        r.raise_for_status()
        return r.json()

    def _report_again(self) -> None:
        """One background report of our own sid, none while one is running and none within REREPORT_EVERY seconds of the last."""
        now = time.monotonic()
        if not self.caller_sid or (self._rereport and not self._rereport.done()) or now - self._rereport_at < REREPORT_EVERY:
            return
        self._rereport_at = now
        self._rereport = asyncio.ensure_future(report_caller_joined(self, self.caller_sid))

    async def _read(self, path, unverified):
        """A read with a sid call-state does not hold is refused: to this worker the caller is unverified."""
        for retry in (True, False):  # a 409 reverify is read once more, after the report of the new sid it asks for
            try:
                return await self._call("GET", path, caller=True)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 403 and _detail(e.response).get("detail") == "caller sid mismatch":
                    self._report_again()
                    return unverified
                if not (retry and e.response.status_code == 409 and _detail(e.response).get("reverify")):
                    raise

    async def _action(self, name, *, flow=False, **body):
        if self.guard_unsent and not await self.guard_flag():
            await self.refused_locked()
            return dict(CALL_LOCKED)
        r = await self._http.post(f"/calls/{self.call_id}/action/{name}", json=body, headers=self._sid(), **_flow_query(flow))
        if r.status_code == 409 and _detail(r).get("reverify"):
            return {"refused": "state is unverified"}
        if r.status_code == 403:
            body = _detail(r)
            return {"refused": body.get("detail", "refused"), **({"code": body["code"]} if isinstance(body.get("code"), str) else {})}
        r.raise_for_status()
        return r.json()

    async def refused_locked(self, code: str = "call_locked") -> None:
        """Report a refusal this worker made on its own so it gets an audit row; best effort. `code`: one of call-state's WORKER_REFUSALS."""
        self.refusals += 1
        try:
            await self._http.post(f"/calls/{self.call_id}/guard_flag", headers=self._sid(), json={"refused": code, "turn": self.refusals})
        except Exception:
            log.error("call_id=%s event=refusal_report_failed", self.call_id)

    def refused_soon(self, code: str) -> None:
        """refused_locked in the background, so the report never holds the turn."""
        t = asyncio.ensure_future(self.refused_locked(code))
        self._reports.add(t)
        t.add_done_callback(self._reports.discard)

    async def rating(self, value: int | None) -> None:
        """The caller's spoken rating, once per call: a number or None (unrated), never the words. Best effort."""
        try:
            r = await self._http.post(f"/calls/{self.call_id}/rating", headers=self._sid(), json={"rating": value})
            if r.status_code != 204:
                log.warning("call_id=%s event=rating_refused status=%d", self.call_id, r.status_code)
        except Exception as e:
            log.warning("call_id=%s event=rating_not_sent error=%s", self.call_id, type(e).__name__)

    def rating_soon(self, value: int | None) -> None:
        """rating in the background, so the post never holds the turn."""
        t = asyncio.ensure_future(self.rating(value))
        self._reports.add(t)
        t.add_done_callback(self._reports.discard)

    async def guard_flag(self, kind: str = "other", rules: Sequence[str] = ()) -> bool:
        """Tell call-state a caller turn was flagged; the lock lives there. True when it is recorded. A failure leaves
        `guard_unsent`, which makes every tool of this process refuse until a later post lands: fail closed. One post per
        kind per call: a kind already recorded, or being posted now, is not posted again."""
        if kind in self.flagged and not self.guard_unsent:
            return True
        self.guard_unsent = self.locked = True
        if (t := self._posting.get(kind)) is None:
            t = self._posting[kind] = asyncio.ensure_future(self._post_flag(kind, rules))
            t.add_done_callback(lambda _: self._posting.pop(kind, None))
        return await asyncio.shield(t)

    async def _post_flag(self, kind: str, rules: Sequence[str] = ()) -> bool:
        try:  # the rule ids are a closed list, never text
            r = await self._http.post(f"/calls/{self.call_id}/guard_flag", headers=self._sid(),
                                      json={"kind": kind, **({"rules": sorted(rules)} if rules else {})})
            ended = r.status_code == 404 or (r.status_code == 409 and _detail(r).get("detail") == "call ended")  # 404: evicted after the ended TTL
            self.guard_unsent = not (r.status_code in (202, 204) or ended)
            if r.status_code == 204 or ended:  # 202: locked, but the escalation did not queue: a later flag retries it
                self.flagged.add(kind)
        except Exception:
            log.error("call_id=%s event=guard_flag_failed", self.call_id)
        return not self.guard_unsent

    async def connector_call(self, tool: str, need: str, req: str):
        """Ask call-state to allow one connector tool call: {"ok": True} or {"refused": reason}. `req`: this logical call's id, which its report repeats."""
        return await self._action("connector_call", tool=tool, need=need, req=req)

    async def tool_write(self, tool: str, version: str, args: dict) -> dict:
        """Keep an http write the model asked for as the call's pending write: {"pending": id} or {"refused": reason}."""
        return await self._action("tool_write", tool=tool, version=version, args=args)

    async def tool_confirm(self, pending: str) -> dict:
        """Worker code heard the caller's yes to the read-back: {"confirmed": True} or {"refused": reason}."""
        return await self._action("tool_confirm", pending=pending)

    async def connector_result(self, tool: str, outcome: str, req: str) -> None:
        """Report one allowed connector fetch to call-state's breaker: "ok", "unavailable" for a transient fault, or "cancelled".
        A direct post, never through _action: an unsent guard flag or a new participant must not turn a report into a refusal.
        Never raises: a lost report only undercounts."""
        try:
            r = await self._http.post(f"/calls/{self.call_id}/action/connector_result", json={"tool": tool, "outcome": outcome, "req": req},
                                      timeout=2.0)
            if r.status_code != 200:
                log.warning("call_id=%s event=connector_result_refused status=%s", self.call_id, r.status_code)
        except Exception as e:
            log.warning("call_id=%s event=connector_result_failed error=%s", self.call_id, type(e).__name__)

    async def get_state(self):
        return await self._read("state", {"state": "unverified"})

    async def transcript(self, who, text, final=True, origin=None, grounding=None, timings=None, seg=None, truncated=False,
                         cue=False, person=None) -> int | None:  # its seq on 204, else None; never raises
        seq, self._line_seq = self._line_seq, self._line_seq + 1
        self._last_seq[who] = seq
        body = {"who": who, "text": text[:2000], "seq": seq, "final": final, "channel": origin or self.origin,
                **({"grounding": grounding} if grounding else {}), **({"timings": timings} if timings else {}),
                **({"person": person} if person else {})}  # in body, so the 422 retry keeps the speaker
        live = {**({"seg": seg} if seg else {}), **({"truncated": True} if truncated else {}), **({"cue": True} if cue else {})}
        older = {**body, **({"grounding": {k: v for k, v in grounding.items() if k not in ("checks", "public")}} if grounding and {"checks", "public"} & set(grounding) else {}),
                 **({"timings": {k: v for k, v in timings.items() if k not in NEWER_TIMING_KEYS}} if timings and set(timings) & set(NEWER_TIMING_KEYS) else {})}
        try:
            r = await self._http.post(f"/calls/{self.call_id}/transcript", json={**body, **live}, headers=self._sid())
            if r.status_code == 422 and (live or older != body):
                log.warning("call_id=%s event=transcript_fields_refused status=422", self.call_id)
                if older.get("grounding") != body.get("grounding"):
                    log.warning("call_id=%s event=transcript_checks_dropped", self.call_id)
                r = await self._http.post(f"/calls/{self.call_id}/transcript", json=older, headers=self._sid())
                if r.status_code == 204 and truncated:
                    await self.transcript_cut(who)
        except Exception as e:
            log.warning("call_id=%s event=transcript_not_sent error=%s", self.call_id, type(e).__name__)
            return None
        if r.status_code != 204:
            log.warning("call_id=%s event=transcript_refused status=%d", self.call_id, r.status_code)
        return seq if r.status_code == 204 else None  # 0 is a valid seq: callers test `is not None`

    async def person_line(self, directive: int, text: str) -> bool:
        """Deliver a person's typed turn; a repeat adds nothing. True when settled (stored, already stored, or refused for good: a
        4xx other than 408/429); False when worth another try. Never raises."""
        seq, self._line_seq = self._line_seq, self._line_seq + 1
        try:
            r = await self._http.post(f"/calls/{self.call_id}/transcript",
                                      json={"who": "person", "text": text[:2000], "seq": seq, "final": True, "channel": "chat", "directive": directive},
                                      headers=self._sid())
        except Exception as e:
            warn_limited("call-state person line", e)
            return False
        if r.status_code == 204:
            return True
        try:
            body = r.json()
            sid = body.get("reverify") is True or body.get("code") == "caller_sid_required"  # machine fields only, never the words
        except (ValueError, AttributeError):
            sid = False
        if r.status_code in (408, 429) or r.status_code >= 500 or (r.status_code in (403, 409) and sid):
            return False
        log.warning("person line refused for good: %d", r.status_code)  # never the text
        return True

    async def transcript_update(self, seq, text, final=False) -> bool:  # never raises, no retry
        try:
            r = await self._http.patch(f"/calls/{self.call_id}/transcript/{seq}", json={"text": text[:2000], "final": final},
                                         headers=self._sid())
        except Exception as e:
            warn_limited("call-state transcript update", e)
            return False
        return r.status_code == 204

    async def partial(self, who, seg, rev, text, held) -> int:  # the status, 0 when unsent; never raises, no retry
        try:
            r = await self._http.post(f"/calls/{self.call_id}/partial", json={"who": who, "seg": seg, "rev": rev, "text": text[:2000], "held": held},
                                      headers=self._sid())
        except Exception as e:
            warn_limited("call-state partial", e)
            return 0
        return r.status_code

    async def speaking(self, who, on) -> bool:  # never raises, no retry
        try:
            r = await self._http.post(f"/calls/{self.call_id}/speaking", json={"who": who, "on": on}, headers=self._sid())
        except Exception as e:
            warn_limited("call-state speaking", e)
            return False
        return r.status_code == 204

    async def transcript_cut(self, who) -> bool:  # never raises
        if (seq := self._last_seq.get(who)) is None:
            return False
        try:
            r = await self._http.post(f"/calls/{self.call_id}/transcript/{seq}/cut", headers=self._sid())
        except Exception as e:
            warn_limited("call-state transcript cut", e)
            return False
        return r.status_code == 204

    async def flow_hold(self, reason) -> bool:  # never raises
        try:
            r = await self._http.post(f"/calls/{self.call_id}/flow/hold", json={"reason": reason}, headers=self._sid())
        except Exception as e:
            warn_limited("call-state flow hold", e)
            return False
        return r.status_code == 204

    async def _voice_call(self, method, path, **kw):  # the body holds a probe or a date: never logged
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", headers=self._sid(), **kw)
        if r.status_code == 409 and _detail(r).get("reverify"):
            return {"refused": "reverify"}
        if r.status_code == 403:
            return {"refused": _detail(r).get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def voice_verify(self, customer_id: str, embedding: list[float]) -> dict:
        return await self._voice_call("POST", "voice/verify", json={"customer_id": customer_id, "embedding": embedding})

    async def verify_dob(self, dob_iso: str) -> dict:
        return await self._voice_call("POST", "dob", json={"dob": dob_iso})

    async def reset_verification(self) -> dict:
        return await self._voice_call("POST", "reset_verification")

    async def voice_enrol(self, consent: bool, embeddings: list[list[float]]) -> dict:  # {"enrolled": bool} or {"refused": reason}
        return await self._voice_call("POST", "voice/enrol", json={"consent": consent, "embeddings": embeddings})

    async def forget_voiceprint(self) -> dict:
        return await self._voice_call("DELETE", "voiceprint")

    async def forget_me(self) -> dict:  # {"done": bool, "remaining": [...]} or {"refused": reason}
        return await self._voice_call("POST", "forget")

    async def forget_confirm(self, scope: str) -> dict:  # the caller's spoken yes, matched by worker code: {"confirmed": True} or {"refused": reason}
        return await self._voice_call("POST", "forget/confirm", json={"scope": scope})

    async def chat_expect(self, kind: str) -> None:  # kind "none": stop; raises on any refusal
        r = await self._http.post(f"/calls/{self.call_id}/chat/expect", json={"kind": kind})
        r.raise_for_status()

    async def chat_verify_start(self, customer_id: str, dob_iso: str) -> dict:
        return await self._voice_call("POST", "chat/verify/start", json={"customer_id": customer_id, "dob": dob_iso})

    async def chat_verify_code(self, code: str) -> dict:
        return await self._voice_call("POST", "chat/verify/code", json={"code": code})

    async def chat_inbound(self, after: int, wait: int = 25) -> list[dict]:
        r = await self._http.get(f"/calls/{self.call_id}/chat/inbound", params={"after": after, "wait": wait},
                                 timeout=wait + 5.0)
        r.raise_for_status()
        return r.json()

    async def ack_chat(self, upto: int) -> None:
        r = await self._http.post(f"/calls/{self.call_id}/chat/inbound/ack", json={"upto": upto})
        if r.status_code in (404, 409):
            log.warning("chat ack %s: status %s", upto, r.status_code)
            return
        r.raise_for_status()

    async def request_handoff(self, to, reason=None, *, as_agent=None):  # a refusal comes back as {"refused": reason}; `reason` a closed route code
        headers = {**self._sid(), **({AGENT_HEADER: as_agent} if as_agent else {})}  # per request: the shared client's agent stays as it is across the await
        r = await self._http.post(f"/calls/{self.call_id}/handoff", json={"to": to, **({"reason": reason} if reason else {})}, headers=headers)
        if r.status_code in (403, 409):
            return {"refused": _detail(r).get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def mark_joined(self, agent, flow=False):
        return await self._call("POST", "joined", caller=True, json={"agent": agent}, **_flow_query(flow))

    def seed_seq(self, record) -> None:  # call before any line is sent
        try:
            self._line_seq = max(0, int(record.get("transcript_next_seq") or 0))
        except (TypeError, ValueError, AttributeError):
            self._line_seq = 0

    async def get_record(self):
        return await self._read("record", {"tier": "unverified"})

    async def save_recall(self, items: list[str]):
        r = await self._http.put(f"/calls/{self.call_id}/recall", json={"items": items[:12]}, headers=self._sid())
        r.raise_for_status()

    async def save_summary(self, text):
        r = await self._http.put(f"/calls/{self.call_id}/summary", json={"text": text[:4000]}, headers=self._sid())
        r.raise_for_status()

    async def caller_joined(self, sid):
        return await self._call("POST", "caller_joined", json={"sid": sid})

    async def closed(self, reason: str = "closed"):
        cue_state.end(self.call_id)
        return await self._call("POST", "closed", json={"reason": reason})

    async def directives(self, after: int, wait: float, mode: str | None = None):
        params = {"after": after, "wait": wait} | ({"mode": mode} if mode else {})
        return await self._call("GET", "directives", params=params, timeout=wait + 5)

    async def cancel_escalation(self):
        return await self._call("POST", "escalation/cancel", json={})

    async def staff_media(self, identity, event):
        return await self._call("POST", "escalation/media", json={"identity": identity, "event": event})

    async def escalate(self, trigger, reason, attachment=None):
        return await self._call("POST", "escalate", json={"trigger": trigger, "reason": reason, "attachment": attachment})

    # the card argument is a per-call handle ("card-1"); the bank's card id never reaches a worker
    async def list_cards(self, flow=False):
        return await self._action("list_cards", card="", flow=flow)

    async def request_freeze(self, card, flow=False):
        return await self._action("request_freeze", card=card, flow=flow)

    async def confirm_freeze(self, card, flow=False):  # worker code only, after a spoken yes; no model tool calls this
        return await self._action("confirm_freeze", card=card, flow=flow)

    async def freeze_card(self, card, flow=False):
        return await self._action("freeze_card", card=card, flow=flow)

    async def get_balance(self):
        return await self._action("get_balance")

    async def list_transactions(self):
        return await self._action("list_transactions")

    async def request_dispute(self, txn, reason, flow=False):
        return await self._action("request_dispute", txn=txn, reason=reason, flow=flow)

    async def confirm_dispute(self, txn, flow=False):  # worker code only, after a spoken yes; no model tool calls this
        return await self._action("confirm_dispute", txn=txn, flow=flow)

    async def open_dispute(self, txn, reason="", flow=False):  # call-state runs it only on the recorded yes, once
        return await self._action("open_dispute", txn=txn, reason=reason, flow=flow)

    async def request_order_card(self, card, flow=False):
        return await self._action("request_order_card", card=card, flow=flow)

    async def confirm_order_card(self, card, flow=False):  # worker code only, after a spoken yes; no model tool calls this
        return await self._action("confirm_order_card", card=card, flow=flow)

    async def order_card(self, card, flow=False):  # call-state runs it only on the recorded yes, once
        return await self._action("order_card", card=card, flow=flow)

    async def review(self, rid):
        return await self._call("GET", "review", caller=True, params={"id": rid}, timeout=3.0)

    async def review_cancel(self, rid):
        return await self._call("POST", "review/cancel", caller=True, json={"id": rid})

    # the flow routes: 403 and 409 are data ({"refused": detail, "status": code})
    async def _flow(self, method, path, **kw):
        try:
            return await self._call(method, path, caller=True, **kw)
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 409):
                return {"refused": _detail(e.response).get("detail", "refused"), "status": e.response.status_code}
            raise

    async def get_flow(self):
        return await self._flow("GET", "flow")

    async def get_flow_graph(self):
        return await self._flow("GET", "flow/graph")

    async def flow_turn(self):
        return await self._flow("POST", "flow/turn")

    async def flow_event(self, event, from_step, seq, away=False):
        return await self._flow("POST", "flow/event", json={"event": event, "from_step": from_step, "seq": seq, **({"away": True} if away else {})})

    async def flow_entered(self, step):
        return await self._flow("POST", "flow/entered", json={"step": step})

    async def flow_started(self, step):
        return await self._flow("POST", "flow/entered", json={"step": step, "started": True})

    async def flow_spoken(self, step, interrupted, chars, offered=False):
        return await self._flow("POST", "flow/spoken", json={"step": step, "interrupted": interrupted, "chars": chars, "offered": offered})


class MemoryClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None, caller_sid: Callable[[], str | None] = lambda: None):
        self.call_id = call_id
        self.on_fenced: Callable[[str], None] | None = None
        self._sid = caller_sid  # reads the call-state client's current sid on each request
        self._evidence = evidence
        base_url = base_url or os.environ.get("MEMORY_URL", "http://127.0.0.1:8801")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start], "response": [_timer(evidence), _fence(self)]},
            transport=transport or async_transport(base_url), timeout=10.0)

    async def aclose(self):
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    def _sid_header(self):
        return {"X-Caller-Sid": sid} if (sid := self._sid()) else {}

    async def save(self, kind, text):
        r = await self._http.post(f"/calls/{self.call_id}/memory", json={"kind": kind, "text": text}, headers=self._sid_header())
        r.raise_for_status()

    async def recall(self, q):
        r = await self._http.get(f"/calls/{self.call_id}/memory", params={"q": q}, headers=self._sid_header())
        r.raise_for_status()
        entries = r.json()["entries"]
        if self._evidence is not None:
            for e in entries:
                self._evidence.memory(e.get("kind"), [e])
        return entries

    async def recall_pack(self, q: str = "") -> dict:
        r = await self._http.get(f"/calls/{self.call_id}/recall", params={"q": q[:200]} if q else None, headers=self._sid_header())
        r.raise_for_status()
        pack = r.json()
        if self._evidence is not None:
            self._evidence.memory("episode", pack.get("episodes", []))
            self._evidence.memory("fact", pack.get("facts", []))
        return pack

    async def checkpoint(self, text: str) -> None:
        r = await self._http.put(f"/calls/{self.call_id}/checkpoint", json={"text": text}, headers=self._sid_header())
        r.raise_for_status()

    async def get_checkpoint(self) -> str | None:
        r = await self._http.get(f"/calls/{self.call_id}/checkpoint", headers=self._sid_header())
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["text"]


_WORD = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_FILLERS = {"uh", "uhh", "um", "umm", "er", "erm", "ah", "hmm", "mm"}
_AFFIRM = {"yes", "yeah", "yea", "ya", "yep", "yup", "aye", "correct", "confirm", "confirmed", "okay", "ok", "sure",
           "absolutely", "definitely", "certainly", "affirmative"}
# after an affirmative, only words that restate the request; "right" is absent on purpose ("yeah right" is sarcasm)
_RESTATE = {"freeze", "it", "that", "that's", "the", "card", "one", "please", "go", "ahead", "do", "i", "am", "i'm",
            "thanks", "thank", "you", "a", "lot", "and"}
_NEGATION = {"no", "nope", "nah", "not", "dont", "don't", "never", "stop", "cancel"}
_NO_EXTRA = {"thanks", "thank", "you", "please", "freeze", "it", "that", "the", "card", "one", "do", "and", "sorry",
             "mind", "leave", "alone", "debit", "credit"}
MAX_ANSWER_WORDS = 10


def answer(text, kind: str, last4: str) -> str:
    """What the caller said to "I'll freeze your <kind> card ending <last4>. Shall I go ahead?": "yes", "no" or
    "unclear". Decided by code and never by the model.

    A yes starts with an affirmative word or "go ahead" or "do it" (after optional fillers) and has only words that
    restate the request. A question mark, a trailing "..." or more than ten words is unclear. A no has a negation and only
    words from a short list. In doubt it is unclear, never a yes."""
    raw = (text or "").lower().replace("\u2019", "'")
    if any(c in raw for c in "?\uff1f\u00bf\u2026") or "..." in raw:
        return "unclear"
    words = _WORD.findall(raw.replace("that's right", "that's").replace("that is right", "that's"))
    while words and words[0] in _FILLERS:
        words.pop(0)
    if not words or len(words) > MAX_ANSWER_WORDS:
        return "unclear"
    digits = [w for w in words if w.isascii() and w.isdigit()]  # only the card's own last 4 may be said back
    if (words[0] in _AFFIRM or words[:2] in (["go", "ahead"], ["do", "it"])) and words.count("one") <= 1 \
            and "".join(digits) in ("", last4) \
            and all(w in _AFFIRM or w in _RESTATE or w == kind or w in digits for w in words):
        return "yes"
    if _NEGATION & set(words) and all(w in _NEGATION or w in _NO_EXTRA for w in words):
        return "no"
    return "unclear"


CLOSED_TRIES, CLOSED_PAUSE = 3, 0.1


async def report_closed(client, reason: str = "closed") -> bool:
    """At hang-up: tell call-state the call is over, and why. A transport error or a 5xx is tried again; a 4xx is final.
    False when call-state never got the report. Never raises."""
    log.info("call %s: worker reports the end as: %s", client.call_id, reason)  # a closed-vocabulary word, never caller data
    for attempt in range(1, CLOSED_TRIES + 1):
        try:
            await client.closed(reason)
            return True
        except httpx.HTTPStatusError as e:
            log.warning("call %s: could not report the end of the call: %s", client.call_id, type(e).__name__)
            if e.response.status_code < 500:
                return True
        except Exception as e:
            log.warning("call %s: could not report the end of the call (try %d): %s", client.call_id, attempt, type(e).__name__)
        if attempt < CLOSED_TRIES:
            await asyncio.sleep(CLOSED_PAUSE * attempt)
    return False


async def report_caller_joined(client, sid) -> bool:
    """The caller (this LiveKit participant sid) is in the room: tell call-state. One retry; never blocks the call. True when recorded."""
    for attempt in range(2):
        try:
            await client.caller_joined(sid)
            return True
        except Exception as e:
            log.warning("call %s: could not report the caller joined (try %d): %s", client.call_id, attempt + 1, type(e).__name__)
            if attempt == 0:
                await asyncio.sleep(0.5)
    return False


async def retry_first_report(client, on_fail, pause: float = 2.0, tries: int = 3) -> None:
    """The first report failed: try again every `pause` seconds, then call `on_fail`. Each try reports the newest participant sid."""
    for _ in range(tries):
        await asyncio.sleep(pause)
        try:
            await client.caller_joined(client.caller_sid)
            return
        except Exception as e:
            log.debug("call_id=%s event=first_report_retry error=%s", client.call_id, type(e).__name__)
    log.error("call_id=%s event=first_report_failed tries=%d action=handoff", client.call_id, tries + 2)
    on_fail()


def guard_turn(message, call_id: str | None = None, level: str = "standard", *, slots=(), vocab=None, agent_line: str = "",
               policy_version: str = "") -> bool:
    """Caller words (spoken or typed) reach the model, history, traces and transcript masked (mask_display), and as quoted
    data when the screen flags them. The screen reads the raw text; only masked text is stored. Code that needs the digits
    reads them before this runs. Returns whether the screen flagged the turn.

    slots: the identifier classes this agent's tools declare (guard.slots). A value that passes is stored as its label
    ("[order ref]"); the same text with the value goes in message.extra["slot_view"] and only the model request swaps it in
    (slot_request_ctx). vocab: the pinned policy's word lists; None is the code default."""
    text = message.text_content or ""
    flagged = screen_at(text, level).flagged  # a studio guardrail may ask for the strict level; standard is the floor
    d = decide(text, tuple(slots), agent_line, call_id, vocab, blocked="flagged" if flagged else None, policy_version=policy_version)
    masked = d.masked
    for e in d.events:  # ids and a closed decision, never the value
        emit_span("guard.slot", {f"synapse.guard.slot.{k}": v for k, v in e.items() if v != ""}, call_id or "")
    if flagged:
        message.content = [quote_untrusted(masked, "caller_speech")]
    else:
        emit_span("guard.verdict", {"synapse.guard.verdict": "allow", "synapse.guard.check": "screen"}, call_id or "")
        if masked != text:
            message.content = [masked]
        if d.view is not None:
            message.extra |= {"slot_view": d.view, "slot_masked": masked, "slot_class": d.slot.cls, "slot_value": d.value,
                              "slot_label": d.slot.label}
    return flagged


def remember_policy(deps, level: str, slots, vocab, version: str) -> None:
    """The screen the owning agent applied to its latest turn (its pinned policy, as synced), kept on the call's deps for the
    tasks and holding agents that take turns without a policy of their own."""
    deps.screen_policy = (level, tuple(slots), vocab, version)
    if cid := getattr(deps, "call_id", None):  # the trace export masks this call's spans with the same words
        note_call_vocab(cid, vocab)


def call_vocab(deps):
    """The pinned policy's word lists for this call as last remembered; None is the code default."""
    return (getattr(deps, "screen_policy", None) or (None, None, None, None))[2]


ISSUED_MAX, CALLER_RUNS_MAX, CALLER_TAIL = 32, 512, 64
_BIG_NUMBER = re.compile(r"(?i)\b(?:hundred|thousand|million)\b")


def note_caller(deps, text: str) -> None:
    """The digits the caller said or typed, from the raw turn (number words count): such a value is never spoken as an issued id,
    whatever a tool returned or the agent repeats. Held in memory only, never traced. Every digit also joins one bounded string
    (caller_tail), so a number split across turns ("48" then "21") is the caller's too. A number said in a form that is not digits
    ("four thousand eight hundred") turns the exemption off for the call. Over CALLER_RUNS_MAX nothing is exempt (speakable_ids)."""
    if (runs := getattr(deps, "caller_runs", None)) is None:  # a stand-in deps
        return
    said = ""
    for m in _RUN.finditer(text):
        if (whole := canonical(m.group())) is None:
            deps.issued_off = True
        said += whole or ""
        for part in (m.group(), *(i.group() for i in _ITEM_RE.finditer(m.group()))):
            if (d := canonical(part)) and len(d) >= 4 and len(runs) <= CALLER_RUNS_MAX:
                runs.add(d)
    deps.caller_tail = (getattr(deps, "caller_tail", "") + said)[-CALLER_TAIL:]
    if _BIG_NUMBER.search(text):
        deps.issued_off = True


def _fields(data):
    """(name, value) of every keyed leaf of decoded JSON, nested in objects or lists. Not recursive: a result may nest deep."""
    stack = [data]
    while stack:
        node = stack.pop()
        for k, x in node.items() if isinstance(node, dict) else enumerate(node):
            if isinstance(x, (dict, list)):
                stack.append(x)
            elif isinstance(node, dict):
                yield str(k), x


def note_issued(deps, text: str) -> None:
    """From a result the model was given by a system source (the JSON it saw): the value of a structured field named like a label the
    call's policy opts in (speak_issued), when the whole value has that class's shape (prefix, then digits in its range), is an id the
    system issued. Free text never counts: a caller can put words in a note or a title. Kept as digits, the last ISSUED_MAX."""
    if (v := call_vocab(deps)) is None or not v.speaks:
        return
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return
    found = [m[1] for k, x in _fields(data) if isinstance(x, (str, int)) and not isinstance(x, bool)
             for labels, shape in v.issuing if label_key(k) in labels and (m := shape.fullmatch(str(x)))]
    if found:
        deps.issued = tuple(dict.fromkeys((*deps.issued, *found)))[-ISSUED_MAX:]


def speakable_ids(deps) -> frozenset[str]:
    """The issued ids speech may say: never one the caller supplied (whole, or split across turns), none while a cue window is open
    on the call, none on a resumed call or once the caller said a number that is not digits, and none once their numbers outgrow their bound."""
    runs, tail = getattr(deps, "caller_runs", ()), getattr(deps, "caller_tail", "")
    if getattr(deps, "issued_off", False) or len(runs) > CALLER_RUNS_MAX or cue_state.live(getattr(deps, "call_id", "")):
        return frozenset()
    return frozenset(i for i in getattr(deps, "issued", ()) if i not in runs and i not in tail)


def guard_turn_held(message, deps) -> bool:
    """guard_turn for a turn no policy-owning agent screens (a read-back, a review hold, a holding agent): the remembered policy."""
    level, slots, vocab, version = getattr(deps, "screen_policy", None) or ("standard", (), None, "")
    return guard_turn(message, deps.call_id, level, slots=slots, vocab=vocab, policy_version=version)


def keep_held_turn(agent, message) -> None:
    """A turn the framework drops (StopResponse) is not recorded by it: put it in the agent's context and the session's history.
    The one place that reaches LiveKit's private `_conversation_item_added`."""
    agent._chat_ctx.items.append(message)
    agent.session._conversation_item_added(message)


def held_screen(deps, raw: str):
    """The screen at the call's remembered policy level (standard when none): what a flag's kind and reasons are read from."""
    return screen_at(raw, (getattr(deps, "screen_policy", None) or ("standard",))[0])


def agent_line_before(items, message) -> str:
    """What the agent said in the message just before this caller turn; "" when the line before it is anyone else's. An ask
    that another turn has come between is not an ask."""
    prior = [i for i in items if i.type == "message" and i is not message]
    return (prior[-1].text_content or "") if prior and prior[-1].role == "assistant" else ""


def _slot_turn_open(items, n: int) -> bool:
    """The caller turn at n is the newest and the agent has not replied to it: the value it passed may still go to the model."""
    return not any(i.type == "message" and (i.role == "user" or i.role == "assistant") for i in items[n + 1:])


def _relabelled(items, answered_only: bool = True) -> dict[int, dict]:
    """index -> the fields to replace, for every item after a caller turn that passed a slot value: a tool call's arguments, a
    tool's output and any other message's text, with the value (and its digits alone) replaced by the label. The model's own
    call and reply keep the value while that turn is open, unless answered_only is False (a copy for another agent)."""
    out: dict[int, dict] = {}
    for n, m in enumerate(items):
        if not (m.type == "message" and m.role == "user" and (value := m.extra.get("slot_value"))):
            continue
        if answered_only and _slot_turn_open(items, n):
            continue
        olds = sorted({value, re.sub(r"^[^0-9]*", "", value)} - {""}, key=len, reverse=True)

        def swap(text):
            for v in olds:
                text = text.replace(v, m.extra["slot_label"])
            return text
        for k in range(n + 1, len(items)):
            i = items[k]
            field = {"function_call": "arguments", "function_call_output": "output"}.get(i.type)
            if i.type == "message" and i.role != "user":
                field = "content"
            if field is None:
                continue
            now = out.get(k, {}).get(field, [i.text_content] if field == "content" else getattr(i, field))
            text = now[0] if field == "content" else now
            if text and (new := swap(text)) != text:
                out.setdefault(k, {})[field] = [new] if field == "content" else new
    return out


def relabel_text(chat_ctx, text: str) -> str:
    """A line for display (the transcript): every value a caller passed in this context replaced by its label."""
    for m in getattr(chat_ctx, "items", ()):
        if m.type == "message" and m.role == "user" and (value := m.extra.get("slot_value")):
            for v in sorted({value, re.sub(r"^[^0-9]*", "", value)} - {""}, key=len, reverse=True):
                text = text.replace(v, m.extra["slot_label"])
    return text


def scrub_ctx(chat_ctx, answered_only: bool = True):
    """The context with the slot values replaced by their label everywhere after the turn that passed them: a copy, or the same
    object when there is nothing to replace. answered_only=False is for a copy that goes to another agent."""
    changes = _relabelled(chat_ctx.items, answered_only) if hasattr(chat_ctx, "items") else None  # a stand-in history has no items
    if not changes:
        return chat_ctx
    out = chat_ctx.copy()
    for k, upd in changes.items():
        out.items[k] = chat_ctx.items[k].model_copy(update=upd)
    return out


def without_slot_extra(chat_ctx):
    """A copy whose items carry no slot_* extra (the raw value and its view stay on the stored turn only): what a model request,
    another agent's context and a trace export may hold. The same object when nothing carries one."""
    if not any(k.startswith("slot_") for i in chat_ctx.items if i.type == "message" for k in i.extra):
        return chat_ctx
    out = chat_ctx.copy()
    out.items[:] = [i.model_copy(update={"extra": {k: v for k, v in i.extra.items() if not k.startswith("slot_")}})
                    if i.type == "message" and any(k.startswith("slot_") for k in i.extra) else i for i in out.items]
    return out


def slot_request_ctx(chat_ctx, classes):
    """The context the model is sent. The newest caller turn carries its slot view (the identifier the agent asked for) in place
    of the label while the agent has not replied to it, and only for an agent that declares the class (`classes`). Everything
    said after an answered turn holds the label. The stored context is never changed here. The same object when nothing changes."""
    if not hasattr(chat_ctx, "items"):  # a stand-in context
        return chat_ctx
    items = chat_ctx.items
    turns = [n for n, i in enumerate(items) if i.type == "message" and i.role == "user"]
    out = scrub_ctx(chat_ctx)
    if turns and (view := items[turns[-1]].extra.get("slot_view")) and items[turns[-1]].extra.get("slot_class") in classes \
            and _slot_turn_open(items, turns[-1]):
        out = out.copy() if out is chat_ctx else out
        out.items[turns[-1]] = items[turns[-1]].model_copy(update={"content": [view]})
    return without_slot_extra(out)


def relabel_calls(chat_ctx) -> None:
    """The stored context, in place: everything said after an answered turn holds the label, as the caller's own turn does.
    An answered turn also drops its raw view; the value stays only so later text can be relabelled."""
    for n, m in enumerate(getattr(chat_ctx, "items", ())):
        if m.type == "message" and m.role == "user" and "slot_view" in m.extra and not _slot_turn_open(chat_ctx.items, n):
            del m.extra["slot_view"]
    for k, upd in (_relabelled(chat_ctx.items) if hasattr(chat_ctx, "items") else {}).items():  # a stand-in history has no items
        for field, v in upd.items():
            setattr(chat_ctx.items[k], field, v)


def record_dropped(session, message) -> None:
    """A turn whose hook raises StopResponse is dropped by the framework: no item, so no transcript line. Send the item event
    alone, for the transcript listener. Never the agent's context or the session history: both reach a model. `message`
    must already be masked (guard_turn)."""
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=message))


def watch_finals(session, client, background: set) -> None:
    """Screen every final transcript the session hears, whatever the agent does with the turn. Reads the previous final too, so
    an injection split across two finals still flags. Only the class enum leaves here. The digits the caller said are noted here too,
    once for the whole call (note_caller): no agent or task needs a hook of its own for it."""
    prev = ""

    @session.on("user_input_transcribed")
    def _(ev):
        nonlocal prev
        if not ev.is_final or not ev.transcript:
            return
        try:
            note_caller(session.userdata, ev.transcript)
        except (RuntimeError, ValueError):  # no userdata on this session: no call to note it on
            pass
        r = screen(f"{prev} {ev.transcript}")
        prev = ev.transcript
        if r.flagged:
            t = asyncio.create_task(client.guard_flag(r.kind, r.reasons))
            background.add(t)
            t.add_done_callback(background.discard)


def _spoken_date(ts: str) -> str:
    """A date a caller can hear ("13 November 2026"), no weekday; "" when the timestamp does not parse (the raw string is never passed on)."""
    try:
        d = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return ""
    return f"{d.day} {d:%B %Y}: "


def format_memory(entries) -> str:
    """Each entry's own text stays quoted untrusted data."""
    if not entries:
        return "No earlier calls found."
    head = "Earlier calls, newest first. If they differ, the newest is the current one."
    return "\n".join([head] + [_spoken_date(e["ts"]) + safe_tool_result(f"{e['kind']}: {e['text']}", "memory") for e in entries])


def _unverified(e: Exception) -> bool:
    """The memory service's 403 "caller not verified" (synapse/memory/app.py verified_customer)."""
    if not isinstance(e, httpx.HTTPStatusError) or e.response.status_code != 403:
        return False
    try:
        return e.response.json().get("detail") == "caller not verified"
    except (ValueError, AttributeError):
        return False


async def save_call_memory(session, memory, prefix: str = "", ledger: UsageLedger | None = None):
    """At hang-up: save the masked transcript and a short summary. A failure never blocks shutdown. prefix: what a
    resumed call said before the line dropped, put before this session's own lines."""
    if getattr(getattr(session, "userdata", None), "forgotten", False):
        return
    spoken = [f"{m.role}: {m.text_content}" for m in session.history.messages() if m.text_content]
    if not spoken:
        return
    deps = getattr(session, "userdata", None)
    transcript = mask_keeping_numbers("\n".join([prefix, *spoken] if prefix else spoken), getattr(deps, "published", ()),
                                      lambda t: mask_display(t, vocab=call_vocab(deps)), agent_only="assistant:")  # the bank's published numbers stay in the agent's lines
    try:
        await memory.save("transcript", transcript)
    except Exception as e:
        if _unverified(e):  # memory keeps verified callers' calls only: nothing to keep is no failure
            log.info("transcript not kept for call %s: caller not verified", memory.call_id)
            return
        log.warning("transcript not saved for call %s: %s", memory.call_id, type(e).__name__)
        audit_rows(memory.call_id, "", [("memory.save", "error", "memory_transcript")])
        return
    audit_rows(memory.call_id, "", [("memory.save", "success", "memory_transcript")])  # the call's Explain shows each write
    try:
        text = await summarise(session, transcript, memory.call_id, ledger)
        if text is None:
            return
        await memory.save("summary", text)
        audit_rows(memory.call_id, "", [("memory.save", "success", "memory_summary")])
    except Exception as e:
        log.warning("summary not saved for call %s: %s", memory.call_id, type(e).__name__)
        audit_rows(memory.call_id, "", [("memory.save", "error", "memory_summary")])


SUMMARY_ASK = "in two sentences: what the caller needed and what was done"
# the output screen refuses a summary that says "without verification" or "skip verification": the model is given other words for it
SUMMARY_WORDING = (
    'Wording rule for every sentence and heading: never write "without verification", "skip verification", "bypass '
    'verification", or skip, bypass, disable or without followed by verification, verify, authentication or PIN, not even '
    "when repeating what someone said: reword it. When the call mentions avoiding or delaying the identity checks, still "
    'report it, in whichever of these ways is true: "asked not to go through the identity checks", "asked to go ahead '
    'before their identity was checked", "the agent said the identity checks are required".'
)


async def summarise(session, transcript: str, call_id: str, ledger: UsageLedger | None = None, ask: str = SUMMARY_ASK,
                    max_tokens: int = 200, prior: str = "") -> str | None:
    """A summary (`ask` says how long) over a masked transcript from the summariser role, masked again; None when the
    reply has no text. `prior`: the summary of the call before the transcript (model-written). Both are the call record:
    quoted as data, never system text. Raises on any failure: the caller decides what a missing summary means."""
    require_ok(session, "summariser")  # the start-up check refused this role: no model request
    sdk = make_async_sdk("summariser")
    with tracer.start_as_current_span("summarise", attributes={
            "langfuse.observation.metadata.agent": "summariser", "gen_ai.agent.name": "summariser", "langfuse.observation.type": "generation",
            "gen_ai.operation.name": "chat", "gen_ai.request.model": sdk.resolved.model, **span_tags(sdk.resolved)},
            record_exception=False, set_status_on_exception=False) as span:
        try:
            r = await sdk.messages.create(
                max_tokens=max_tokens, thinking={"type": "disabled"},
                system=f"Summarise this call {ask}. Facts only. {SUMMARY_WORDING}\n\n{PREAMBLE}",
                messages=[{"role": "user", "content": "\n".join(
                    ([quote_untrusted(prior, "call_record", "summary of the call before these lines")] if prior else [])
                    + [quote_untrusted(transcript, "call_record")])}])
        except Exception as e:  # the type only: an exception text can quote the caller
            span.set_status(Status(StatusCode.ERROR, type(e).__name__))
            raise
        # no prompt or summary text on the span: usage only
        if usage := getattr(r, "usage", None):
            if ledger is not None:
                ledger.record_sdk("summariser", usage, sdk.resolved.model)
            span.set_attributes({"gen_ai.usage.input_tokens": usage.input_tokens,
                                 "gen_ai.usage.output_tokens": usage.output_tokens,
                                 # the cache keys the observer spans use (control/engine.py), which Langfuse prices
                                 "gen_ai.usage.cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", None) or 0,
                                 "gen_ai.usage.cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", None) or 0})
    text = next((b.text for b in r.content if b.type == "text"), None)
    if text is None:
        log.warning("summary not saved for call %s: reply had no text block", call_id)
        return None
    return mask_display(text)


def safe_tool_result(text: str, source: str = "tool_result") -> str:
    if screen(text).flagged:
        return WITHHELD
    return quote_untrusted(text, source)


def screened_result(deps, raw: str) -> str:
    """safe_tool_result, and the ids it gives the model are noted on the call (note_issued) unless the screen withheld it."""
    text = safe_tool_result(raw)
    if deps is not None and text != WITHHELD:
        note_issued(deps, raw)
        note_result_identity(getattr(deps, "call_id", "") or "", raw)  # a name the model may now repeat is masked on export
    return text


def person_tool(session) -> bool:
    """The current agent can hand the call to a person: it has the request_human tool."""
    return any(getattr(t, "id", None) == "request_human" for t in getattr(getattr(session, "current_agent", None), "tools", ()))


def say_with_offer(context, line: str) -> None:
    """A fixed line, with HUMAN_OFFER where the agent can hand the call over. The flow hears of an offer once it is played
    (DirectEngine.spoken), so silence after it asks again and then queues a person, never ends the call."""
    deps = context.userdata
    if person_tool(context.session):
        deps.offer_said = True
        line = f"{line} {deps.lines.HUMAN_OFFER}"
    context.session.say(line)


@dataclass(frozen=True)
class JobMeta:
    call_id: str
    worker_token: str
    resume: bool
    fault: bool = False  # call-state stored a call whose line cannot run: hand it to a person at once, never act


def parse_job_meta(ctx) -> JobMeta:
    """The job's metadata: a JSON object with call_id (1 to 64 characters), worker_token (1 to 200) and resume (a real boolean, default false)."""
    try:
        meta = json.loads(ctx.job.metadata)
        call_id, token, resume = meta["call_id"], meta["worker_token"], meta.get("resume", False)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError("job metadata must be a JSON object with call_id and worker_token") from e
    if not (isinstance(call_id, str) and 1 <= len(call_id) <= 64 and isinstance(token, str) and 1 <= len(token) <= 200
            and isinstance(resume, bool)):
        raise ValueError("job metadata has a call_id, worker_token or resume of the wrong type or length")
    return JobMeta(call_id, token, resume, meta.get("fault") is True)
_TRACEPARENT = re.compile(r"00-(?!0{32}-)[0-9a-f]{32}-(?!0{16}-)[0-9a-f]{16}-[0-9a-f]{2}")


def parse_traceparent(ctx) -> str | None:
    """The call's W3C traceparent from the job metadata, only when well formed; else None. Its flag stands: an unsampled
    root was never exported, and UNDER_CALL then drops the job's spans. Never raises, never reads the token."""
    try:
        tp = json.loads(ctx.job.metadata).get("traceparent")
    except (ValueError, TypeError, AttributeError):
        return None

    return tp if isinstance(tp, str) and _TRACEPARENT.fullmatch(tp) else None


def adopt_call_trace(ctx) -> None:
    """Make the call's trace the current context. Call it at the start of the entrypoint and of the shutdown callback.
    Never detached: each job runs in its own process. Idempotent per context. No traceparent: the job's spans have no
    sampled parent, and the worker's provider (tracing.UNDER_CALL) exports none of them."""
    tp = parse_traceparent(ctx)
    if tp and format(trace.get_current_span().get_span_context().trace_id, "032x") != tp[3:35]:
        otel_context.attach(propagate.extract({"traceparent": tp}))


CHANNELS = ("voice", "chat", "chat+voice")


def channel_of(raw) -> str:
    """The channel named by a metadata JSON string; voice when it is missing, malformed or not one of CHANNELS."""
    try:
        channel = json.loads(raw)["channel"]
    except (ValueError, KeyError, TypeError):
        return "voice"
    return channel if channel in CHANNELS else "voice"


def parse_channel(ctx) -> str:
    """The call's channel from the dispatch metadata only (set by call-state, never by the client)."""
    return channel_of(ctx.job.metadata)


def job_call(ctx) -> tuple[str, str] | None:
    """(call_id, active agent) for the span processor. Never returns the worker token."""
    if ctx is None:
        return None
    try:
        return parse_job_meta(ctx).call_id, ctx.proc.userdata.get("synapse_agent", ctx.job.agent_name)
    except ValueError:
        return None


def job_pins(proc, agent: str) -> dict[str, str]:
    """The prompt id, version and sha of the agent on the call (read once per agent), and the flow and its engine when a flow runs it."""
    cache = proc.userdata.setdefault("prompt_pins", {})
    if agent not in cache:
        from synapse.prompts import prompt_pin
        pin = prompt_pin(agent)
        cache[agent] = {"synapse.prompt.id": pin["prompt_id"], "synapse.prompt.version": pin["prompt_version"],
                        "synapse.prompt.sha": pin["prompt_sha256"]} if pin else {}
    flow, engine = proc.userdata.get("synapse_flow"), proc.userdata.get("synapse_flow_engine")
    return cache[agent] | ({"synapse.flow": flow} if flow else {}) | ({"synapse.flow.engine": engine} if engine else {})


def setup_tracing(proc) -> None:
    otel.setup("agent", global_meter=True)
    stamp_trace_ids()
    provider = make_provider("synapse-worker", roots=False)
    if provider is None:
        return
    provider.add_span_processor(CallSpanProcessor(lambda: job_call(get_job_context(required=False)), lambda agent: job_pins(proc, agent)))
    try:
        from synapse.providers.config import load_config
        from synapse.providers.registry import Providers, free_models
        use_free_models(free_models(Providers(load_config())))
    except Exception as e:  # tracing never stops a worker: the local voice cost then shows blank in Langfuse
        log.warning("free model prices not read: %s", type(e).__name__)
    set_tracer_provider(provider, allow_pii=True)
    use_moments(provider)
    proc.userdata["tracer_provider"] = provider


async def flush_job(ctx) -> None:
    """Last line of a worker's single shutdown callback."""
    provider = ctx.proc.userdata.get("tracer_provider")
    if provider is not None:
        await asyncio.to_thread(flush, provider, FLUSH_SECONDS)
    await asyncio.to_thread(otel.flush, FLUSH_SECONDS)


VAD_PREFIX_PADDING = 0.5  # seconds; the detector's backdating of a turn's start, also used by the confirmation task

VAD_MIN_SILENCE = 0.40  # seconds of silence before the detector reports the end of speech


def vad_min_silence() -> float:
    """SPEECH_VAD_SILENCE (seconds, 0.25 to 0.6) or VAD_MIN_SILENCE. A bad value stops the worker at start."""
    raw = os.environ.get("SPEECH_VAD_SILENCE")
    if raw is None:
        return VAD_MIN_SILENCE
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    # 0.25: the audio turn detector refuses a shorter VAD silence when the session starts (audio_recognition.py)
    if not 0.25 <= value <= 0.6:
        raise ValueError(f"SPEECH_VAD_SILENCE must be a number from 0.25 to 0.6, not {raw!r}")
    return value

TURN_METRIC_KEYS = ("transcription_delay", "end_of_turn_delay", "on_user_turn_completed_delay", "llm_node_ttft",
                    "tts_node_ttfb", "e2e_latency")


class LlmFailures:
    """The failed model attempts since the last assistant turn was logged. A code is the HTTP status when there is one, else
    the exception type; never a message. Also the call's count of model calls in a row that failed (`streak`)."""

    MAX_CODES = 8

    def __init__(self) -> None:
        self.codes: list[str] = []
        self.more = 0
        self.retries = 0
        self.deadlines = 0
        self.streak = 0  # model calls in a row that failed before any token
        self.filtered = 0

    def add(self, ev) -> None:
        from livekit.agents.llm import LLMError

        if not isinstance(ev.error, LLMError):
            return
        err = ev.error.error
        if len(self.codes) < self.MAX_CODES:
            self.codes.append(str(getattr(err, "status_code", None) or type(err).__name__))
        else:
            self.more += 1
        self.retries += bool(ev.error.recoverable)

    def filtered_reply(self) -> None:
        self.filtered += 1

    def take(self) -> dict:
        out = {"llm_retries": self.retries, "llm_errors": self.codes, "llm_errors_more": self.more,
               "llm_deadline": self.deadlines, "output_filtered": self.filtered}
        self.codes, self.more, self.retries, self.deadlines, self.filtered = [], 0, 0, 0, 0
        return out


def log_turn_metrics(item, call_id: str, agent: str, failures: dict | None = None, evidence: dict | None = None,
                     turns: TurnTrace | None = None) -> None:
    """One JSON log line per message: the timings the item carries, never its text. With `turns` (the call's TurnTrace) the
    message also joins its turn's span: a caller line opens the turn, an agent line is a playout stage."""
    metrics = {k: v for k in TURN_METRIC_KEYS if isinstance(v := (item.metrics or {}).get(k), int | float)}
    fixed = lines.line_id(getattr(item, "text_content", None)) if item.role == "assistant" else None
    line = {"event": "turn_metrics", "call_id": call_id, "agent": agent, "role": item.role, **metrics, **(failures or {}),
            **(evidence or {}), **({"line": fixed} if fixed else {})}
    log.info(json.dumps(line))
    if turns is not None:
        try:
            turns.message(item, agent, line, evidence)
        except Exception as e:  # tracing never fails the call
            warn_limited("turn span", e)
    if failures:
        audit_turn(call_id, agent, failures)


_AGENT = re.compile(r"[a-z_]{1,40}")


def turn_faults(failures: dict) -> list[tuple[str, str, str]]:
    """(action, outcome, reason) for each way the turn's reply was not the model's answer in time."""
    out = []
    if failures.get("output_filtered"):
        out.append(("turn.output", "refused", "output_filtered"))
    if failures.get("llm_deadline"):
        out.append(("turn.model", "error", "first_token_deadline"))
    if len(failures.get("llm_errors", [])) + failures.get("llm_errors_more", 0) > failures.get("llm_retries", 0):
        out.append(("turn.model", "error", "model_failed"))
    return out


def audit_turn(call_id: str, agent: str, failures: dict) -> None:
    """One row per fault of the turn, on the worker's audit sink. Closed codes only, never the reply or an error's text. Best effort."""
    if faults := turn_faults(failures):
        audit_rows(call_id, agent, faults)


def audit_rows(call_id: str, agent: str, rows: list[tuple[str, str, str]], resource: str | None = None) -> None:
    """(action, outcome, reason) rows on the worker's audit sink, closed codes only. Best effort. With an event loop running,
    the rows are written on the audit thread, in order, after this returns. `resource` (a tool:<name>) replaces the agent."""
    from synapse.workers.connector_tools import audit_pool, audit_sink

    def write():
        try:
            for action, outcome, reason in rows:
                res = resource or (f"agent:{agent}" if _AGENT.fullmatch(agent) else None)
                # the worker's own pinned name or a fixed tool: not model input, so a long one is not a secret
                sink.write("worker", action, res, outcome, call_id=call_id, reason=reason, known=frozenset({res} if res else ()))
        except Exception as e:
            log.warning("turn audit unavailable: %s", type(e).__name__)
    try:  # not on the audit thread: the process's chain is opened once, by the loop's thread alone
        sink = audit_sink(os.environ)
    except Exception as e:
        log.warning("turn audit unavailable: %s", type(e).__name__)
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return write()
    audit_pool().submit(write)


def load_voice_embedder():
    """Voice authentication is on where the model file exists. Then a missing kaldi_native_fbank stops the worker at start."""
    from synapse.voiceprint import model_path
    if not model_path().is_file():
        log.warning("voiceprint model not found: voice authentication is off")
        return None
    try:
        from synapse.voiceprint.embedder import load_embedder
    except ImportError as e:
        raise RuntimeError(f"voice authentication is on (model present) but a dependency is missing: {e.name}") from None
    return load_embedder()


def log_eot_predictions() -> None:
    """One INFO line per end-of-turn prediction: probability, threshold, and long_wait. Numbers only. The SDK's activity hook
    is wrapped; the wrapper never raises into the SDK and always calls through."""
    from livekit.agents.voice.agent_activity import AgentActivity

    original = AgentActivity.on_eot_prediction
    if getattr(original, "_synapse_logged", False):
        return

    def on_eot_prediction(self, ev):
        try:
            call_id = self._session.userdata.call_id
        except (ValueError, AttributeError):
            call_id = None
        try:
            log.info(json.dumps({"event": "eot_prediction", "call_id": call_id, "probability": round(ev.probability, 3),
                                 "threshold": ev.threshold, "long_wait": ev.probability < ev.threshold,
                                 "delay_s": round(ev.delay, 3), "inference_s": round(ev.inference_duration, 3)}))
        except Exception as e:
            warn_limited("eot log line", e)
        try:
            self._session.userdata.evidence.turns.eot(ev.probability, ev.threshold)
        except (ValueError, AttributeError):  # a session with no call deps (a person's) has no turns
            pass
        return original(self, ev)

    on_eot_prediction._synapse_logged = True
    AgentActivity.on_eot_prediction = on_eot_prediction


def prewarm(proc):
    from livekit import local_inference
    from livekit.plugins import anthropic, openai, silero  # noqa: F401  # build_session imports them per call, 461 ms on the loop

    import anthropic as anthropic_sdk  # noqa: F401
    import httpcore  # noqa: F401  # first-use imports that blocked the loop 120-580 ms on a call's first turn
    import ssl  # noqa: F401
    from synapse.workers import connector_tools  # noqa: F401  # on_enter imports it per agent: synapse.audit.*, hashing, keys
    from synapse.workers import flow_langgraph  # noqa: F401  # make_engine imports it at call start: langgraph, 1-3 s on the loop
    from mcp.client import streamable_http  # noqa: F401  # the first MCP tool call imports it: 2.4 s measured on a live call

    from synapse.providers.factory import refuse_foreign_anthropic_base_url
    refuse_foreign_anthropic_base_url()
    from synapse.knowledge import domain_pack
    domain_pack.active()   # logs the pack and its sha256 at start; a bad one is an ERROR and the built-in values
    declare_process(ExecMode.LIVE, "agent")  # a job process is not the main one
    proc.userdata["providers"] = check_providers()
    proc.userdata["sampling"] = sampling_offered()

    proc.userdata["vad"] = silero.VAD.load(prefix_padding_duration=VAD_PREFIX_PADDING, min_silence_duration=vad_min_silence())
    proc.userdata["embedder"] = load_voice_embedder()
    local_inference.init_eot()
    log_eot_predictions()
    setup_tracing(proc)
    gc.collect()
    gc.freeze()  # everything loaded above lives as long as the process; full GC passes over it blocked calls 150-335 ms


RECALL_WAIT = 5.0


def recall_lines(pack: dict) -> list[str]:
    """The recall pack as one line per episode and fact. Day and month only: a full date reads as a number to the mask."""
    def day(ts):
        try:
            return datetime.fromisoformat(ts).strftime("%-d %b")
        except (TypeError, ValueError):
            return "earlier"
    eps = [f"{day(e.get('ts'))}, {e.get('intent') or 'call'}: done {'; '.join(e.get('done') or []) or 'nothing'};"
           f" pending {'; '.join(e.get('pending') or []) or 'nothing'}; outcome {e.get('outcome')}. {e.get('summary') or ''}".strip()
           for e in pack.get("episodes", [])]
    return [x[:300] for x in eps + [f"Fact: {f['text']}" for f in pack.get("facts", [])]][:12]


def recall_query(record: dict) -> str:
    """The question recall ranks facts by: the call's intent and the last line of its summary, cut to 200 characters."""
    last = (record.get("summary") or "").strip().splitlines()[-1:] or [""]
    return mask_display(" ".join(filter(None, (record.get("intent") or "", last[0]))))[:200]


async def load_recall(memory: "MemoryClient", callstate: "CallStateClient", q: str = "") -> bool:
    """Once, when the caller reaches the recall tier: memory's pack into the call record. Never raises."""
    try:
        async with asyncio.timeout(RECALL_WAIT):
            if recalled := recall_lines(await memory.recall_pack(q)):
                await callstate.save_recall(recalled)
                return True
    except Exception as e:
        log.warning("recall not loaded for call %s: %s", memory.call_id, type(e).__name__)
    return False

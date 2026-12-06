"""Shared worker plumbing: call-state client, guarded tool results, session wiring."""
import asyncio
import json
import logging
import math
import os
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

import httpx
from livekit.agents import ConversationItemAddedEvent, get_job_context
from livekit.agents.telemetry import set_tracer_provider, tracer
from opentelemetry import context as otel_context
from opentelemetry import propagate, trace
from opentelemetry.trace import Status, StatusCode

from synapse.guard import cue_state, mask_display, quote_untrusted, screen
from synapse.errlog import warn_limited
from synapse.evals.client import MODEL
from synapse.tracing import emit_span
from synapse.usage import UsageLedger
from synapse.tls.clients import agent_transport, select_agent
from synapse.providers.factory import make_async_sdk
from synapse.providers.registry import span_tags
from synapse import otel
from synapse.tracing import AGENT_HEADER, CallSpanProcessor, flush, inject_headers, make_provider, use_moments
from synapse.workers import lines
from synapse.knowledge.settings import sampling_offered
from synapse.workers.providers_wiring import check_providers, require_ok

log = logging.getLogger(__name__)
# httpx logs every request's full URL at INFO, and memory recall puts caller keywords in the query string
# the SDKs' own loggers log the request (the speech) and a redirect's Location at DEBUG
for _name in ("httpx", "httpcore", "httpx2", "httpcore2", "anthropic", "openai"):
    logging.getLogger(_name).setLevel(logging.WARNING)

def _mask_value(v):
    if isinstance(v, dict):
        return {k: _mask_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_mask_value(x) for x in v]
    if v is None or isinstance(v, (bool, int, float)):
        return v
    return mask_display(v if isinstance(v, str) else str(v))  # the JSON encoder would str() it anyway


class MaskPiiExtras(logging.Filter):
    """livekit logs raw caller text as `lk.pii.*` extras (WARNING: lk.pii.user_input); mask each with the house masker
    before any handler formats it. Never raises and never drops a record."""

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
    """Attach to the loggers livekit logs through (a logger's filter runs only for records logged on it, and `start` adds its
    root handler later, so the logger is the stable point) and to any root handler already present. Idempotent."""
    for name in ("livekit.agents", "dtmf-inputs"):
        lg = logging.getLogger(name)
        if _PII_FILTER not in lg.filters:
            lg.addFilter(_PII_FILTER)
    for h in logging.getLogger().handlers:
        if _PII_FILTER not in h.filters:
            h.addFilter(_PII_FILTER)


install_pii_filter()  # at import: the job processes import this module too, and they log the caller's turns

FLUSH_SECONDS = 2.0  # the trace flush at the end of a job


def once(fn: Callable[[], Awaitable[None]]) -> Callable[[], asyncio.Future]:
    """Start fn() as a task on the first call; every call returns that same task, so awaiting it waits for the one run."""
    task = None

    def start() -> asyncio.Future:
        nonlocal task
        if task is None:
            task = asyncio.ensure_future(fn())
        return task
    return start


WITHHELD = "[content withheld: flagged as possible instructions]"


async def _trace_headers(request: httpx.Request) -> None:
    inject_headers(request.headers)  # service spans nest under the worker's current span


_SERVICE_ROUTE = re.compile(r"[a-z_]{1,32}")
_MEMORY_KIND = re.compile(r"[a-z_]{1,20}")  # the memory service's entry kinds (summary, transcript, checkpoint) and "fact"


class TurnEvidence:
    """Timings for the per-turn metrics line, collected since the last assistant line was logged, as the model
    failures are. Seconds and counts only, keyed by the names of our own tools and routes: never a word of the call.

    The library's own metrics events give each model request's time to first output (a tool-call request counts: the
    turn-level `llm_node_ttft` is absent for those), each speech synthesis's time to first audio and each
    transcription request's duration. The worker times its own tool bodies and its calls to call-state and memory (to
    the response headers, the bodies are small), and the time from the end of the caller's turn to the first audio
    frame handed to the room."""

    MAX = 8  # entries kept per list; a longer turn is counted in `*_more`

    def __init__(self) -> None:
        self.ledger = UsageLedger()  # the call's tokens and cost, never reset; the worker logs it once at shutdown
        self.model = MODEL
        self.fillers: set[str] = set()  # item ids whose generated text was a filler: a cut one holds only its played start
        self.reset()

    def answers(self, item) -> bool:
        """An assistant line that answers the turn. A filler only fills the wait: the turn's timings stay for the answer."""
        return (item.type == "message" and item.role == "assistant" and item.text_content not in lines.FILLERS
                and getattr(item, "id", None) not in self.fillers)

    def reset(self) -> None:
        self.model_ttft: list[float] = []  # -1.0: the request produced no output
        self.model_cancelled = 0
        self.model_tokens = [0, 0, 0]  # uncached input, cache read, cache creation: what the turn's requests sent
        self.cost: float | None = 0.0  # the voice model's cost of the turn's requests in USD; None: one was unpriced
        self.tts_ttfb: list[float] = []
        self.stt_seconds: list[float] = []
        self.tools: dict[str, list[float]] = {}
        self.calls: dict[str, list[float]] = {}
        self.more = 0
        self.turn_ended_at: float | None = None
        self.end_of_turn: float | None = None  # the library's end_of_turn_delay: end of speech to the turn decision
        self.memory_ids: list[str] = []  # "<kind>:<id>" of the memory items fetched this turn: opaque ids, never their text

    def attach(self, session) -> None:
        """Listen to the library's per-request metrics of the session's model, voice and transcription."""
        for name in ("llm", "stt", "tts"):
            part = getattr(session, name, None)
            if name == "llm" and part is not None:
                self.model = getattr(part, "model", MODEL)
            if part is not None and hasattr(part, "on"):
                part.on("metrics_collected", self._metric)

    def _metric(self, ev) -> None:
        kind = getattr(ev, "type", "")
        if kind == "llm_metrics":
            self.model_cancelled += bool(ev.cancelled)
            if hasattr(ev, "prompt_tokens"):
                before = self._cost()
                self.ledger.record_llm_metrics("voice", ev, self.model)
                cr, cc = max(0, ev.prompt_cached_tokens or 0), max(0, ev.cache_creation_tokens or 0)
                for i, n in enumerate((max(0, (ev.prompt_tokens or 0) - cr - cc), cr, cc)):
                    self.model_tokens[i] += n
                if before is not None and (now := self._cost()) is not None:  # an unpriced model emits no cost: unpriced is not free
                    emit_span("turn.cost", {"synapse.cost.turn_usd": now - before, "synapse.cost.call_usd": now})
                    self.cost = None if self.cost is None else self.cost + now - before
                else:
                    self.cost = None  # one unpriced request leaves the turn unpriced
            self._add(self.model_ttft, ev.ttft)
        elif kind == "tts_metrics":
            self._add(self.tts_ttfb, ev.ttfb)
        elif kind == "stt_metrics":
            self._add(self.stt_seconds, ev.duration)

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

    def tool(self, name: str, seconds: float) -> None:
        self._add(self.tools.setdefault(name, []), seconds)

    def call(self, route: str, seconds: float) -> None:
        self._add(self.calls.setdefault(route if _SERVICE_ROUTE.fullmatch(route) else "other", []), seconds)

    def memory(self, kind: str | None, items: list[dict]) -> None:
        """The ids of the memory items a fetch returned; an item without an id (an older memory service) is skipped.
        Each kind has its own id space, so the kind goes with the id."""
        kind = kind if _MEMORY_KIND.fullmatch(kind or "") else "other"
        ids = [f"{kind}:{i}"[:80] for x in items if (i := x.get("id")) is not None]
        self.memory_ids += ids[:self.MAX - len(self.memory_ids)]

    def turn_ended(self, message=None) -> None:
        """The caller's turn was accepted: the first audio of its answer is timed from here. `message` is the turn's
        own: the library put its end-of-turn delay on it before the hook ran (a typed turn has none)."""
        self.turn_ended_at = time.time()
        delay = (getattr(message, "metrics", None) or {}).get("end_of_turn_delay")
        self.end_of_turn = round(float(delay), 3) if isinstance(delay, int | float) else None

    def take(self, item) -> dict:
        """What the assistant line `item` follows, then start again. `first_audio_s` is on the first line spoken after
        a turn only (the library's `started_speaking_at` is the moment the first frame was handed to the room)."""
        started = (getattr(item, "metrics", None) or {}).get("started_speaking_at")
        out = {"model_requests": len(self.model_ttft) + self.more, "model_ttft": self.model_ttft,
               "model_cancelled": self.model_cancelled, "input_tokens": self.model_tokens[0],
               "cache_read_tokens": self.model_tokens[1], "cache_creation_tokens": self.model_tokens[2], "tts_ttfb_s": self.tts_ttfb, "stt_s": self.stt_seconds,
               "tool_s": self.tools, "call_s": self.calls, "memory_ids": self.memory_ids}
        if isinstance(started, int | float) and self.turn_ended_at is not None:
            out["first_audio_s"] = round(started - self.turn_ended_at, 3)
        if self.end_of_turn is not None:
            out["end_of_turn_s"] = self.end_of_turn
        if self.cost is not None and out["model_requests"]:
            out["cost_usd"] = round(self.cost, 6)
        self.reset()
        return out


TIMING_MAX_S = 86400.0  # call-state's bound on one timing; a value past it, or not finite, is left out
TOKENS_MAX = 10_000_000  # call-state's bound on one turn's token count
COST_MAX_USD = 1000.0  # call-state's bound on one turn's cost
TOKEN_KEYS = ("input_tokens", "cache_read_tokens", "cache_creation_tokens")  # input is the uncached part (TurnEvidence)


def _seconds(v) -> bool:
    return isinstance(v, int | float) and math.isfinite(v) and 0 <= v <= TIMING_MAX_S


def turn_timings(evidence: dict) -> dict:
    """The transcript post's share of a turn's evidence (TurnEvidence.take): the speech-to-text, model first-token and
    speech first-byte split, the end-of-turn delay, the gap from the turn decision to the first audio, and the turn's
    input tokens (uncached, read from the cache, written to it) and the voice model's cost of it when it made a model
    request. Numbers only. Total: any
    value call-state would refuse (a no-output -1.0, a negative, NaN, past the bound) is left out, so a timing can never
    cost the line its post."""
    def kept(key: str) -> list[float]:
        return [v for v in evidence.get(key, []) if _seconds(v)][:TurnEvidence.MAX]
    out = {"stt_s": kept("stt_s"), "llm_ttft_s": kept("model_ttft"), "tts_ttfb_s": kept("tts_ttfb_s")}
    for key in ("first_audio_s", "end_of_turn_s"):
        if _seconds(gap := evidence.get(key)):
            out[key] = gap
    if evidence.get("model_requests"):
        out.update({k: v for k in TOKEN_KEYS if type(v := evidence.get(k)) is int and 0 <= v <= TOKENS_MAX})
        if isinstance(cost := evidence.get("cost_usd"), float) and math.isfinite(cost) and 0 <= cost <= COST_MAX_USD:
            out["cost_usd"] = cost
    return out


async def _timer_start(request: httpx.Request) -> None:
    request.extensions["synapse_started"] = time.perf_counter()


def _timer(evidence: TurnEvidence | None):
    """A response hook: the time from sending the request to its response headers, under the route's last path part
    (`record`, `handoff`, `list_cards`, `memory`): never the call id, the query or a body."""
    async def done(response: httpx.Response) -> None:
        started = response.request.extensions.get("synapse_started")
        route = response.request.url.path.rsplit("/", 1)[-1]
        if evidence is not None and started is not None and route not in ("partial", "speaking"):  # live view sends: not the turn's work
            evidence.call(route, time.perf_counter() - started)
    return done


def _fence(owner):
    """A response hook: a 403 "bad token" means this worker's token was replaced, so it calls owner.on_fenced (given the client's class name). Policy
    refusals are also 403, with other details, and are left alone."""
    async def check(response: httpx.Response) -> None:
        if response.status_code == 403 and owner.on_fenced is not None:
            await response.aread()
            try:
                bad = response.json().get("detail") == "bad token"
            except (ValueError, AttributeError):  # not our service's JSON body
                bad = False
            if bad:
                owner.on_fenced(type(owner).__name__)
    return check


def _flow_query(flow: bool) -> dict:
    """The request keywords that ask call-state to add the new flow position to its answer; none when off."""
    return {"params": {"flow": "true"}} if flow else {}


REREPORT_EVERY = 2.0  # seconds between the reports a refused read may start


class CallStateClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None):
        self.call_id = call_id
        self.on_fenced: Callable[[], None] | None = None  # set by the entrypoint: the token was replaced, leave
        self.caller_sid: str | None = None  # the caller's current participant sid, set by agent.py; sent on worker requests
        self.guard_unsent = False  # a flagged turn whose report to call-state failed
        self.refusals = 0  # tools refused here because the call is locked: the count goes up as the report's turn
        self._posting: dict[str, asyncio.Future] = {}
        self._reports: set[asyncio.Future] = set()  # refusal reports in flight: the loop keeps only a weak reference to a task
        self.flagged: set[str] = set()  # the kinds call-state has recorded for this call (guard_flag posts each once)
        self._rereport: asyncio.Future | None = None
        self._rereport_at = -REREPORT_EVERY
        self._last_seq: dict[str, int] = {}  # who -> seq of the last line sent for them, for transcript_cut
        self.origin = "voice"  # "chat" | "voice": agent lines' origin, set by agent.py and by the chat reader at a typed turn
        self.typed_ids: set[str] = set()  # ids of typed turns fed and not yet recorded; any other caller turn is audio
        self._line_seq = 0  # next transcript seq; taken before each send, so a lost reply never makes the next line a repeat
        base_url = base_url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start], "response": [_timer(evidence), _fence(self)]},
            transport=transport or agent_transport(base_url, agent),
            timeout=5.0,
        )

    async def aclose(self):
        if self._rereport:
            self._rereport.cancel()
        await self._http.aclose()

    def set_agent(self, label: str) -> None:  # the active agent, for the X-Synapse-Agent header of later requests
        self._http.headers[AGENT_HEADER] = label
        select_agent(self._http._transport, label)

    def _sid(self):  # the participant check: call-state compares it with the sid it holds
        return {"X-Caller-Sid": self.caller_sid} if self.caller_sid else {}

    async def _call(self, method, path, *, caller=False, **kw):
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", headers=self._sid() if caller else None, **kw)
        r.raise_for_status()
        return r.json()

    def _report_again(self) -> None:
        """Reads never change call-state, so a lost takeover report is made up here: one background report of our own sid,
        none while one is running and none within REREPORT_EVERY seconds of the last."""
        now = time.monotonic()
        if not self.caller_sid or (self._rereport and not self._rereport.done()) or now - self._rereport_at < REREPORT_EVERY:
            return
        self._rereport_at = now
        self._rereport = asyncio.ensure_future(report_caller_joined(self, self.caller_sid))

    async def _read(self, path, unverified):
        """A read with a sid call-state does not hold is refused and changes nothing there: to this worker the caller is unverified."""
        try:
            return await self._call("GET", path, caller=True)
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 403 and e.response.json().get("detail") == "caller sid mismatch":
                self._report_again()
                return unverified
            raise

    async def _action(self, name, *, flow=False, **body):
        if self.guard_unsent and not await self.guard_flag():  # a flag not yet recorded: refuse here, retry the post
            await self.refused_locked()
            return {"refused": "call locked"}
        r = await self._http.post(f"/calls/{self.call_id}/action/{name}", json=body, headers=self._sid(), **_flow_query(flow))
        if r.status_code == 409 and r.json().get("reverify"):  # a new participant: the caller is unverified now
            return {"refused": "state is unverified"}
        if r.status_code == 403:  # policy refusal: data for the model, not an error
            return {"refused": r.json().get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def refused_locked(self, code: str = "call_locked") -> None:
        """Report a refusal this worker made on its own (no call-state action ran) so it gets an audit row; best effort.
        `code`: one of call-state's WORKER_REFUSALS (call_locked, step_refused, verify_first)."""
        self.refusals += 1
        try:
            await self._http.post(f"/calls/{self.call_id}/guard_flag", headers=self._sid(), json={"refused": code, "turn": self.refusals})
        except Exception:
            log.error("call_id=%s event=refusal_report_failed", self.call_id)

    def refused_soon(self, code: str) -> None:
        """refused_locked in the background, so the report never holds the turn. No ordering is lost: call-state stamps the
        row itself and nothing waits on it."""
        t = asyncio.ensure_future(self.refused_locked(code))
        self._reports.add(t)
        t.add_done_callback(self._reports.discard)

    async def guard_flag(self, kind: str = "other", rules: Sequence[str] = ()) -> bool:
        """Tell call-state a caller turn was flagged; the lock lives there. True when it is recorded. A failure leaves
        `guard_unsent`, which makes every tool of this process refuse until a later post lands: fail closed. One post per
        kind per call: a turn reaches the guard by several paths (the session's final transcript, the agent's hook), so
        a kind already recorded, or being posted now, is not posted again (call-state keeps one lock and one escalation
        per call anyway)."""
        if kind in self.flagged and not self.guard_unsent:
            return True
        self.guard_unsent = True
        if (t := self._posting.get(kind)) is None:
            t = self._posting[kind] = asyncio.ensure_future(self._post_flag(kind, rules))
            t.add_done_callback(lambda _: self._posting.pop(kind, None))
        return await asyncio.shield(t)

    async def _post_flag(self, kind: str, rules: Sequence[str] = ()) -> bool:
        try:  # the rule ids are a closed list (synapse.guard.RULE_IDS), never text
            r = await self._http.post(f"/calls/{self.call_id}/guard_flag", headers=self._sid(),
                                      json={"kind": kind, **({"rules": sorted(rules)} if rules else {})})
            ended = r.status_code == 409 and r.json().get("detail") == "call ended"  # nothing left to lock
            self.guard_unsent = not (r.status_code in (202, 204) or ended)  # any other 409 (reverify, not joined) is not recorded
            if r.status_code == 204 or ended:  # 202: locked, but the escalation did not queue: a later flag of this kind retries it
                self.flagged.add(kind)
        except Exception:
            log.error("call_id=%s event=guard_flag_failed", self.call_id)
        return not self.guard_unsent

    async def connector_call(self, tool: str, need: str, req: str):
        """Ask call-state to allow one connector tool call (tier policy, per-call cap): {"ok": True} or {"refused": reason}.
        `req`: this logical call's id (32 hex), which its report repeats."""
        return await self._action("connector_call", tool=tool, need=need, req=req)

    async def connector_result(self, tool: str, outcome: str, req: str) -> None:
        """Report one allowed connector fetch to call-state's breaker: "ok", "unavailable" for a transient fault, or "cancelled" (never counted). A direct
        post with no caller sid, never through _action: an unsent guard flag or a new participant must not turn a report into a
        refusal. Short, and never raises: a lost report only undercounts."""
        try:
            r = await self._http.post(f"/calls/{self.call_id}/action/connector_result", json={"tool": tool, "outcome": outcome, "req": req},
                                      timeout=2.0)
            if r.status_code != 200:
                log.warning("call_id=%s event=connector_result_refused status=%s", self.call_id, r.status_code)
        except Exception as e:
            log.warning("call_id=%s event=connector_result_failed error=%s", self.call_id, type(e).__name__)

    async def get_state(self):
        try:
            return await self._read("state", {"state": "unverified"})
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 409 or not e.response.json().get("reverify"):
                raise
            return await self._read("state", {"state": "unverified"})  # call-state dropped the verification on this request: the state now says so

    async def transcript(self, who, text, final=True, origin=None, grounding=None, timings=None, seg=None, truncated=False,
                         cue=False) -> int | None:  # one line for the live view: its seq on 204, else None; never raises
        seq, self._line_seq = self._line_seq, self._line_seq + 1  # a failed send leaves a gap, which the server accepts
        self._last_seq[who] = seq
        body = {"who": who, "text": text[:2000], "seq": seq, "final": final, "channel": origin or self.origin,
                **({"grounding": grounding} if grounding else {}), **({"timings": timings} if timings else {})}
        live = {**({"seg": seg} if seg else {}), **({"truncated": True} if truncated else {}), **({"cue": True} if cue else {})}
        older = {**body, **({"grounding": {k: v for k, v in grounding.items() if k != "checks"}} if grounding and "checks" in grounding else {}),
                 **({"timings": {k: v for k, v in timings.items() if k != "cost_usd"}} if timings and "cost_usd" in timings else {})}
        try:  # with seg and truncated, the line, its cut and its partial's end are one write
            r = await self._http.post(f"/calls/{self.call_id}/transcript", json={**body, **live}, headers=self._sid())
            if r.status_code == 422 and (live or older != body):  # a call-state from before these fields (a rolling deploy): the line without them
                log.warning("call_id=%s event=transcript_fields_refused status=422", self.call_id)
                if older.get("grounding") != body.get("grounding"):  # the reply's check verdicts are lost for this line (an older call-state)
                    log.warning("call_id=%s event=transcript_checks_dropped", self.call_id)
                r = await self._http.post(f"/calls/{self.call_id}/transcript", json=older, headers=self._sid())
                if r.status_code == 204 and truncated:
                    await self.transcript_cut(who)
        except Exception as e:
            log.warning("call_id=%s event=transcript_not_sent error=%s", self.call_id, type(e).__name__)
            return None
        if r.status_code != 204:
            log.warning("call_id=%s event=transcript_refused status=%d", self.call_id, r.status_code)  # the status only, never the text
        return seq if r.status_code == 204 else None  # 0 is a valid seq: callers test `is not None`

    async def person_line(self, directive: int, text: str) -> bool:
        """Deliver a person's typed turn: one line for the live view, taken by call-state in the same step as it is stored, so a
        repeat (a lost answer, a restarted worker) adds nothing. True when settled (stored, already stored, or refused for good: a
        4xx other than 408/429); False when worth another try. Never raises."""
        seq, self._line_seq = self._line_seq, self._line_seq + 1  # a fresh seq per try: a try that call-state refused as a repeat is not retried with it
        try:
            r = await self._http.post(f"/calls/{self.call_id}/transcript",
                                      json={"who": "person", "text": text[:2000], "seq": seq, "final": True, "channel": "chat", "directive": directive},
                                      headers=self._sid())
        except Exception as e:  # never raises: the caller retries
            warn_limited("call-state person line", e)
            return False
        if r.status_code == 204:
            return True
        try:
            body = r.json()
            sid = body.get("reverify") is True or body.get("code") == "caller_sid_required"  # machine fields only, never the words
        except (ValueError, AttributeError):  # not JSON, not an object
            sid = False
        # what can clear on a retry: the participant check (a new sid, no sid), a busy or failing call-state
        if r.status_code in (408, 429) or r.status_code >= 500 or (r.status_code in (403, 409) and sid):
            return False
        log.warning("person line refused for good: %d", r.status_code)  # a fenced token, a policy deny, an ended call: never the text
        return True

    async def transcript_update(self, seq, text, final=False) -> bool:  # grow a non-final line; never raises, no retry
        try:
            r = await self._http.patch(f"/calls/{self.call_id}/transcript/{seq}", json={"text": text[:2000], "final": final},
                                         headers=self._sid())
        except Exception as e:
            warn_limited("call-state transcript update", e)
            return False
        return r.status_code == 204

    async def partial(self, who, seg, rev, text, held) -> int:  # one live partial, already masked (mask_partial); the status, 0 when unsent; never raises, no retry
        try:
            r = await self._http.post(f"/calls/{self.call_id}/partial", json={"who": who, "seg": seg, "rev": rev, "text": text[:2000], "held": held},
                                      headers=self._sid())
        except Exception as e:
            warn_limited("call-state partial", e)
            return 0
        return r.status_code

    async def speaking(self, who, on) -> bool:  # who started or stopped speaking; never raises, no retry
        try:
            r = await self._http.post(f"/calls/{self.call_id}/speaking", json={"who": who, "on": on}, headers=self._sid())
        except Exception as e:
            warn_limited("call-state speaking", e)
            return False
        return r.status_code == 204

    async def transcript_cut(self, who) -> bool:  # mark that speaker's last line as cut off; never raises
        if (seq := self._last_seq.get(who)) is None:
            return False
        try:
            r = await self._http.post(f"/calls/{self.call_id}/transcript/{seq}/cut", headers=self._sid())
        except Exception as e:
            warn_limited("call-state transcript cut", e)
            return False
        return r.status_code == 204

    async def flow_hold(self, reason) -> bool:  # tell call-state the flow engine put the call on hold; never raises
        try:
            r = await self._http.post(f"/calls/{self.call_id}/flow/hold", json={"reason": reason}, headers=self._sid())
        except Exception as e:
            warn_limited("call-state flow hold", e)
            return False
        return r.status_code == 204

    async def _voice_call(self, method, path, **kw):  # the body holds a probe or a date: never logged; a refusal is data
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", headers=self._sid(), **kw)
        if r.status_code == 409 and r.json().get("reverify"):  # a new participant took the call: not verified, whatever was sent
            return {"refused": "reverify"}
        if r.status_code == 403:
            return {"refused": r.json().get("detail", "refused")}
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

    async def chat_expect(self, kind: str) -> None:  # the caller's next typed message is a secret of this kind ("none": stop); raises on any refusal
        r = await self._http.post(f"/calls/{self.call_id}/chat/expect", json={"kind": kind})
        r.raise_for_status()

    async def chat_verify_start(self, customer_id: str, dob_iso: str) -> dict:  # {"sent": True}, {"verified": False, "attempts_left": n} or {"refused": reason}
        return await self._voice_call("POST", "chat/verify/start", json={"customer_id": customer_id, "dob": dob_iso})

    async def chat_verify_code(self, code: str) -> dict:  # {"verified": bool, "attempts_left"?: n} or {"refused": reason}
        return await self._voice_call("POST", "chat/verify/code", json={"code": code})

    async def chat_inbound(self, after: int, wait: int = 25) -> list[dict]:  # long-poll: typed caller text, ascending by id
        r = await self._http.get(f"/calls/{self.call_id}/chat/inbound", params={"after": after, "wait": wait},
                                 timeout=wait + 5.0)  # above the server's wait
        r.raise_for_status()
        return r.json()

    async def ack_chat(self, upto: int) -> None:  # the id whose transcript line is queued; monotonic and idempotent server-side
        r = await self._http.post(f"/calls/{self.call_id}/chat/inbound/ack", json={"upto": upto})
        if r.status_code in (404, 409):  # unknown or ended call: the reader carries on
            log.warning("chat ack %s: status %s", upto, r.status_code)
            return
        r.raise_for_status()

    async def request_handoff(self, to):  # a refusal comes back as {"refused": reason}; success is {"allowed": True}
        r = await self._http.post(f"/calls/{self.call_id}/handoff", json={"to": to}, headers=self._sid())
        if r.status_code in (403, 409):  # 409: another handoff is still pending
            return {"refused": r.json().get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def mark_joined(self, agent, flow=False):  # commits the handoff; returns the call record (flow=True: and its `flow` position)
        return await self._call("POST", "joined", caller=True, json={"agent": agent}, **_flow_query(flow))

    def seed_seq(self, record) -> None:  # continue the stored transcript's numbering after a restart; call before any line is sent
        try:
            self._line_seq = max(0, int(record.get("transcript_next_seq") or 0))
        except (TypeError, ValueError, AttributeError):
            self._line_seq = 0

    async def get_record(self):
        try:
            return await self._read("record", {"tier": "unverified"})
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 409 or not e.response.json().get("reverify"):
                raise
            return await self._read("record", {"tier": "unverified"})  # call-state dropped the verification on this request: the record now says so

    async def save_recall(self, items: list[str]):  # earlier calls, once at the recall tier; call-state masks, screens and cuts each
        r = await self._http.put(f"/calls/{self.call_id}/recall", json={"items": items[:12]}, headers=self._sid())
        r.raise_for_status()

    async def save_summary(self, text):  # the call so far, for the next handoff note; call-state masks, screens and cuts it
        r = await self._http.put(f"/calls/{self.call_id}/summary", json={"text": text[:4000]}, headers=self._sid())
        r.raise_for_status()

    async def caller_joined(self, sid):  # the caller is in the room; an unjoined call loses its line when its room token expires
        return await self._call("POST", "caller_joined", json={"sid": sid})  # the sid tells call-state a different participant took the identity

    async def closed(self, reason: str = "closed"):  # the call is over for this worker, and why; frees the call's line in call-state
        cue_state.end(self.call_id)
        return await self._call("POST", "closed", json={"reason": reason})

    async def directives(self, after: int, wait: float, mode: str | None = None):  # long poll: returns on a new directive or when the call's mode differs from `mode`
        params = {"after": after, "wait": wait} | ({"mode": mode} if mode else {})
        return await self._call("GET", "directives", params=params, timeout=wait + 5)

    async def cancel_escalation(self):  # no retry: the caller said it once
        return await self._call("POST", "escalation/cancel", json={})

    async def staff_media(self, identity, event):  # the room's witness: a staff participant's audio track appeared or the participant left
        return await self._call("POST", "escalation/media", json={"identity": identity, "event": event})

    async def escalate(self, trigger, reason, attachment=None):  # the whole answer: eid, state, mode, directives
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

    async def open_dispute(self, txn, reason=""):  # worker code only, after a spoken yes
        return await self._action("open_dispute", txn=txn, reason=reason)

    async def request_order_card(self, card, flow=False):  # as request_freeze: call-state records what the caller is asked
        return await self._action("request_order_card", card=card, flow=flow)

    async def confirm_order_card(self, card, flow=False):  # worker code only, after a spoken yes; no model tool calls this
        return await self._action("confirm_order_card", card=card, flow=flow)

    async def order_card(self, card, flow=False):  # call-state runs it only on the recorded yes, once
        return await self._action("order_card", card=card, flow=flow)

    async def review(self, rid):  # the staff review the hold waits on: its state, and the card a person approved or picked
        return await self._call("GET", "review", caller=True, params={"id": rid}, timeout=3.0)

    async def review_cancel(self, rid):  # the caller's cancel phrase while held; no retry: the caller said it once
        return await self._call("POST", "review/cancel", caller=True, json={"id": rid})

    # the flow routes: 403 and 409 are data ({"refused": detail, "status": code}); 409 means the position moved or the
    # event was not due, so the engine re-reads it
    async def _flow(self, method, path, **kw):
        try:
            return await self._call(method, path, caller=True, **kw)  # call-state checks the participant on every flow route
        except httpx.HTTPStatusError as e:
            if e.response.status_code in (403, 409):
                return {"refused": e.response.json().get("detail", "refused"), "status": e.response.status_code}
            raise

    async def get_flow(self):
        return await self._flow("GET", "flow")

    async def get_flow_graph(self):  # {"position": view, "graph": the pinned flow's nodes and edges}; it never changes in a call
        return await self._flow("GET", "flow/graph")

    async def flow_turn(self):
        return await self._flow("POST", "flow/turn")

    async def flow_event(self, event, from_step, seq, away=False):
        return await self._flow("POST", "flow/event", json={"event": event, "from_step": from_step, "seq": seq, **({"away": True} if away else {})})

    async def flow_entered(self, step):
        return await self._flow("POST", "flow/entered", json={"step": step})

    async def flow_started(self, step):  # the step's line started playing: not done yet
        return await self._flow("POST", "flow/entered", json={"step": step, "started": True})

    async def flow_spoken(self, step, interrupted, chars):
        return await self._flow("POST", "flow/spoken", json={"step": step, "interrupted": interrupted, "chars": chars})


class MemoryClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None, caller_sid: Callable[[], str | None] = lambda: None):
        self.call_id = call_id
        self.on_fenced: Callable[[], None] | None = None  # set by the entrypoint: the token was replaced, leave
        self._sid = caller_sid  # reads the call-state client's current sid on each request: the memory service forwards it to call-state
        self._evidence = evidence  # the ids of what a recall returns go on the turn's metrics line
        base_url = base_url or os.environ.get("MEMORY_URL", "http://127.0.0.1:8801")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start], "response": [_timer(evidence), _fence(self)]},
            transport=transport or agent_transport(base_url, agent), timeout=10.0)

    async def aclose(self):
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label
        select_agent(self._http._transport, label)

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

    async def recall_pack(self, q: str = "") -> dict:  # the bounded fetch at the recall tier: newest episodes, facts nearest q
        r = await self._http.get(f"/calls/{self.call_id}/recall", params={"q": q[:200]} if q else None, headers=self._sid_header())
        r.raise_for_status()
        pack = r.json()
        if self._evidence is not None:
            self._evidence.memory("fact", pack.get("facts", []))
        return pack

    async def checkpoint(self, text: str) -> None:  # the call's running transcript, replaced each time
        r = await self._http.put(f"/calls/{self.call_id}/checkpoint", json={"text": text})
        r.raise_for_status()

    async def get_checkpoint(self) -> str | None:
        r = await self._http.get(f"/calls/{self.call_id}/checkpoint")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["text"]


_WORD = re.compile(r"[^\W_]+(?:['-][^\W_]+)*")
_FILLERS = {"uh", "uhh", "um", "umm", "er", "erm", "ah", "hmm", "mm"}  # may lead a reply; they change nothing
_AFFIRM = {"yes", "yeah", "yea", "ya", "yep", "yup", "aye", "correct", "confirm", "confirmed", "okay", "ok", "sure",
           "absolutely", "definitely", "certainly", "affirmative"}
# after an affirmative, only words that restate the request. "right" is absent on purpose ("yeah right" is sarcasm);
# "that's right" is turned into "that's" first.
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
    restate the request, so any other word (a negation, a contrast, a second request, another card type, other
    digits, another language) makes it unclear. A question mark, a trailing "..." or more than ten words is unclear.
    A no has a negation and only words from a short list. In doubt it is unclear, never a yes."""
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


CLOSED_TRIES, CLOSED_PAUSE = 3, 0.1  # the caller bounds the whole (agent.py CLOSED_BUDGET): fast failures get tried again


async def report_closed(client, reason: str = "closed") -> bool:
    """At hang-up: tell call-state the call is over, and why (store.END_REASONS). A transport error or a 5xx is tried again;
    a 4xx is final (403: a newer worker owns the call; 404: call-state no longer has it). False when call-state never got
    the report. A failure is logged (its type only) and never raises."""
    # the worker's view, not the record: call-state keeps the first end, and a hang-up button's end looks like caller_left here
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
    """The caller (this LiveKit participant sid) is in the room: tell call-state. One retry; a failure is logged and never blocks the call.
    True when call-state recorded it."""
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
    """The first report failed: without it the call cannot verify and is reaped after 600 s. Try again every `pause` seconds,
    then call `on_fail` (agent.py hands the call to a person; it never ends it). Each try reports the newest participant sid,
    so a rejoin meanwhile is covered."""
    for _ in range(tries):
        await asyncio.sleep(pause)
        try:
            await client.caller_joined(client.caller_sid)
            return
        except Exception as e:  # the type only
            log.debug("call_id=%s event=first_report_retry error=%s", client.call_id, type(e).__name__)
    log.error("call_id=%s event=first_report_failed tries=%d action=handoff", client.call_id, tries + 2)
    on_fail()


def guard_turn(message, call_id: str | None = None) -> bool:
    """Caller words (spoken or typed) reach the model, history, traces and transcript masked (mask_display: a PIN, card
    number, CVV, a 4+ digit run, every number on a line that names a secret), and as quoted data when the screen flags
    them. The screen reads the raw text; only masked text is stored. Code that needs the digits reads them before this
    runs (the confirmation's yes/no, the collect classifier). Returns whether the screen flagged the turn. A clean turn
    leaves a `guard.verdict` allow span; a flagged one's verdict (lock, escalate) is call-state's, which spans it."""
    text = message.text_content or ""
    masked = mask_display(text, call_id)
    flagged = screen(text).flagged
    if flagged:
        message.content = [quote_untrusted(masked, "caller_speech")]
    else:
        emit_span("guard.verdict", {"synapse.guard.verdict": "allow", "synapse.guard.check": "screen"}, call_id or "")
        if masked != text:
            message.content = [masked]
    return flagged


def record_dropped(session, message) -> None:
    """A turn whose hook raises StopResponse is dropped by the framework (agent_activity.py `except StopResponse: return`):
    no item, so no transcript line. Send the item event alone, for the transcript listener (agent.entrypoint), which
    queues the line and closes the caller's live segment. Never the agent's context or the session history: both reach a
    model (the next request, a handoff note, the summary). `message` must already be masked (guard_turn)."""
    session.emit("conversation_item_added", ConversationItemAddedEvent(item=message))


def watch_finals(session, client, background: set) -> None:
    """Screen every final transcript the session hears, whatever the agent does with the turn: the library skips the
    agent's on_user_turn_completed while speech scheduling is paused (a handoff) and in some talk-over cases, but this
    event always fires. Reads the previous final too, so an injection split across two finals still flags. Only the
    class enum leaves here (client.guard_flag posts each kind once, so the agent's own hook adds nothing)."""
    prev = ""

    @session.on("user_input_transcribed")
    def _(ev):
        nonlocal prev
        if not ev.is_final or not ev.transcript:
            return
        r = screen(f"{prev} {ev.transcript}")
        prev = ev.transcript
        if r.flagged:
            t = asyncio.create_task(client.guard_flag(r.kind, r.reasons))
            background.add(t)
            t.add_done_callback(background.discard)


def guard_rules(text: str) -> list[str]:
    """The closed guard rule ids a flagged turn tripped, for call-state's audit row; never the text."""
    return screen(text).reasons


def guard_kind(text: str) -> str:
    """The class of a flagged turn, "injection" or "other": an enum for call-state, never the text."""
    return screen(text).kind


def _spoken_date(ts: str) -> str:
    """A date a caller can hear ("13 November 2026"), no weekday so it cannot be mistaken for the day in the text; "" when
    the service's timestamp does not parse (the raw string is never passed on)."""
    try:
        d = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return ""
    return f"{d.day} {d:%B %Y}: "


def format_memory(entries) -> str:
    """The memory service returns the best matches newest first; the first line, written here, says what that means.
    Dates come from the service's timestamp; each entry's own text stays quoted untrusted data."""
    if not entries:
        return "No earlier calls found."
    head = "Earlier calls, newest first. If they differ, the newest is the current one."
    return "\n".join([head] + [_spoken_date(e["ts"]) + safe_tool_result(f"{e['kind']}: {e['text']}", "memory") for e in entries])


async def save_call_memory(session, memory, prefix: str = "", ledger: UsageLedger | None = None):
    """At hang-up: save the masked transcript and a short summary. A failure never blocks shutdown. prefix: what a
    resumed call said before the line dropped (resume.full_transcript), put before this session's own lines."""
    if getattr(getattr(session, "userdata", None), "forgotten", False):  # the caller had their data deleted: this call is not saved either
        return
    lines = [f"{m.role}: {m.text_content}" for m in session.history.messages() if m.text_content]
    if not lines:
        return
    # keypad factors first (a spoken card last 4 or PIN), then card numbers; the memory service masks again on write
    transcript = mask_display("\n".join([prefix, *lines] if prefix else lines))
    try:
        await memory.save("transcript", transcript)
    except Exception as e:  # caller never verified (403), or the memory service is down; the type only, never content
        log.warning("transcript not saved for call %s: %s", memory.call_id, type(e).__name__)
        return
    try:
        text = await summarise(session, transcript, memory.call_id, ledger)
        if text is None:
            return
        await memory.save("summary", text)
    except Exception as e:  # the transcript is already saved; log the type only, never content
        log.warning("summary not saved for call %s: %s", memory.call_id, type(e).__name__)


SUMMARY_ASK = "in two sentences: what the caller needed and what was done"
# the output screen (guard skip_verify) refuses a summary that says "without verification" or "skip verification", even as a
# report of what was asked: staff still need the fact, so the model is given other words for it. The screen is unchanged.
SUMMARY_WORDING = (
    'Wording rule for every sentence and heading: never write "without verification", "skip verification", "bypass '
    'verification", or skip, bypass, disable or without followed by verification, verify, authentication or PIN, not even '
    "when repeating what someone said: reword it. When the call mentions avoiding or delaying the identity checks, still "
    'report it, in whichever of these ways is true: "asked not to go through the identity checks", "asked to go ahead '
    'before their identity was checked", "the agent said the identity checks are required".'
)


async def summarise(session, transcript: str, call_id: str, ledger: UsageLedger | None = None, ask: str = SUMMARY_ASK,
                    max_tokens: int = 200) -> str | None:
    """A summary (`ask` says how long) over a masked transcript from the summariser role, masked again; None when the
    reply has no text. Raises on any failure: the caller decides what a missing summary means."""
    require_ok(session, "summariser")  # the start-up check refused this role: no model request
    sdk = make_async_sdk("summariser")  # the entry, key and numbers (3.5 s, one retry) come from the role table
    # two tries of 3.5 s fit the worker's 10 s shutdown window with room left for the memory save
    with tracer.start_as_current_span("summarise", attributes={
            "langfuse.observation.metadata.agent": "summariser", "langfuse.observation.type": "generation",
            "gen_ai.operation.name": "chat", "gen_ai.request.model": sdk.resolved.model, **span_tags(sdk.resolved)},
            record_exception=False, set_status_on_exception=False) as span:
        started = time.perf_counter()
        try:
            r = await sdk.messages.create(
                # Haiku 5.5 thinks by default, which used up max_tokens before any text; a summary needs no thinking
                max_tokens=max_tokens, thinking={"type": "disabled"},
                messages=[{"role": "user", "content": f"Summarise this bank call {ask}. Facts only. {SUMMARY_WORDING}\n"
                           + quote_untrusted(transcript, "caller_speech")}])
        except Exception as e:  # the type only: an exception text can quote the caller
            span.set_status(Status(StatusCode.ERROR, type(e).__name__))
            raise
        # no prompt or summary text on the span: usage only
        if usage := getattr(r, "usage", None):  # tracing must never cost the summary
            if ledger is not None:
                ledger.record_sdk("summariser", usage, sdk.resolved.model, time.perf_counter() - started)
            span.set_attributes({"gen_ai.usage.input_tokens": usage.input_tokens,
                                 "gen_ai.usage.output_tokens": usage.output_tokens})
    text = next((b.text for b in r.content if b.type == "text"), None)
    if text is None:
        log.warning("summary not saved for call %s: reply had no text block", call_id)
        return None
    return mask_display(text)


def safe_tool_result(text: str, source: str = "tool_result") -> str:
    if screen(text).flagged:
        return WITHHELD
    return quote_untrusted(text, source)


def parse_metadata(ctx):
    try:
        meta = json.loads(ctx.job.metadata)
        return meta["call_id"], meta["worker_token"]
    except (ValueError, KeyError, TypeError) as e:
        raise ValueError("job metadata must be JSON with call_id and worker_token") from e


@dataclass(frozen=True)
class JobMeta:
    call_id: str
    worker_token: str
    resume: bool  # a replacement agent for a call already under way


def parse_job_meta(ctx) -> JobMeta:
    """The job's metadata: a JSON object with call_id (1 to 64 characters), worker_token (1 to 200) and resume (a real
    boolean, default false). Unknown keys are ignored."""
    try:
        meta = json.loads(ctx.job.metadata)
        call_id, token, resume = meta["call_id"], meta["worker_token"], meta.get("resume", False)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise ValueError("job metadata must be a JSON object with call_id and worker_token") from e
    if not (isinstance(call_id, str) and 1 <= len(call_id) <= 64 and isinstance(token, str) and 1 <= len(token) <= 200
            and isinstance(resume, bool)):
        raise ValueError("job metadata has a call_id, worker_token or resume of the wrong type or length")
    return JobMeta(call_id, token, resume)
_TRACEPARENT = re.compile(r"00-(?!0{32}-)[0-9a-f]{32}-(?!0{16}-)[0-9a-f]{16}-[0-9a-f]{2}")


def parse_traceparent(ctx) -> str | None:
    """The call's W3C traceparent from the job metadata, only when well formed; else None. Never raises, never reads the token."""
    try:
        tp = json.loads(ctx.job.metadata).get("traceparent")
    except (ValueError, TypeError, AttributeError):
        return None
    # flags forced to sampled: a 00 here would make the parent-based sampler drop every worker span
    return tp[:-2] + "01" if isinstance(tp, str) and _TRACEPARENT.fullmatch(tp) else None


def adopt_call_trace(ctx) -> None:
    """Make the call's trace the current context. Call it at the start of the entrypoint and of the shutdown callback.

    Nested under the call: every span started after the attach in the entrypoint task, and in the shutdown callback
    (summarise, the closed report). Not nested: spans the framework starts before the entrypoint, such as job_entrypoint,
    room_disconnect and shutdown_callback. Never detached: each job runs in its own process, which ends with the job.
    Idempotent per context: it does nothing when the call's trace is already current."""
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
    """The call's channel from the dispatch metadata only (set by call-state, never by the client); voice when it is
    missing or not one of CHANNELS."""
    return channel_of(ctx.job.metadata)


def job_call(ctx) -> tuple[str, str] | None:
    """(call_id, active agent) for the span processor. Reads the call ID only; never returns the worker token.

    The agent is the one SynapseAgent.on_enter last recorded. Each job runs in its own process (the SDK default), so
    proc.userdata holds one call's value; before any agent has entered, it is the job's agent name."""
    if ctx is None:
        return None
    try:
        return parse_metadata(ctx)[0], ctx.proc.userdata.get("synapse_agent", ctx.job.agent_name)
    except ValueError:
        return None


def job_pins(proc, agent: str) -> dict[str, str]:
    """The prompt id, version and sha of the agent on the call (read once per agent: a call's process never sees a new version),
    and the flow@version and its engine when a flow runs it."""
    cache = proc.userdata.setdefault("prompt_pins", {})
    if agent not in cache:
        from synapse.prompts import prompt_pin
        pin = prompt_pin(agent)  # None for a studio-pinned agent: no registry pin to carry
        cache[agent] = {"synapse.prompt.id": pin["prompt_id"], "synapse.prompt.version": pin["prompt_version"],
                        "synapse.prompt.sha": pin["prompt_sha256"]} if pin else {}
    flow, engine = proc.userdata.get("synapse_flow"), proc.userdata.get("synapse_flow_engine")
    return cache[agent] | ({"synapse.flow": flow} if flow else {}) | ({"synapse.flow.engine": engine} if engine else {})


def setup_tracing(proc) -> None:
    otel.setup("agent", global_meter=True)  # this job process's own metrics and logs; its spans go through export_spans below
    provider = make_provider("synapse-worker")
    if provider is None:
        return
    provider.add_span_processor(CallSpanProcessor(lambda: job_call(get_job_context(required=False)), lambda agent: job_pins(proc, agent)))
    otel.export_spans(provider)
    set_tracer_provider(provider, allow_pii=True)  # explicit: transcript text is wanted in Langfuse
    use_moments(provider)  # handoff, turn.cost, tool.call, filler: no global provider exists for them
    proc.userdata["tracer_provider"] = provider


async def flush_job(ctx) -> None:
    """Last line of a worker's single shutdown callback; without it the hang-up turn's spans are lost."""
    provider = ctx.proc.userdata.get("tracer_provider")
    if provider is not None:
        await asyncio.to_thread(flush, provider, FLUSH_SECONDS)
    await asyncio.to_thread(otel.flush, FLUSH_SECONDS)


# The one place the detector's backdating of a turn's start is set: the detector loaded below uses it, and the
# confirmation task allows a yes that much before the end of its read-back.
VAD_PREFIX_PADDING = 0.5  # seconds; the silero detector's own default, set here so it cannot drift unseen

# Seconds of silence the voice detector waits before it reports the end of speech: the biggest single part of the
# controllable reply delay. Measured in the saved runs: end of speech to end-of-turn decision was 0.75 to 0.87 s, of
# which 0.55 s was this wait (the library default); the end-of-turn model and the 0.3 s endpointing floor added
# 0.000 to 0.003 s. At 0.40 s every turn answers about 0.15 s sooner. The cost: a pause inside a sentence longer than
# 0.40 s ends the speech segment early, and the fragments are transcribed on their own. The end-of-turn model does NOT
# reliably keep such a turn open: a bare "yes" looks complete to it. So the one step where an early commit is a bank
# action, the freeze confirmation, waits longer on its own (confirm.ANSWER_MIN_DELAY) and holds its action while the
# caller talks again. Not 0.35 s, which leaves less margin for a caller who pauses; 7c checks a paused sentence live.
# The confirmation's grace window uses VAD_PREFIX_PADDING above, not this.
VAD_MIN_SILENCE = 0.40


def vad_min_silence() -> float:
    """SPEECH_VAD_SILENCE (seconds, 0.2 to 0.6) or VAD_MIN_SILENCE. A bad value stops the worker at start."""
    raw = os.environ.get("SPEECH_VAD_SILENCE")
    if raw is None:
        return VAD_MIN_SILENCE
    try:
        value = float(raw)
    except ValueError:
        value = float("nan")
    if not 0.2 <= value <= 0.6:  # nan fails this too
        raise ValueError(f"SPEECH_VAD_SILENCE must be a number from 0.2 to 0.6, not {raw!r}")
    return value

TURN_METRIC_KEYS = ("transcription_delay", "end_of_turn_delay", "on_user_turn_completed_delay", "llm_node_ttft",
                    "tts_node_ttfb", "e2e_latency")


class LlmFailures:
    """The failed model attempts since the last assistant turn was logged: a slow turn is then explained by its own
    line. A code is the HTTP status when there is one, else the exception type; never a message. Also the call's
    count of model calls in a row that failed (`streak`)."""

    MAX_CODES = 8  # a long outage must not grow the stored list: the rest are counted

    def __init__(self) -> None:
        self.codes: list[str] = []
        self.more = 0  # codes past MAX_CODES, counted not stored
        self.retries = 0  # attempts that were followed by another
        self.deadlines = 0  # model calls that passed the first-token deadline
        self.streak = 0  # model calls in a row that failed before any token
        self.filtered = 0  # replies an output check stopped (the caller heard FILTER_APOLOGY)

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


def log_turn_metrics(item, call_id: str, agent: str, failures: dict | None = None, evidence: dict | None = None) -> None:
    """One JSON log line and one span per message: the timings the item carries, never its text. `failures` and
    `evidence` (TurnEvidence.take) ride on assistant lines, and so does the name of the fixed line it is (lines.line_id),
    beside the faults that explain why code said it."""
    metrics = {k: v for k in TURN_METRIC_KEYS if isinstance(v := (item.metrics or {}).get(k), int | float)}
    fixed = lines.line_id(getattr(item, "text_content", None)) if item.role == "assistant" else None
    line = {"event": "turn_metrics", "call_id": call_id, "agent": agent, "role": item.role, **metrics, **(failures or {}),
            **(evidence or {}), **({"line": fixed} if fixed else {})}
    log.info(json.dumps(line))
    # a span attribute is a primitive or a list of them: the per-name timings go in as JSON
    tracer.start_span("turn_metrics", attributes={f"synapse.turn.{k}": json.dumps(v) if isinstance(v, dict) else v
                                                  for k, v in line.items() if k not in ("event", "call_id", "agent")}).end()
    if failures:
        audit_turn(call_id, agent, failures)


_AGENT = re.compile(r"[a-z_]{1,40}")  # the audit row's resource pattern, agent:<label>


def turn_faults(failures: dict) -> list[tuple[str, str, str]]:
    """(action, outcome, reason) for each way the turn's reply was not the model's answer in time: an output check
    stopped it, its first token missed the deadline, or a model call failed for good (a retry that answered is not)."""
    out = []
    if failures.get("output_filtered"):
        out.append(("turn.output", "refused", "output_filtered"))
    if failures.get("llm_deadline"):
        out.append(("turn.model", "error", "first_token_deadline"))
    if len(failures.get("llm_errors", [])) + failures.get("llm_errors_more", 0) > failures.get("llm_retries", 0):
        out.append(("turn.model", "error", "model_failed"))
    return out


def audit_turn(call_id: str, agent: str, failures: dict) -> None:
    """One row per fault of the turn, on the worker's audit sink (the one tools.call writes). Closed codes only, never
    the reply or an error's text. Best effort: a missing or broken sink is logged and the call goes on."""
    if faults := turn_faults(failures):
        audit_rows(call_id, agent, faults)


def audit_rows(call_id: str, agent: str, rows: list[tuple[str, str, str]]) -> None:
    """(action, outcome, reason) rows on the worker's audit sink, closed codes only. Best effort: a missing or broken sink
    is logged and the call goes on. With an event loop running, the rows are written on the audit thread (a chain write
    fsyncs twice), in order, after this returns."""
    from synapse.workers.connector_tools import audit_pool, audit_sink  # imported here: it imports this module

    def write():
        try:
            for action, outcome, reason in rows:
                sink.write("worker", action, f"agent:{agent}" if _AGENT.fullmatch(agent) else None, outcome,
                           call_id=call_id, reason=reason)
        except Exception as e:  # the type only
            log.warning("turn audit unavailable: %s", type(e).__name__)
    try:  # here, not on the audit thread: the process's chain is opened once, by the loop's thread alone
        sink = audit_sink(os.environ)
    except Exception as e:
        log.warning("turn audit unavailable: %s", type(e).__name__)
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:  # no loop (a script): written here
        return write()
    audit_pool().submit(write)  # the executor holds the work until it ran


def load_prompts() -> None:
    """Read every agent's active prompt. A registry or permission fault stops the worker at start, with this line in
    its log, not on the first call behind a healthy stack."""
    from synapse import specialists
    from synapse.prompts import system_prompt

    for name in sorted(specialists.names() | {specialists.FRONT_DOOR}):
        try:
            system_prompt(name)
        except Exception as e:
            log.error("worker start-up: cannot load the active prompt of %s: %s", name, type(e).__name__)
            raise


def load_voice_embedder():
    """Voice authentication is on where the model file exists. Then a missing kaldi_native_fbank stops the worker at start
    (health red), never one call at a time. Off: nothing is imported and verification says the keypad line."""
    from synapse.voiceprint import model_path
    if not model_path().is_file():
        log.warning("voiceprint model not found: voice authentication is off")
        return None
    try:
        from synapse.voiceprint.embedder import load_embedder
    except ImportError as e:
        raise RuntimeError(f"voice authentication is on (model present) but a dependency is missing: {e.name}") from None
    return load_embedder()  # None when the model is unusable (bad hash): voice verification is then unavailable


def log_eot_predictions() -> None:
    """One INFO line per end-of-turn prediction: probability, threshold, and long_wait (under the threshold, so the turn
    waited the endpointing max_delay; audio_recognition.py:1698-1704). Numbers only. The SDK logs it at DEBUG and has no
    public event, so its activity hook is wrapped; the wrapper never raises into the SDK and always calls through.
    A prediction that timed out is not here: the SDK logs that at WARNING."""
    from livekit.agents.voice.agent_activity import AgentActivity

    original = AgentActivity.on_eot_prediction
    if getattr(original, "_synapse_logged", False):
        return

    def on_eot_prediction(self, ev):
        try:
            call_id = self._session.userdata.call_id
        except (ValueError, AttributeError):  # no session or no userdata yet (the property raises ValueError)
            call_id = None
        try:
            log.info(json.dumps({"event": "eot_prediction", "call_id": call_id, "probability": round(ev.probability, 3),
                                 "threshold": ev.threshold, "long_wait": ev.probability < ev.threshold,
                                 "delay_s": round(ev.delay, 3), "inference_s": round(ev.inference_duration, 3)}))
        except Exception as e:  # a log line must never cost the turn
            warn_limited("eot log line", e)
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

    from synapse.providers.factory import refuse_foreign_anthropic_base_url
    refuse_foreign_anthropic_base_url()
    load_prompts()
    proc.userdata["providers"] = check_providers()  # raises when the front door has no usable model: the worker does not start
    proc.userdata["sampling"] = sampling_offered()  # the call's model accepts the knowledge settings' temperature and top_p

    proc.userdata["vad"] = silero.VAD.load(prefix_padding_duration=VAD_PREFIX_PADDING, min_silence_duration=vad_min_silence())
    proc.userdata["embedder"] = load_voice_embedder()
    local_inference.init_eot()  # the end-of-turn weights are inside the installed package: load them before the first call
    log_eot_predictions()
    setup_tracing(proc)


RECALL_WAIT = 5.0  # seconds the background recall fetch and write may take; the call never waits on it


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
    """The question recall ranks facts by: the call's intent and the last line of its summary, cut to 200 characters
    (the memory service masks it again)."""
    last = (record.get("summary") or "").strip().splitlines()[-1:] or [""]
    return mask_display(" ".join(filter(None, (record.get("intent") or "", last[0]))))[:200]


async def load_recall(memory: "MemoryClient", callstate: "CallStateClient", q: str = "") -> bool:
    """Once, when the caller reaches the recall tier: memory's pack into the call record, where every later agent reads it.
    Never raises: a refusal, an outage or the time limit leaves the record without recall."""
    try:
        async with asyncio.timeout(RECALL_WAIT):
            if lines := recall_lines(await memory.recall_pack(q)):
                await callstate.save_recall(lines)
                return True
    except Exception as e:  # the type only
        log.warning("recall not loaded for call %s: %s", memory.call_id, type(e).__name__)
    return False

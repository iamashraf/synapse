"""Shared worker plumbing: call-state client, guarded tool results, session wiring."""
import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import httpx
from livekit.agents import get_job_context
from livekit.agents.telemetry import set_tracer_provider, tracer
from opentelemetry.trace import Status, StatusCode

from synapse.guard import mask_output, quote_untrusted, redact_keypad, screen
from synapse.tls.clients import async_transport
from synapse.tls.files import public_context
from synapse.tracing import AGENT_HEADER, CallSpanProcessor, flush, inject_headers, make_provider

log = logging.getLogger(__name__)
# httpx logs every request's full URL at INFO, and memory recall puts caller keywords in the query string
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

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
        self.reset()

    def reset(self) -> None:
        self.model_ttft: list[float] = []  # -1.0: the request produced no output
        self.model_cancelled = 0
        self.tts_ttfb: list[float] = []
        self.stt_seconds: list[float] = []
        self.tools: dict[str, list[float]] = {}
        self.calls: dict[str, list[float]] = {}
        self.more = 0
        self.turn_ended_at: float | None = None

    def attach(self, session) -> None:
        """Listen to the library's per-request metrics of the session's model, voice and transcription."""
        for part in (getattr(session, name, None) for name in ("llm", "stt", "tts")):
            if part is not None and hasattr(part, "on"):
                part.on("metrics_collected", self._metric)

    def _metric(self, ev) -> None:
        kind = getattr(ev, "type", "")
        if kind == "llm_metrics":
            self.model_cancelled += bool(ev.cancelled)
            self._add(self.model_ttft, ev.ttft)
        elif kind == "tts_metrics":
            self._add(self.tts_ttfb, ev.ttfb)
        elif kind == "stt_metrics":
            self._add(self.stt_seconds, ev.duration)

    def _add(self, items: list, seconds: float) -> None:
        if len(items) < self.MAX:
            items.append(round(float(seconds), 3))
        else:
            self.more += 1

    def tool(self, name: str, seconds: float) -> None:
        self._add(self.tools.setdefault(name, []), seconds)

    def call(self, route: str, seconds: float) -> None:
        self._add(self.calls.setdefault(route if _SERVICE_ROUTE.fullmatch(route) else "other", []), seconds)

    def turn_ended(self) -> None:
        """The caller's turn was accepted: the first audio of its answer is timed from here."""
        self.turn_ended_at = time.time()

    def take(self, item) -> dict:
        """What the assistant line `item` follows, then start again. `first_audio_s` is on the first line spoken after
        a turn only (the library's `started_speaking_at` is the moment the first frame was handed to the room)."""
        started = (getattr(item, "metrics", None) or {}).get("started_speaking_at")
        out = {"model_requests": len(self.model_ttft) + self.more, "model_ttft": self.model_ttft,
               "model_cancelled": self.model_cancelled, "tts_ttfb_s": self.tts_ttfb, "stt_s": self.stt_seconds,
               "tool_s": self.tools, "call_s": self.calls}
        if isinstance(started, int | float) and self.turn_ended_at is not None:
            out["first_audio_s"] = round(started - self.turn_ended_at, 3)
        self.reset()
        return out


async def _timer_start(request: httpx.Request) -> None:
    request.extensions["synapse_started"] = time.perf_counter()


def _timer(evidence: TurnEvidence | None):
    """A response hook: the time from sending the request to its response headers, under the route's last path part
    (`record`, `handoff`, `list_cards`, `memory`): never the call id, the query or a body."""
    async def done(response: httpx.Response) -> None:
        started = response.request.extensions.get("synapse_started")
        if evidence is not None and started is not None:
            evidence.call(response.request.url.path.rsplit("/", 1)[-1], time.perf_counter() - started)
    return done


class CallStateClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None):
        self.call_id = call_id
        base_url = base_url or os.environ.get("CALLSTATE_URL", "http://127.0.0.1:8800")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start], "response": [_timer(evidence)]},
            transport=transport or async_transport(base_url),
            timeout=5.0,
        )

    async def aclose(self):
        await self._http.aclose()

    def set_agent(self, label: str) -> None:  # the active agent, for the X-Synapse-Agent header of later requests
        self._http.headers[AGENT_HEADER] = label

    async def _call(self, method, path, **kw):
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", **kw)
        r.raise_for_status()
        return r.json()

    async def _action(self, name, **body):
        r = await self._http.post(f"/calls/{self.call_id}/action/{name}", json=body)
        if r.status_code == 403:  # policy refusal: data for the model, not an error
            return {"refused": r.json().get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def get_state(self):
        return await self._call("GET", "state")

    async def _voice_call(self, method, path, **kw):  # the body holds a probe or a date: never logged; a refusal is data
        r = await self._http.request(method, f"/calls/{self.call_id}/{path}", **kw)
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

    async def forget_voiceprint(self) -> dict:
        return await self._voice_call("DELETE", "voiceprint")

    async def request_handoff(self, to):  # a refusal comes back as {"refused": reason}; success is {"allowed": True}
        r = await self._http.post(f"/calls/{self.call_id}/handoff", json={"to": to})
        if r.status_code in (403, 409):  # 409: another handoff is still pending
            return {"refused": r.json().get("detail", "refused")}
        r.raise_for_status()
        return r.json()

    async def mark_joined(self, agent):  # commits the handoff; returns the call record
        return await self._call("POST", "joined", json={"agent": agent})

    async def get_record(self):
        return await self._call("GET", "record")

    async def caller_joined(self):  # the caller is in the room; an unjoined call loses its line when its room token expires
        return await self._call("POST", "caller_joined")

    async def closed(self):  # the call is over for this worker; frees the call's line in call-state
        return await self._call("POST", "closed")

    # the card argument is a per-call handle ("card-1"); the bank's card id never reaches a worker
    async def list_cards(self):
        return await self._action("list_cards", card="")

    async def request_freeze(self, card):
        return await self._action("request_freeze", card=card)

    async def confirm_freeze(self, card):  # worker code only, after a spoken yes; no model tool calls this
        return await self._action("confirm_freeze", card=card)

    async def freeze_card(self, card):
        return await self._action("freeze_card", card=card)


class MemoryClient:
    def __init__(self, call_id, worker_token, *, agent: str, base_url=None, transport=None,
                 evidence: TurnEvidence | None = None):
        self.call_id = call_id
        base_url = base_url or os.environ.get("MEMORY_URL", "http://127.0.0.1:8801")
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {worker_token}", AGENT_HEADER: agent},
            event_hooks={"request": [_trace_headers, _timer_start], "response": [_timer(evidence)]},
            transport=transport or async_transport(base_url), timeout=10.0)

    async def aclose(self):
        await self._http.aclose()

    def set_agent(self, label: str) -> None:
        self._http.headers[AGENT_HEADER] = label

    async def save(self, kind, text):
        r = await self._http.post(f"/calls/{self.call_id}/memory", json={"kind": kind, "text": text})
        r.raise_for_status()

    async def recall(self, q):
        r = await self._http.get(f"/calls/{self.call_id}/memory", params={"q": q})
        r.raise_for_status()
        return r.json()["entries"]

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


async def report_closed(client):
    """At hang-up: tell call-state the call is over. A failure is logged and never blocks shutdown."""
    try:
        await client.closed()
    except Exception as e:
        log.warning("call %s: could not report the end of the call: %s", client.call_id, type(e).__name__)


async def report_caller_joined(client):
    """The caller is in the room: tell call-state. One retry; a failure is logged and never blocks the call."""
    for attempt in range(2):
        try:
            await client.caller_joined()
            return
        except Exception as e:
            log.warning("call %s: could not report the caller joined (try %d): %s", client.call_id, attempt + 1, type(e).__name__)
            if attempt == 0:
                await asyncio.sleep(0.5)


def guard_turn(message):
    """Caller speech reaches the model as quoted data when the screen flags it."""
    text = message.text_content or ""
    if screen(text).flagged:
        message.content = [quote_untrusted(text, "caller_speech")]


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


async def save_call_memory(session, memory, prefix: str = ""):
    """At hang-up: save the masked transcript and a short summary. A failure never blocks shutdown. prefix: what a
    resumed call said before the line dropped (resume.full_transcript), put before this session's own lines."""
    lines = [f"{m.role}: {m.text_content}" for m in session.history.messages() if m.text_content]
    if not lines:
        return
    # keypad factors first (a spoken card last 4 or PIN), then card numbers; the memory service masks again on write
    transcript = mask_output(redact_keypad("\n".join([prefix, *lines] if prefix else lines)))
    try:
        await memory.save("transcript", transcript)
    except Exception:
        return  # caller never verified, or the memory service is down
    try:
        import anthropic as anthropic_sdk

        # two tries of 3.5 s fit the worker's 10 s shutdown window with room left for the memory save
        with tracer.start_as_current_span("summarise", attributes={
                "langfuse.observation.metadata.agent": "summariser", "langfuse.observation.type": "generation",
                "gen_ai.operation.name": "chat", "gen_ai.request.model": "claude-haiku-5-5"},
                record_exception=False, set_status_on_exception=False) as span:
            try:
                r = await anthropic_sdk.AsyncAnthropic(
                        timeout=3.5, max_retries=1, http_client=anthropic_sdk.DefaultAsyncHttpxClient(verify=public_context())).messages.create(
                    # Haiku 5.5 thinks by default, which used up max_tokens before any text; a summary needs no thinking
                    model="claude-haiku-5-5", max_tokens=200, thinking={"type": "disabled"},
                    messages=[{"role": "user", "content": "Summarise this bank call in two sentences: what the caller "
                               "needed and what was done. Facts only.\n" + quote_untrusted(transcript, "caller_speech")}])
            except Exception as e:  # the type only: an exception text can quote the caller
                span.set_status(Status(StatusCode.ERROR, type(e).__name__))
                raise
            # no prompt or summary text on the span: usage only
            if usage := getattr(r, "usage", None):  # tracing must never cost the summary
                span.set_attributes({"gen_ai.usage.input_tokens": usage.input_tokens,
                                     "gen_ai.usage.output_tokens": usage.output_tokens})
        text = next((b.text for b in r.content if b.type == "text"), None)
        if text is None:
            log.warning("summary not saved for call %s: reply had no text block", memory.call_id)
            return
        await memory.save("summary", mask_output(redact_keypad(text)))
    except Exception as e:  # the transcript is already saved; log the type only, never content
        log.warning("summary not saved for call %s: %s", memory.call_id, type(e).__name__)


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


def setup_tracing(proc) -> None:
    provider = make_provider("synapse-worker")
    if provider is None:
        return
    provider.add_span_processor(CallSpanProcessor(lambda: job_call(get_job_context(required=False))))
    set_tracer_provider(provider, allow_pii=True)  # explicit: transcript text is wanted in Langfuse
    proc.userdata["tracer_provider"] = provider


async def flush_job(ctx) -> None:
    """Last line of a worker's single shutdown callback; without it the hang-up turn's spans are lost."""
    provider = ctx.proc.userdata.get("tracer_provider")
    if provider is not None:
        await asyncio.to_thread(flush, provider, FLUSH_SECONDS)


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

    def take(self) -> dict:
        out = {"llm_retries": self.retries, "llm_errors": self.codes, "llm_errors_more": self.more,
               "llm_deadline": self.deadlines}
        self.codes, self.more, self.retries, self.deadlines = [], 0, 0, 0
        return out


def log_turn_metrics(item, call_id: str, agent: str, failures: dict | None = None, evidence: dict | None = None) -> None:
    """One JSON log line and one span per message: the timings the item carries, never its text. `failures` and
    `evidence` (TurnEvidence.take) ride on assistant lines."""
    metrics = {k: v for k in TURN_METRIC_KEYS if isinstance(v := (item.metrics or {}).get(k), int | float)}
    line = {"event": "turn_metrics", "call_id": call_id, "agent": agent, "role": item.role, **metrics, **(failures or {}),
            **(evidence or {})}
    log.info(json.dumps(line))
    # a span attribute is a primitive or a list of them: the per-name timings go in as JSON
    tracer.start_span("turn_metrics", attributes={f"synapse.turn.{k}": json.dumps(v) if isinstance(v, dict) else v
                                                  for k, v in line.items() if k not in ("event", "call_id", "agent")}).end()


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


def prewarm(proc):
    from livekit import local_inference
    from livekit.plugins import silero

    load_prompts()

    proc.userdata["vad"] = silero.VAD.load(prefix_padding_duration=VAD_PREFIX_PADDING, min_silence_duration=VAD_MIN_SILENCE)
    local_inference.init_eot()  # the end-of-turn weights are inside the installed package: load them before the first call
    setup_tracing(proc)

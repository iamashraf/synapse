"""Langfuse tracing shared by the services and the workers: one OTLP provider, call attributes, masking."""
import asyncio
import base64
import hashlib
import json
import logging
import os
import math
import re
import threading
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Literal

from synapse.errlog import warn_limited
from synapse.ids import HEX32 as _CALL_ID_RE
from synapse.logtrace import UNEXPORTED
from synapse.providers.config import MODEL_ID
from synapse.providers.secrets import read_secret_file, secret_from_env
from synapse.tls.clients import _check
from livekit.agents.telemetry.pii import is_pii_attribute
from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.propagate import extract, inject
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ALWAYS_OFF, ALWAYS_ON, Decision, ParentBased, Sampler, SamplingResult
from opentelemetry.trace import Link, SpanKind, Status, StatusCode

from synapse.guard import patterns
from synapse.guard import unquote, _CUE, _ITEM_RE, _RUN, RULE_IDS, _CueState, _normalise, _weight, mask_digits, redact_keypad, redact_secrets
from synapse.guard import identity as _identity
from synapse.guard.masks import mask_all
from synapse.guard.vocab import Vocab

if TYPE_CHECKING:
    from synapse.studio.blocks.tool import OpSpec
    from synapse.usage import UsageEvent

AGENT_KEY = "langfuse.observation.metadata.agent"
AGENT_HEADER = "X-Synapse-Agent"
_CALL_PATH = re.compile(r"/(?:staff/)?calls/([0-9a-f]{32})(?:/|$)")
_TRACE_ID_RE, _SPAN_ID_RE = re.compile(r"[0-9a-f]{32}"), re.compile(r"[0-9a-f]{16}")
CALL_AUTHED = "synapse.call_authed"
STAFF_AUTHED = "synapse.staff_authed"  # set by staff_authed(): the staff token check passed on this call's request
# ASGI scope key: the context of the request span this process exported, for otel._Requests' metric exemplar
REQUEST_CONTEXT = "synapse.request_context"
PENDING_SCOPE = "synapse.pending"  # a creation request's tracer: sampled, exported only if it made a call or handed out its ids
# ASGI scope key: (context of the call's root span, keep). keep is None, except for an old row that kept no root span id:
# then it is the value the row held ("" for none), the id in the context was made for this request, and the request span
# becomes that root only through the adopt hook, which exports it and then stores its id (_TraceRequests._export)
CALL_ROOT = "synapse.call_root"
# ASGI scope key: the call a request on a body-keyed route (knowledge search, an MCP tool call) joined, set by join_call
JOINED_CALL = "synapse.joined_call"
# ASGI scope key: the configured prefix a body-keyed request matched, the span name's route when no route object exists
ROUTE_LABEL = "synapse.route_label"
# (scope, call id from the path) while a call request runs: emit_span's gate
_REQUEST_CALL: ContextVar[tuple[dict, str] | None] = ContextVar("synapse_request_call", default=None)
_ADOPT: ContextVar[tuple[int, int] | None] = ContextVar("synapse_adopt_ids", default=None)
# (root span id, held moments) while a request's root exports only at its end (a call's creation, an old row's adoption):
# a moment on that root waits for it, and is dropped if the root never exports
_PENDING: ContextVar[tuple[int, list] | None] = ContextVar("synapse_pending_root", default=None)
# a call creation request's list, non-empty once its span's ids left the process (root_handed_out)
_HANDED: ContextVar[list | None] = ContextVar("synapse_root_handed", default=None)

# Transcript-bearing keys that is_pii_attribute() does not cover: exception text can quote what the model or a caller said.
CONTENT_KEYS = frozenset({"exception.message", "exception.stacktrace"})


def exporter_headers(public_key: str, secret_key: str) -> dict[str, str]:
    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
    return {"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": "4"}


RELEASE_KEY, ENVIRONMENT_KEY = "langfuse.release", "langfuse.environment"
TAGS_KEY, TRACE_NAME_KEY = "langfuse.trace.tags", "langfuse.trace.name"


def trace_labels(env: Mapping[str, str] = os.environ) -> dict[str, str]:
    """Langfuse's release (SYNAPSE_RELEASE: the commit synapse-app was built from, scripts/stack.sh) and environment
    (SYNAPSE_TRACE_ENV: stack, demo or test) for every span. A value of any other shape is left out: Langfuse would refuse it."""
    labels = {RELEASE_KEY: env.get("SYNAPSE_RELEASE", ""), ENVIRONMENT_KEY: env.get("SYNAPSE_TRACE_ENV", "")}
    return {k: v for k, v in labels.items() if _span_value_ok(k, v)}


def call_tags(agent: str, engine: str = "", env: Mapping[str, str] = os.environ) -> dict[str, list[str]]:
    """The trace's tags from a worker span: its agent, the flow engine, the model profile (the local overlay's
    SYNAPSE_MODEL_PROFILE; unset means the base, cloud) and the speech arm (compose.tts-mlx.yaml's MLX model: speech:mlx).
    Labels only; one that does not fit its shape is left out."""
    mlx = env.get("TTS_MODEL", "").startswith("mlx-community/")
    tags = [t for t in (f"agent:{agent}", f"engine:{engine}", f"models:{env.get('SYNAPSE_MODEL_PROFILE', '')}", "speech:mlx" if mlx else "")
            if _TAG.fullmatch(t)]
    return {TAGS_KEY: tags} if tags else {}


def call_attributes(call_id: str, agent: str) -> dict[str, str]:
    return {"langfuse.session.id": call_id, "gen_ai.conversation.id": call_id, AGENT_KEY: agent, **trace_labels()}


class CallSpanProcessor(SpanProcessor):
    """Stamps call ID and agent on every span, root or child."""

    def __init__(self, resolve: Callable[[], tuple[str, str] | None], extra: Callable[[str], Mapping] | None = None):
        self._resolve, self._extra = resolve, extra

    def on_start(self, span, parent_context=None) -> None:
        try:
            found = self._resolve()
        except Exception as e:
            warn_limited("trace call resolve", e)
            return
        if not found:
            return
        try:
            more = self._extra(found[1]) if self._extra else {}
        except Exception as e:
            warn_limited("trace span extra ids", e)
            more = {}
        attrs = call_attributes(*found) | call_tags(found[1], more.get("synapse.flow.engine", ""))
        if AGENT_KEY in (span.attributes or {}):
            del attrs[AGENT_KEY]
        span.set_attributes(attrs)
        try:
            span.set_attributes({k: v for k, v in more.items() if k not in (span.attributes or {})})
        except Exception as e:
            warn_limited("trace span extra ids", e)


_WORD = patterns._WORD
_LAST4 = re.compile(rf"(\bending\s+)(?:\d{{4}}(?!\d)|{_WORD}(?:[\s,.-]+{_WORD}){{3}}\b)", re.I)


# call id -> the policy words the worker last screened that call with (workers.common.remember_policy); None: the default
_CALL_VOCAB: dict[str, Vocab | None] = {}
CALL_VOCAB_MAX = 64
# the words of the call whose span MaskingExporter._copy is masking, read by mask_text, _mask_leaves and _strict; unset: the default
_VOCAB: ContextVar[Vocab | None] = ContextVar("synapse_trace_vocab", default=None)


def _call_cue() -> re.Pattern:
    return v.cue if (v := _VOCAB.get()) else _CUE


def note_call_vocab(call_id: str, vocab: Vocab | None) -> None:
    """Keep the call's policy words for its spans' export; the oldest call is forgotten past CALL_VOCAB_MAX."""
    if call_id not in _CALL_VOCAB and len(_CALL_VOCAB) >= CALL_VOCAB_MAX:
        _CALL_VOCAB.pop(next(iter(_CALL_VOCAB)), None)
    _CALL_VOCAB[call_id] = vocab


# call id -> the caller identity that call holds in this process (note_call_identity): names, phones, emails from its verified
# record and its tools' results, and names its caller gave after a cue. Refreshed on each note; the least recent call goes past the cap.
_CALL_IDENT: "OrderedDict[str, _identity.Known]" = OrderedDict()
CALL_IDENT_MAX = 256
_ident_lock = threading.Lock()  # a note from the loop and a cue name learned on the export thread never lose each other
# calls pushed out past the cap: what they knew is gone, so their content is withheld, never exported as a never-noted call's
_EVICTED: "OrderedDict[str, None]" = OrderedDict()
EVICTED_MAX = 4096
_EVICTED_KNOWN = _identity.Known(broken=True)
# the text being masked is the caller's (a transcript key, or a message whose role is user): only there may a cue teach a name
_CALLER_TEXT: ContextVar[bool] = ContextVar("synapse_trace_caller_text", default=False)
CALLER_KEYS = frozenset({"lk.pii.user_input", "lk.pii.user_transcript", "lk.pii.input_text"})
# call-state's verified identity of a call, on the responses to the worker's own call-state requests (base64 JSON). The worker's
# export map alone reads it: never the record, the prompt or the chat context
IDENTITY_HEADER = "X-Synapse-Export-Identity"
END_GRACE_S = 30.0  # an ended call's identity stays this long, for its spans still in the export queue; then they are withheld
_ENDING: dict[str, float] = {}
# the call whose span MaskingExporter._copy is masking; unset (a log line, a span with no call): every call's identity applies
_IDENT_CALL: ContextVar[str | None] = ContextVar("synapse_trace_ident_call", default=None)
IDENTITY_FLAG = "SYNAPSE_TRACE_MASK_IDENTITY"
_ident_off_warned: set[str] = set()


def identity_masking(env: Mapping[str, str] = os.environ) -> bool:
    """On unless the flag is exactly 0: a typo keeps the mask on."""
    return env.get(IDENTITY_FLAG, "1").strip() != "0"


def warn_identity_off(call_id: str = "") -> None:
    """Loud, at provider start and once per call, while the flag turns the identity mask off."""
    if identity_masking() or call_id in _ident_off_warned:
        return
    if len(_ident_off_warned) >= 1024:
        _ident_off_warned.clear()
    _ident_off_warned.add(call_id)
    log.warning("%s=0: caller names and contact details reach Langfuse unmasked%s", IDENTITY_FLAG, " on this call" if call_id else "")


def note_call_identity(call_id: str, items, learned: bool = False) -> None:
    """Add (kind, value) pairs (kind: name, phone, email, postcode, dob, address, or "" to guess) to what the call's export masks.
    Never raises: if the items cannot be read (None: the source failed), the call is marked so its caller text is withheld from export."""
    if not call_id:
        return
    with _ident_lock:  # the old entry stays in place until the new one replaces it: no moment with no mask
        _purge_ended()
        old = _CALL_IDENT.get(call_id) or (_EVICTED_KNOWN if call_id in _EVICTED else _identity.Known())
        try:
            if items is None:
                raise ValueError("identity source unreadable")
            known = old.add(list(items), learned)
        except Exception as e:
            known = old.marked_broken()  # what the call knew still masks; its content is withheld from now on
            warn_limited("trace identity note", e)
        _CALL_IDENT[call_id] = known
        _CALL_IDENT.move_to_end(call_id)
        while len(_CALL_IDENT) > CALL_IDENT_MAX:
            _EVICTED[_CALL_IDENT.popitem(last=False)[0]] = None
        while len(_EVICTED) > EVICTED_MAX:
            _EVICTED.popitem(last=False)


def _purge_ended() -> None:
    """Under _ident_lock: an ended call past its grace leaves the map for the evicted set, so its late spans are withheld."""
    now = time.monotonic()
    for cid in [c for c, at in _ENDING.items() if at <= now]:
        del _ENDING[cid]
        if _CALL_IDENT.pop(cid, None) is not None:
            _EVICTED[cid] = None


def forget_call_identity(call_id: str) -> None:
    """The call ended: its identity goes after END_GRACE_S."""
    with _ident_lock:
        _ENDING[call_id] = time.monotonic() + END_GRACE_S
        _purge_ended()


def identity_header(call_id: str) -> str | None:
    """The call's identity as IDENTITY_HEADER's value, None when there is none. Never raises: a failure sends nothing."""
    try:
        k = _CALL_IDENT.get(call_id)
        if k is None or not (k.items or k.broken):
            return None
        return base64.b64encode(json.dumps({"items": sorted(k.items), "broken": k.broken}).encode()).decode()
    except Exception as e:
        warn_limited("trace identity header", e)
        return None


def note_identity_header(call_id: str, value: str | None) -> None:
    """The worker's side of IDENTITY_HEADER. A value that does not read marks the call broken, so its content is withheld."""
    if not value or not call_id:
        return
    try:
        doc = json.loads(base64.b64decode(value, validate=True))
        items = [(k, v) for k, v in doc["items"] if isinstance(k, str) and isinstance(v, str)]
        broken = doc.get("broken") is True
    except Exception as e:
        warn_limited("trace identity header", e)
        items, broken = None, False
    note_call_identity(call_id, items)
    if broken:
        note_call_identity(call_id, None)


def note_result_identity(call_id: str, result) -> None:
    """A tool result's identity fields (name, email, phone, ...), as the model saw them, join the call's export mask."""
    try:
        fields = _identity.identity_fields(result)
    except Exception as e:
        warn_limited("trace identity fields", e)
        fields = None  # unreadable: the call's export withholds its caller text
    if fields is None or fields:
        note_call_identity(call_id, fields)  # None marks the call broken


def _known() -> list[_identity.Known]:
    cid = _IDENT_CALL.get()
    if cid is None:  # a broken call withholds its own spans, not every line of the process
        with _ident_lock:
            return [k for k in _CALL_IDENT.values() if not k.broken]
    with _ident_lock:  # a call still exporting is the most recent: reads refresh, so the cap drops an idle call
        _purge_ended()
        if (k := _CALL_IDENT.get(cid)) is not None:
            _CALL_IDENT.move_to_end(cid)
            return [k]
        return [_EVICTED_KNOWN] if cid in _EVICTED else []


def _mask_identity(text: str) -> str:
    """Caller names and contact details: the call's known strings, then the cue and shape patterns. A name a cue caught joins
    the call's known strings, so its later uncued mentions are masked too. Raises when the call's identity is unreadable."""
    if not identity_masking():
        return text
    # read as the known strings were stored: full-width and zero-width forms of a name are the name
    text, learned = _identity.mask_identity(_normalise(text), _known())
    if learned and _CALLER_TEXT.get() and (cid := _IDENT_CALL.get()):
        note_call_identity(cid, [("name", n) for n in learned], learned=True)
    return text


def known_only(value):
    """A value exported as written (an id, a label): only the call's own known strings are taken out of it."""
    if not isinstance(value, str) or not identity_masking():
        return value
    try:
        masked = _normalise(value)
        for k in _known():
            masked = k.mask(masked)
        return value if masked == _normalise(value) else masked
    except Exception as e:
        warn_limited("trace identity plain", e)
        return WITHHELD


def mask_text(text: str, bare: bool = True, dates: bool = False) -> str:
    """The chain, in order: redact_secrets (tokens, keys, ids), the whole guard mask library (mask_all: email, sort code, phone,
    NI number; before redact_keypad, so an email's digits are not cut out of it), redact_keypad (a run of 4 or more digits, number words,
    doubles, dashes and spaces of any kind is withheld, and every number on a line that names a secret: pin, cvv, otp),
    mask_digits (card numbers, a PIN after "pin"; not mask_output, which would turn digit words into "ending ..."), _LAST4
    (a card's last four after "ending", in digits or words), then the digit-word rule below (a long run of digit words). A
    year or an amount in content text is withheld too: failing safe costs a masked year. A value an agent hides from the caller
    must not reach Langfuse readable, and an agent's own extra masks are a subset of the library, so none needs its profile here."""
    out = _chain(text, bare, dates, "first")
    # the identity patterns must never let a digit run through that the masker alone withholds (an "@" or "." inside a
    # separator-split run can read as an email and cut the run under the keypad threshold): then identity runs after the keypad
    if identity_masking() and (n := _digit_count(out)):
        base = _digit_count(_chain(text, bare, dates, None))
        if n > base and _digit_count(out := _chain(text, bare, dates, "after")) > base:
            raise _identity.IdentityUnavailable  # withheld by the caller, never exported with the extra digits
    return out


def _digit_count(text: str) -> int:
    return sum(c.isdigit() for c in text)


def _chain(text: str, bare: bool, dates: bool, identity: str | None) -> str:
    """mask_text's chain; identity: "first" (before the library, so an email reads [email]), "after" (after the keypad rule) or None."""
    v = _VOCAB.get()  # the span's call policy words (MaskingExporter._copy); None: the default
    text = redact_secrets(text)  # secrets first, so the phone pattern cannot cut into a hex token
    text = mask_all(_mask_identity(text) if identity == "first" else text)
    text = redact_keypad(text, v.min_digits if v else 4, bare=bare, dates=dates, vocab=v)
    if identity == "after":
        text = _mask_identity(text)
    text = _LAST4.sub(r"\1[last four masked]", mask_digits(text))

    def mask(m: re.Match) -> str:
        items = list(_ITEM_RE.finditer(m.group()))
        if sum(_weight(i.group()) for i in items) < 8 or not any(not i.group()[0].isdigit() for i in items):
            return m.group()
        keep, start = 0, len(items)
        while start and keep + _weight(items[start - 1].group()) <= 4:
            start -= 1
            keep += _weight(items[start].group())
        return "[number masked]" + (" " + m.group()[items[start].start():] if start < len(items) else "")
    return _RUN.sub(mask, text)


# Default-deny: only these keys are exported as written (ids, counts, model names, timings, our own synapse.* spans, which
# carry ids and counts only). Every other string value is masked, so a key livekit or a library adds later is covered
# without being known here. The call, trace and span ids must be listed by key: masked as text they would be rewritten.
PLAIN_KEYS = frozenset({
    AGENT_KEY, "langfuse.session.id", "langfuse.observation.type", "langfuse.observation.completion_start_time",
    "gen_ai.conversation.id", "gen_ai.operation.name", "gen_ai.request.model", "gen_ai.response.model", "gen_ai.response.id",
    "gen_ai.response.time_to_first_chunk", "gen_ai.system", "gen_ai.provider.name", "gen_ai.agent.name", "gen_ai.agent.version", "gen_ai.token.type",
    "gen_ai.output.type", "gen_ai.tool.name", "gen_ai.tool.type", "gen_ai.tool.call.id", "exception.type", "error.type",
    "service.name",
    "lk.agent_name", "lk.parent_generation_id", "lk.generation_id", "lk.generation_count", "lk.speech_id", "lk.e2e_latency",
    "lk.llm_metrics", "lk.tts_metrics", "lk.stt_metrics", "lk.realtime_model_metrics", "lk.response.ttft", "lk.retry_count",
    "lk.interrupted", "lk.participant_id", "lk.room_sid", "lk.track_sid", "lk.room_name", "lk.job_id",
    "lk.provider_request_ids", "lk.transcript_confidence", "lk.cloud_agent_id", "lk.deployment_id", "lk.dispatch_id",
    "lk.function_tool.id", "lk.function_tool.name", "lk.input.base_span_id", "lk.keyterms.count",
    "lk.pre_connect_audio.duration", "lk.room.remote_participant_count",
    "lk.end_of_turn_delay", "lk.transcription_delay", "lk.on_user_turn_completed_delay", "lk.response.ttfb",
    "synapse.outcome", "synapse.refusal_reason", "synapse.llm_fallback", "synapse.knowledge.gate_score",
    "synapse.knowledge.tag", "synapse.knowledge.passages", "synapse.knowledge.call_id", "synapse.knowledge.agent",
    "synapse.flow", "synapse.flow.step", "synapse.flow.event", "synapse.flow.via",
    # a request's method, route template (never the raw path: _TraceRequests._finish) and status code
    "http.request.method", "http.route", "http.response.status_code",
    # livekit's closed labels: an agent class, a participant kind, a close reason, a tool's error flag
    "lk.agent_label", "lk.previous_agent_label", "lk.participant_kind", "lk.close_reason", "lk.function_tool.is_error"})
PLAIN_PREFIXES = ("gen_ai.usage.", "lk.blocking.", "lk.eou.", "lk.job.", "lk.interruption.", "lk.rpc.",
                  "lk.amd.", "lk.speech.")


# The turn spans and their stages (workers.turn_trace, fed by log_turn_metrics): exact keys, each with the one shape its value may take. Anything
# else under synapse.turn., or a value of the wrong shape, is withheld. "num": a number or a list of them.
_CODE = re.compile(r"[A-Za-z0-9_]{1,40}")
TURN_KEYS: dict[str, "re.Pattern[str] | str"] = {
    **dict.fromkeys(("transcription_delay", "end_of_turn_delay", "on_user_turn_completed_delay", "llm_node_ttft", "tts_node_ttfb", "e2e_latency",
                     "llm_retries", "llm_errors_more", "llm_deadline", "output_filtered", "stt_s", "llm_ttft_s", "tts_ttfb_s", "first_audio_s",
                     "end_of_turn_s", "input_tokens", "cache_read_tokens", "cache_creation_tokens", "output_tokens", "cost_usd"), "num"),
    "role": re.compile(r"user|assistant|system|developer"), "line": re.compile(r"[a-z][a-z0-9_]{0,39}"),
    "model": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,79}"), "llm_errors": "codes", "memory_reads": "counts",
    # the turn span and its stage spans (workers.turn_trace): "flag" is a bool
    **dict.fromkeys(("index", "stages_more", "eot.delay_s", "eot.probability", "eot.threshold", "first_token_s", "total_s", "ttfb_s",
                     *(f"latency.{k}" for k in ("e2e_server", "eot", "stt", "turn_hook", "llm1", "llm2", "tts_ttfb", "tool",
                                                "handoff_span", "transfer_line_gap", "new_agent_gap", "filler_silence"))), "num"),
    **dict.fromkeys(("eot.ceiling_hit", "interrupted", "answer", "cancelled", "flagged"), "flag"),
    "class": re.compile(r"opening|no_tool|tool|knowledge|handoff"), "eot.source": re.compile(r"model|silence"),
    "output": re.compile(r"clause|held|dropped"),
    # built from closed labels, agent ids and numbers (TurnTrace._summary); a run of four digits is never one of those
    "summary": re.compile(r"(?!.*\d{4})[a-z0-9_ .>]{1,240}")}


def _turn_value_ok(key: str, v) -> bool:
    shape = TURN_KEYS.get(key.removeprefix("synapse.turn."))
    num = lambda x: isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x) and x >= 0
    if shape == "num":
        return num(v) or isinstance(v, list | tuple) and all(map(num, v))
    if shape == "flag":
        return type(v) is bool
    if shape == "codes":
        return isinstance(v, list | tuple) and all(isinstance(x, str) and _CODE.fullmatch(x) for x in v)
    if shape == "counts":   # a JSON object of memory kind to count, never an id
        try:
            d = json.loads(v) if isinstance(v, str) else None
        except ValueError:
            return False
        return isinstance(d, dict) and all(isinstance(k, str) and _CODE.fullmatch(k) and isinstance(n, int) and not isinstance(n, bool) for k, n in d.items())
    return isinstance(shape, re.Pattern) and isinstance(v, str) and bool(shape.fullmatch(v))


# Demo-moment spans (escalation, handoff, filler): exact keys only. These namespaces are NOT covered by the "synapse." prefix
# above, so a key added here by mistake or by a later change is masked on export, and emit_span drops it before that.
SPAN_KEYS = frozenset({
    "synapse.esc.id", "synapse.esc.event", "synapse.esc.state", "synapse.esc.mode", "synapse.esc.routing_mode",
    "synapse.esc.reason", "synapse.esc.route_reason", "synapse.handoff.from", "synapse.handoff.to",
    "synapse.filler.line", "synapse.filler.step", "synapse.filler.delay_s",
    "synapse.cost.turn_usd", "synapse.cost.call_usd", "synapse.tool.name", "synapse.tool.outcome", "synapse.tool.latency_s",
    "synapse.tool.kind", "synapse.tool.reason", "synapse.tool.attempts", "synapse.prompt.id", "synapse.prompt.version", "synapse.prompt.sha", "synapse.flow",
    "synapse.flow.engine", "synapse.flow.graph", "synapse.flow.node", "synapse.flow.node_status", "synapse.flow.node_ms",
    "synapse.flow.lg_step", "synapse.flow.agent", "synapse.flow.model", "synapse.context.before_tokens", "synapse.context.dropped_lines", "synapse.context.reason",
    "synapse.guard.verdict", "synapse.guard.check", "synapse.guard.slot.class", "synapse.guard.slot.tool", "synapse.guard.slot.param",
    "synapse.guard.slot.decision", "synapse.guard.slot.digits", "synapse.guard.slot.policy_version",
    "synapse.observer.value", "synapse.observer.error", "synapse.knowledge.status", "synapse.knowledge.search_from",
    "synapse.knowledge.searches",
    # Langfuse's trace and release labels (trace_labels, call_tags, set_call): checked here too, so a wrong value is withheld
    RELEASE_KEY, ENVIRONMENT_KEY, TAGS_KEY, TRACE_NAME_KEY})
_MOMENT_LABELS = ("synapse.tool.outcome", "synapse.tool.kind", "synapse.tool.reason", "synapse.guard.verdict", "synapse.flow.node_status",
                  "synapse.handoff.from", "synapse.handoff.to")
STRICT_PREFIXES = ("synapse.esc.", "synapse.handoff.", "synapse.filler.", "synapse.cost.", "synapse.tool.", "synapse.prompt.", "synapse.context.",
                   "synapse.guard.")
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
_AGENT_ID = re.compile(r"[a-z][a-z0-9_]{0,39}")  # an agent: the studio's names and livekit's snake-case class ids, or "none"
# value shape per SPAN_KEYS key (a regex), None = a registered audit reason, a key not here takes numbers only
_SHAPE = {"synapse.esc.id": re.compile(r"[0-9a-f]{12}"), "synapse.esc.event": _NAME, "synapse.esc.state": _NAME,
          "synapse.esc.mode": _NAME, "synapse.esc.routing_mode": _NAME, "synapse.esc.reason": None, "synapse.context.reason": None,
          "synapse.esc.route_reason": None, "synapse.handoff.from": _AGENT_ID, "synapse.handoff.to": _AGENT_ID,
          "synapse.filler.line": re.compile(r"(?:first|step)\.\d{1,3}"), "synapse.tool.name": re.compile(r"[a-z][a-z0-9_]{0,39}"),
          "synapse.tool.outcome": re.compile(r"ok|success|refused|error|unavailable|unknown"),
          "synapse.tool.kind": re.compile(r"lookup|bank_action|session|memory|knowledge|connector|control"), "synapse.tool.reason": None, "synapse.prompt.id": re.compile(r"[a-z][a-z_]{0,31}"),
          "synapse.prompt.version": re.compile(r"v[0-9]{3}"), "synapse.prompt.sha": re.compile(r"[0-9a-f]{64}"),
          "synapse.flow": re.compile(r"[A-Za-z0-9_.-]{1,64}@v[0-9]{3}"),
          "synapse.flow.engine": re.compile(r"direct|langgraph"), "synapse.flow.graph": re.compile(r"pause|resume|resync|mismatch|failed"),
          # one graph node run (callstate.graphhost.NodeRecord): the node of a flow step, never its state delta
          "synapse.flow.node": re.compile(r"[a-z][a-z0-9_]{0,23}__(?:enter|wait)"),
          "synapse.flow.node_status": re.compile(r"done|waiting|failed"), "synapse.flow.agent": re.compile(r"[a-z][a-z_]{0,31}"),
          "synapse.flow.model": re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}"),  # the model id the worker ran the step on
          "synapse.guard.verdict": re.compile(r"allow|lock|escalate"),
          "synapse.guard.check": re.compile("|".join(sorted({"screen", "injection", "other", *RULE_IDS}))),
          # one slot decision (guard.slots): ids and a closed decision, a count of digits, never the value
          "synapse.guard.slot.class": re.compile(r"[a-z][a-z0-9_]{0,39}"), "synapse.guard.slot.tool": re.compile(r"[a-z][a-z0-9_]{0,39}"),
          "synapse.guard.slot.param": re.compile(r"[a-z][a-z0-9_]{0,39}"),
          "synapse.guard.slot.decision": re.compile(r"pass|blocked:[a-z_]{1,32}"), "synapse.guard.slot.policy_version": re.compile(r"v[0-9]{3}"),
          # an observer's closed reading (control.engine: a label, risk, verdict, action or review score) and its error code
          "synapse.observer.value": re.compile(r"[a-z0-9_]{1,32}"), "synapse.observer.error": _NAME,
          # a knowledge reply's status code (workers.knowledge_record._record)
          "synapse.knowledge.status": re.compile(r"[a-z_]{1,32}"),
          # where a knowledge search started (workers.knowledge_search.prefetch): the final transcript, the commit, the turn, the reply
          "synapse.knowledge.search_from": re.compile(r"transcript|commit|turn|reply"),
          # a commit (short or full; one with a letter, so a run of digits is never exported) or "unknown"; a closed environment
          RELEASE_KEY: re.compile(r"(?=[0-9]*[a-f])[0-9a-f]{7,40}|unknown"), ENVIRONMENT_KEY: re.compile(r"stack|demo|test"),
          TRACE_NAME_KEY: re.compile(r"call|chat")}
_TAG = re.compile(r"(?:agent|engine|models|speech):[a-z][a-z0-9_]{0,39}")  # each of TAGS_KEY's values
_NUMERIC = frozenset({"synapse.esc.routing_mode", "synapse.filler.step", "synapse.filler.delay_s", "synapse.cost.turn_usd",
                      "synapse.cost.call_usd", "synapse.tool.latency_s", "synapse.tool.attempts",
                      "synapse.context.before_tokens", "synapse.context.dropped_lines", "synapse.flow.node_ms",
                      "synapse.flow.lg_step", "synapse.guard.slot.digits", "synapse.knowledge.searches"})
_DIGITS = re.compile(r"(?=(?:\D*\d){4})[\d\W_]+")


def _span_value_ok(key: str, v) -> bool:
    if key == TAGS_KEY:
        return isinstance(v, list | tuple) and bool(v) and all(isinstance(t, str) and _TAG.fullmatch(t) for t in v)
    if isinstance(v, bool | int | float):
        return key in _NUMERIC and not isinstance(v, bool) and math.isfinite(v) and v >= 0
    if not isinstance(v, str) or key not in _SHAPE:
        return False
    if (shape := _SHAPE[key]) is None:
        from synapse.audit.reasons import registered
        return bool(registered(v))
    return bool(shape.fullmatch(v))


def _is_content(key: str) -> bool:
    if key in CONTENT_KEYS or is_pii_attribute(key):
        return True
    if key.startswith(STRICT_PREFIXES):
        return key not in SPAN_KEYS
    return not (key in PLAIN_KEYS or key.startswith(PLAIN_PREFIXES))


def _mask_status(status: Status, call_id: str = "") -> Status:
    # an exception text can quote the caller; OTel and LiveKit put it in the status description
    if not status.description:
        return status
    return Status(status.status_code, _mask_value(status.description, call_id))


WITHHELD = "[content withheld]"

# A tool's result leaves for Langfuse only when its ToolSpec is data_class public; a studio tool's, field by field (its spec's
# `shown`). It rides the tool span and the next model request's history; a personal, unknown or unnamed tool's result is withheld in each.
TOOL_RESULT_KEYS = ("lk.pii.function_tool.output", "gen_ai.tool.call.result")
_HISTORY_KEYS = ("gen_ai.input.messages", "lk.pii.chat_ctx")
_RESULT_PARTS = {"tool_call_response": "response", "function_call_output": "output"}
log = logging.getLogger(__name__)
_public: frozenset[str] | None = None
# the connector tools this process last offered whose owner-declared data_class is public (workers.connector_tools sets it
# at each offer); a tool never offered here is unknown, so withheld
_public_connectors: frozenset[str] = frozenset()
# the studio tools (http, sql, mcp) the agent last built here, with their pinned specs (workers.mcp_tools.make_tools): a spec
# with every field public passes whole, one with some public fields shows those
_studio: dict[str, "OpSpec"] = {}


def set_public_connector_tools(names) -> None:
    global _public_connectors
    _public_connectors = frozenset(names)  # replaced whole: the export thread reads either the old set or the new one


def set_studio_tools(specs: dict[str, "OpSpec"]) -> None:
    global _studio
    _studio = dict(specs)  # replaced whole, as above


def public_tool(name: str) -> bool:
    """May this tool's result be shown (Langfuse, the console's Explain)? Only a data_class public tool's."""
    return name in _public_tools()


def _public_tools() -> frozenset[str]:
    """The built-in tools whose spec says public, and the public connector tools offered in this process.
    Imported on first use: call-state imports this module early, and the specs pull in the studio catalogue."""
    global _public
    if _public is None:
        try:
            from synapse.tools.spec import builtin_specs
            _public = frozenset(n for n, s in builtin_specs().items() if s.data_class == "public")
        except Exception as e:  # the specs cannot be read: every result is withheld, and the next call tries again
            log.error("tool specs unavailable for trace export: %s", type(e).__name__)
            return frozenset()
    return _public | _public_connectors | frozenset(n for n, s in _studio.items() if s.public)


def _result_shown(name, value):
    """A tool's result as it may leave: whole when the tool is public; a studio tool with public fields, only those (spec.shown);
    anything else withheld."""
    if name in _public_tools():
        return value
    if isinstance(value, str) and (spec := _studio.get(name)) is not None and spec.public_fields:
        try:
            shown = spec.shown(json.loads(unquote(value, "tool_result")))
        except ValueError:
            return WITHHELD
        if shown is not None:
            return json.dumps(shown, ensure_ascii=False)
    return WITHHELD


def _history_without_results(text: str) -> str:
    """The history JSON with each non-public tool result withheld; text that does not parse is withheld whole."""
    try:
        doc = json.loads(text)
        items = doc.get("items") if isinstance(doc, dict) else [p for m in doc if isinstance(m, dict) for p in m.get("parts") or []]
        names = {i.get("id") or i.get("call_id"): i.get("name") for i in items if i.get("type") in ("tool_call", "function_call")}
        results = [i for i in items if i.get("type") in _RESULT_PARTS]
    except Exception as e:  # fail closed: any shape we cannot read is withheld whole
        warn_limited("trace history parse", e)
        return WITHHELD
    if not results:
        return WITHHELD
    for r in results:
        k = _RESULT_PARTS[r["type"]]
        r[k] = _result_shown(r.get("name") or names.get(r.get("id") or r.get("call_id")), r.get(k))
    return json.dumps(doc)


def _drop_slot_extra(node) -> None:
    """In place: the guard's slot_* extras (the raw identifier a turn passed) leave no history export, whatever its length."""
    if isinstance(node, dict):
        if isinstance(extra := node.get("extra"), dict):
            for k in [k for k in extra if k.startswith("slot_")]:
                del extra[k]
        for v in node.values():
            _drop_slot_extra(v)
    elif isinstance(node, list):
        for v in node:
            _drop_slot_extra(v)


def _history_without_slot_extra(text: str) -> str:
    if "slot_" not in text:
        return text
    try:
        doc = json.loads(text)
        _drop_slot_extra(doc)
        return json.dumps(doc)
    except ValueError:  # not JSON: the masker reads it as text
        return text


def _without_results(attrs: Mapping | None) -> Mapping | None:
    if not attrs:
        return attrs
    out = dict(attrs)
    if any(k in out for k in TOOL_RESULT_KEYS):
        name = out.get("lk.function_tool.name") or out.get("gen_ai.tool.name")
        out |= {k: _result_shown(name, out[k]) for k in TOOL_RESULT_KEYS if k in out}
    for k in _HISTORY_KEYS:
        if isinstance(v := out.get(k), str):
            out[k] = v = _history_without_slot_extra(v)
        if isinstance(v, str) and any(t in v for t in _RESULT_PARTS):
            out[k] = _history_without_results(v)
    return out
_ESCAPE = re.compile(r"\\u([0-9a-fA-F]{4})|\\([nrt/\"\\])")
_ESCAPED = {"n": "\n", "r": "\r", "t": "\t"}


def _unescape(text: str) -> str:
    """The common JSON escapes read back, so text that is not valid JSON (cut at 1024 characters, two objects in a row)
    cannot hide a PIN behind `\\u00a0` or `\\n`."""
    return _ESCAPE.sub(lambda m: chr(int(m.group(1), 16)) if m.group(1) else _ESCAPED.get(m.group(2), m.group(2)), text)


def _mask_json_or_text(value: str) -> str:
    """livekit writes content as JSON text: `\\n`, `\\u00a0` and `\\u2013` inside it hide a PIN from the digit rules. Decode,
    mask every leaf (a string leaf that is itself JSON, such as tool arguments, again), encode; text that does not
    parse, or nests too deeply, is read back from its escapes and masked as text."""
    if value.lstrip()[:1] in ("{", "[", '"'):
        try:
            return json.dumps(_mask_leaves(json.loads(value)))
        except (ValueError, RecursionError):
            pass
    return mask_text(_unescape(value))


def _is_number(node) -> bool:
    return isinstance(node, int | float) and not isinstance(node, bool)


def _digit_scalars(node: list) -> list[str] | None:
    """Every scalar of a list, nested lists included, as text, when all of them are numbers or digit strings; else None."""
    out: list[str] = []
    for n in node:
        if isinstance(n, list):
            if (inner := _digit_scalars(n)) is None:
                return None
            out += inner
        elif _is_number(n) or (isinstance(n, str) and n.isdecimal()):
            out.append(str(n))
        else:
            return None
    return out


def _key_words(key: str) -> str:
    """A JSON key as words, so the guard's cue list applies: "security_code" and "securityCode" read as "security code"."""
    return re.sub(r"[_.\-]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", key))


def _cued(text: str) -> str:
    """A leaf under a cue key: masked as the line "pin <text>" is, so every number in it goes."""
    return mask_text("pin " + text, dates=True)[4:]


def _mask_leaves(node, cue=False):
    """`cue`: an enclosing key (pin, cvv, otp, ...) names a secret, so every number below it is withheld, as in text."""
    if isinstance(node, str):
        out = _mask_json_or_text(node)
        return _cued(out) if cue else out
    if _is_number(node):
        text = str(node)
        masked = _cued(text) if cue else mask_text(text, bare=False)
        return masked if masked != text else node
    if isinstance(node, list):
        if (digits := _digit_scalars(node)) and (masked := mask_text(joined := " ".join(digits), bare=False)) != joined:
            return masked
        return [_mask_leaves(n, cue) for n in node]
    if isinstance(node, dict):
        # a message's role says whose words are below it: only the caller's (user) may teach the call a name
        token = _CALLER_TEXT.set(node["role"] == "user") if isinstance(node.get("role"), str) else None
        try:
            return {mask_text(k) if isinstance(k, str) else k:
                    _mask_leaves(v, cue or (isinstance(k, str) and bool(_call_cue().search(_key_words(k))))) for k, v in node.items()}
        finally:
            if token is not None:
                _CALLER_TEXT.reset(token)
    return node


# The exporter's own cue windows (not the transcript's): a PIN said in pieces across spans of one call is masked piece by piece.
trace_cues = _CueState()


def _strict(call_id: str, text: str) -> bool:
    return bool(call_id) and trace_cues.step(call_id, _unescape(text), _VOCAB.get())


def _mask_value(v, call_id: str = ""):
    try:
        if isinstance(v, str):
            strict = _strict(call_id, v)
            return _cued(_mask_json_or_text(v)) if strict else _mask_json_or_text(v)
        if isinstance(v, bytes):
            text = v.decode("utf-8", "replace")
            return mask_text(_unescape(text), bare=not _strict(call_id, text))
        if isinstance(v, list | tuple):
            return type(v)(_mask_value(i, call_id) for i in v)
        if _is_number(v):
            text = str(v)
            masked = _cued(text) if _strict(call_id, text) else mask_text(text, bare=False)
            return masked if masked != text else v
    except Exception as e:  # never export the raw value and never lose the batch: this one value is withheld
        warn_limited("trace value mask", e)
        return WITHHELD
    return v


# A knowledge answer's own timings and counts (workers.knowledge_record._record, knowledge.app) and livekit's first-frame delay: a
# number under one of these keys is a measure, never caller text, so it is not read as a card number. Any other numeric key stays masked.
_MEASURE_KEYS = frozenset({"lk.first_frame_delay"} | {f"synapse.knowledge.{k}" for k in (
    "stage_search_sent_ms", "stage_ground_returned_ms", "stage_model_request_ms", "stage_first_token_ms", "stage_first_release_ms", "stage_end_ms",
    "first_text_ms", "total_ms", "provider_ms", "wait_ms", "end_of_turn_wait_ms", "ack_at_ms", "tokens_input", "tokens_cache_read", "tokens_cache_creation", "tokens_output",
    "dropped", "dropped_figure", "model_calls", "top_k")})


def _is_measure(key: str, v) -> bool:
    return isinstance(v, bool | int | float) and (isinstance(v, bool) or math.isfinite(v)) and key in _MEASURE_KEYS


# plain keys whose value is an id or a closed label, never caller text: kept even when the call's identity is unreadable, so a
# broken call keeps its Langfuse session, type and model
_ID_KEYS = frozenset({"langfuse.session.id", "gen_ai.conversation.id", "langfuse.observation.type", "langfuse.observation.completion_start_time",
                      "gen_ai.request.model", "gen_ai.response.model", "gen_ai.response.id", "gen_ai.operation.name", "gen_ai.system",
                      "gen_ai.provider.name", "gen_ai.token.type", "gen_ai.output.type", "service.name"})


def _mask(attrs: Mapping | None, call_id: str = "") -> dict:
    out = {}
    for k, v in (attrs or {}).items():
        if _is_measure(k, v):
            out[k] = v
        elif k in SPAN_KEYS:
            out[k] = v if _span_value_ok(k, v) else WITHHELD
        elif k.startswith("synapse.turn."):
            out[k] = v if _turn_value_ok(k, v) else WITHHELD
        elif _is_content(k):
            token = _CALLER_TEXT.set(k in CALLER_KEYS)
            try:
                out[k] = _mask_value(v, call_id)
            finally:
                _CALLER_TEXT.reset(token)
        elif k.startswith("synapse.") and isinstance(v, str) and _DIGITS.fullmatch(v):
            out[k] = WITHHELD
        else:
            out[k] = v if k in _ID_KEYS else known_only(v)
    return out


# livekit opens three spans per model request; Langfuse prices any span with a model, so only `llm_request` keeps the
# model and the usage (llm_node and the retry attempt are plain spans), or each request is counted twice. A model that
# wraps another (the step guard, livekit's fallback adapter) opens its own span: it names itself with a name from here, so
# the one request the inner model makes stays the only generation.
DELEGATING_LLM_SPAN = "llm_step_guard"
_NOT_GENERATIONS = frozenset({"llm_node", "llm_request_run", "llm_fallback_adapter", DELEGATING_LLM_SPAN})
_FREE_MODELS: frozenset[str] = frozenset()  # providers.registry.free_models: the voice generation of a local model costs 0
ZERO_COST = '{"input": 0, "output": 0, "total": 0}'


def use_free_models(models) -> None:
    """Langfuse has no price row for a local model id, so its voice generation would show a blank cost, not 0."""
    global _FREE_MODELS
    _FREE_MODELS = frozenset(models)


_GENERATION_ONLY = ("gen_ai.usage.", "gen_ai.response.", "gen_ai.request.", "gen_ai.provider.", "gen_ai.operation.", "gen_ai.output.")

# Langfuse reads a span's input and output from the first convention it finds, and langfuse.observation.input/output come
# first: set either and it reads no other key. So both are set together: each side the content the span carries (masked by
# _mask, read as Langfuse reads livekit's keys), else a summary of the keys exported as written. An empty value counts as none.
LF_INPUT, LF_OUTPUT = "langfuse.observation.input", "langfuse.observation.output"
_CONTENT_IN = ("gen_ai.input.messages", "lk.pii.input_text", "lk.pii.user_transcript", "lk.pii.chat_ctx")
_CONTENT_OUT = ("gen_ai.output.messages", "lk.pii.function_tool.output", "lk.pii.response.text", "lk.pii.response.function_calls")
_NONE = (None, "", "[]", "{}")
# a string that is a result (an outcome, verdict, state or code), not what the span ran on; every number is a result
_RESULT_KEY = re.compile(r"outcome|verdict|status|reason|state|error|value|cache|finish|interrupted|\.to$")


def _content(attrs: Mapping, keys: Sequence[str]):
    return next((v for k in keys if (v := attrs.get(k)) not in _NONE), None)


def _content_in(attrs: Mapping):
    if (v := _content(attrs, _CONTENT_IN)) is not None:
        return v
    instructions, said = attrs.get("lk.pii.instructions") or None, attrs.get("lk.pii.user_input") or None
    if instructions:  # an agent turn: its instructions and the caller's line, as Langfuse joins them
        return json.dumps([{"role": "system", "content": instructions}] + ([{"role": "user", "content": said}] if said else []))
    return said or _content(attrs, ("lk.pii.function_tool.arguments",))


def _shown(k: str, v) -> bool:
    """Exported as written by _mask: an id, code, count or label. Never a masked or withheld value; a number _mask let through
    (a masked one is a string) is exported as it is whatever its key."""
    if v == WITHHELD or k.startswith("langfuse.") and k != AGENT_KEY or k == "gen_ai.conversation.id":
        return False
    return k in SPAN_KEYS or k.startswith("synapse.turn.") or not _is_content(k) or isinstance(v, int | float)


def _with_io(name: str, status: Status, attrs: dict) -> dict:
    """attrs (already masked) with Langfuse's input and output set, unless it reads both from the content keys itself."""
    content_in, content_out = _content_in(attrs), _content(attrs, _CONTENT_OUT)
    if content_in is not None and content_out is not None:
        return attrs
    ins, outs = {}, {}
    for k, v in attrs.items():
        if _shown(k, v):
            result = not isinstance(v, str) or _RESULT_KEY.search(k)
            (outs if result else ins)["agent" if k == AGENT_KEY else k] = v
    # the side content fills leaves the whole summary to the other
    if content_in is not None:
        ins, outs = {}, ins | outs
    elif content_out is not None:
        ins, outs = ins | outs, {}
    dump = lambda d: json.dumps(d, default=str, sort_keys=True)
    return attrs | {LF_INPUT: content_in if content_in is not None else dump(ins or {"span": name}),
                    LF_OUTPUT: content_out if content_out is not None else
                    dump(outs | {"status": "error" if status.status_code is StatusCode.ERROR else "ok"})}


class MaskingExporter(SpanExporter):
    """Last line of defence: every string attribute and event value is masked before export unless its key is on the
    short PLAIN_KEYS / PLAIN_PREFIXES allowlist (ids, counts, model names). With allow_pii=True the framework hands this
    exporter the raw transcript and prompts; this is where they are masked, so the two go together."""

    def __init__(self, inner: SpanExporter, io: bool = True):
        """io=False: the span's Langfuse input and output are not set here (the collector builds them, transform/span_io)."""
        self._inner, self._io = inner, io

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            result = self._inner.export([self._copy(s) for s in sorted(spans, key=lambda s: s.start_time or 0)])
        except Exception as e:
            log.error("trace export raised %s: %d spans dropped", type(e).__name__, len(spans))
            return SpanExportResult.FAILURE
        if result is not SpanExportResult.SUCCESS:
            log.error("trace export failed: %d spans dropped", len(spans))
        return result

    def _copy(self, s: ReadableSpan) -> ReadableSpan:
        call_id = next((v for k in ("langfuse.session.id", "gen_ai.conversation.id") if isinstance(v := (s.attributes or {}).get(k), str) and v), "")
        token, ident = _VOCAB.set(_CALL_VOCAB.get(call_id)), _IDENT_CALL.set(call_id or None)  # no call: every call's identity
        warn_identity_off(call_id)
        try:
            return self._masked_copy(s, call_id)
        finally:
            _VOCAB.reset(token)
            _IDENT_CALL.reset(ident)

    def _masked_copy(self, s: ReadableSpan, call_id: str) -> ReadableSpan:
        events = tuple(Event(known_only(e.name), _mask(_without_results(e.attributes), call_id), e.timestamp) for e in s.events)
        attrs = _mask(_without_results(s.attributes), call_id)
        if s.name in _NOT_GENERATIONS:
            attrs = {k: v for k, v in attrs.items() if not k.startswith(_GENERATION_ONLY)}
            attrs["langfuse.observation.type"] = "span"
        elif s.name == "llm_request" and attrs.get("gen_ai.request.model") in _FREE_MODELS:
            attrs.setdefault("langfuse.observation.cost_details", ZERO_COST)
        status = _mask_status(s.status, call_id)
        return ReadableSpan(name=s.name, context=s.context, parent=s.parent, resource=s.resource,
                            attributes=_with_io(s.name, status, attrs) if self._io else attrs, events=events, links=s.links, kind=s.kind,
                            status=status, start_time=s.start_time, end_time=s.end_time,
                            instrumentation_scope=s.instrumentation_scope)

    def shutdown(self) -> None:
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def tls_files(url: str, env: Mapping[str, str], name: str) -> dict[str, str]:
    """The OTLP exporter's TLS arguments: none for plain http (refused under SYNAPSE_REQUIRE_TLS=1), else mutual TLS from
    TLS_CLIENT_DIR. urllib3 reads the files per new connection, so a renewal is picked up."""
    if not _check(url, env):
        return {}
    folder = env.get("TLS_CLIENT_DIR")
    if not folder:
        raise ValueError(f"TLS_CLIENT_DIR is required for an https {name}")
    return {"certificate_file": f"{folder}/ca.crt", "client_certificate_file": f"{folder}/tls.crt",
            "client_key_file": f"{folder}/tls.key"}


# a span with no sampled parent is dropped: in a process that owns no call root, a span outside a call's trace (livekit's
# job_entrypoint, a worker job with no traceparent, an observer line with no stored root) would be a session-only trace
UNDER_CALL = ParentBased(ALWAYS_OFF)


def make_provider(service: str, env: Mapping[str, str] = os.environ, roots: bool = True) -> TracerProvider | None:
    """roots=False: every process but call-state, which alone starts a call's trace; there a span exports only under it."""
    host = env.get("LANGFUSE_HOST", "")
    if not host:
        return None
    public = env.get("LANGFUSE_PUBLIC_KEY", "")
    secret = (s := secret_from_env("LANGFUSE_SECRET_KEY", env, required=False)) and s.reveal()
    if not public or not secret:
        raise ValueError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be set")
    headers = exporter_headers(public, secret)
    tls = tls_files(host, env, "LANGFUSE_HOST")
    # call-state: every span, whatever the parent or OTEL_TRACES_SAMPLER says: a call whose creation span is not sampled has
    # no trace id. Elsewhere UNDER_CALL, which OTEL_TRACES_SAMPLER cannot change either
    return _provider(service, ALWAYS_ON if roots else UNDER_CALL,
                     OTLPSpanExporter(endpoint=f"{host.rstrip('/')}/api/public/otel/v1/traces", headers=headers, timeout=5, **tls))


# The only span attributes the collector forwards to Langfuse (deploy/otel/collector.yaml, transform/span_keys; tests/test_otel_compose.py
# fails when the two lists differ): a Builder turn's and its generations', ids and counts only
COLLECTOR_SPAN_KEYS = frozenset({
    "langfuse.session.id", "gen_ai.conversation.id", "synapse.outcome", "langfuse.observation.type", "gen_ai.operation.name",
    "gen_ai.request.model", "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens",
    "gen_ai.usage.cache_write.input_tokens", "langfuse.observation.cost_details", RELEASE_KEY, ENVIRONMENT_KEY})
# The one value shape (a regex) of each string key above: the collector deletes a key whose value does not fit (deploy/otel/collector.yaml,
# transform/span_keys; tests/test_otel_compose.py fails when the two differ), so a token holder cannot forward free text, a cost or a model
# name the code never sends. The session is the studio chat id; the outcome is a turn's status or a generation's.
COLLECTOR_SPAN_SHAPES = {
    "langfuse.session.id": r"s[0-9a-f]{16}", "gen_ai.conversation.id": r"s[0-9a-f]{16}",
    "gen_ai.request.model": MODEL_ID.pattern, "synapse.outcome": "said|limit|unavailable|ended|ok|error|estimated",
    "gen_ai.operation.name": "chat", "langfuse.observation.type": "generation",
    "langfuse.observation.cost_details": r'\{"input": 0, "output": 0, "total": 0\}',
    # trace_labels' release and environment; RE2 has no lookahead, so the collector also lets an all-digit commit through
    RELEASE_KEY: r"[0-9a-f]{7,40}|unknown", ENVIRONMENT_KEY: _SHAPE[ENVIRONMENT_KEY].pattern}


def collector_provider(service: str, root: str, env: Mapping[str, str] = os.environ) -> TracerProvider | None:
    """Spans to the operators' collector, which alone holds the Langfuse key and forwards only what deploy/otel/collector.yaml
    lets through. OTEL_EXPORTER_OTLP_TRACES_ENDPOINT is its token-gated traces receiver (the full URL), and the bearer token
    is the file OTEL_TRACES_TOKEN_FILE names: a set endpoint with no readable token is an error. Only a span named `root` may
    start a trace: any other span with no parent (a moment, an eval's span) is dropped, so every trace this process exports
    is one of those roots."""
    endpoint = env.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "")
    if not endpoint:
        return None
    path = env.get("OTEL_TRACES_TOKEN_FILE", "")
    if not path:
        raise ValueError("OTEL_TRACES_TOKEN_FILE is required with OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    headers = {"Authorization": "Bearer " + read_secret_file(path, entry="otel-traces-token").reveal()}
    tls = tls_files(endpoint, env, "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
    return _provider(service, ParentBased(_OnlyRoot(root)), OTLPSpanExporter(endpoint=endpoint, headers=headers, timeout=5, **tls), io=False)


def _provider(service: str, sampler: Sampler, exporter: SpanExporter, io: bool = True) -> TracerProvider:
    provider = TracerProvider(resource=Resource.create({"service.name": service}), shutdown_on_exit=False, sampler=sampler)
    warn_identity_off()
    provider.add_span_processor(BatchSpanProcessor(
        MaskingExporter(exporter, io), max_queue_size=2048, max_export_batch_size=256, schedule_delay_millis=1000))
    return provider


class _OnlyRoot(Sampler):
    def __init__(self, name: str):
        self._name = name

    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None, links=None, trace_state=None):
        return (ALWAYS_ON if name == self._name else ALWAYS_OFF).should_sample(
            parent_context, trace_id, name, kind, attributes, links, trace_state)

    def get_description(self) -> str:
        return f"OnlyRoot({self._name})"


def flush(provider: TracerProvider, timeout: float = 2.0) -> bool:
    """force_flush ignores its own timeout in this SDK, so the join is the bound."""
    t = threading.Thread(target=provider.force_flush, daemon=True)
    t.start()
    t.join(timeout)
    return not t.is_alive()


def inject_headers(headers: dict[str, str]) -> dict[str, str]:
    # an unsampled span (a call request's scratch span) is never exported: the receiver's link to it would dangle. A request that
    # call-state vouched for names its call's root instead, which exists. A request with neither sends no traceparent.
    if trace.get_current_span().get_span_context().trace_flags.sampled:
        inject(headers)
    elif (req := _REQUEST_CALL.get()) is not None and CALL_ROOT in req[0] \
            and (call := req[1] or req[0].get(JOINED_CALL)) and req[0].get(CALL_AUTHED) == call:
        inject(headers, req[0][CALL_ROOT][0])
    return headers


def set_outcome(outcome: Literal["allowed", "refused", "error"], reason: str = "") -> None:
    span = trace.get_current_span()
    span.set_attribute("synapse.outcome", outcome)
    if reason and outcome == "refused":
        span.set_attribute("synapse.refusal_reason", reason)


_moments: trace.Tracer | None = None
_stored: Callable[[str], tuple[str | None, str | None] | None] | None = None


def use_moments(provider: TracerProvider | None, stored_trace=None) -> None:
    """Route emit_span through this process's own provider. No process sets the OTel global one (livekit and otel.py each keep
    theirs), so without this call every moment span is a no-op. With `stored_trace` (call-state), a moment outside any call
    request (the escalation tick, a queue route) hangs on its call's stored root span, or is not exported."""
    global _moments, _stored
    _moments = provider.get_tracer("synapse.moments") if provider else None
    _stored = stored_trace


def stored_root(trace_id: str | None, span_id: str | None) -> otel_context.Context:
    """The context of a stored root span, for a metric exemplar. The empty context (no exemplar, never the ambient span)
    unless both ids are valid: a row stored before span ids were kept has no root span that was exported."""
    if not (trace_id and span_id and _TRACE_ID_RE.fullmatch(trace_id) and _SPAN_ID_RE.fullmatch(span_id)
            and int(trace_id, 16) and int(span_id, 16)):
        return otel_context.Context()
    sc = trace.SpanContext(int(trace_id, 16), int(span_id, 16), is_remote=True, trace_flags=trace.TraceFlags(1))
    return trace.set_span_in_context(trace.NonRecordingSpan(sc))


def _call_root(stored_trace, call_id: str) -> tuple[otel_context.Context, str | None] | None:
    """(context of the call's stored root span, keep), or None when the call has no stored trace. keep is None unless the
    row kept a trace id but no valid root span id (stored before span ids were kept): then it is that stored value ("" for
    none) and the span id in the context is derived from the trace id, so every adopter (after a lost row write, a crash
    or a restart) exports the same root id, never a second root."""
    try:
        trace_id, span_id = stored_trace(call_id) or (None, None)
        if not (trace_id and _TRACE_ID_RE.fullmatch(trace_id) and int(trace_id, 16)):
            return None
        adopt = not (span_id and _SPAN_ID_RE.fullmatch(span_id) and int(span_id, 16))
        span = (int.from_bytes(hashlib.sha256(b"synapse-root:" + trace_id.lower().encode()).digest()[:8], "big") or 1) \
            if adopt else int(span_id, 16)
        sc = trace.SpanContext(int(trace_id, 16), span, is_remote=True, trace_flags=trace.TraceFlags(1))
        return trace.set_span_in_context(trace.NonRecordingSpan(sc)), (span_id or "") if adopt else None
    except Exception as e:
        warn_limited("trace stored context", e)
        return None


class _AdoptIds(RandomIdGenerator):
    """Random ids, except while _ADOPT is set: the one span started then takes the call's trace id and the made root id."""

    def generate_trace_id(self) -> int:
        return ids[0] if (ids := _ADOPT.get()) else super().generate_trace_id()

    def generate_span_id(self) -> int:
        return ids[1] if (ids := _ADOPT.get()) else super().generate_span_id()


def emit_span(name: str, attrs: Mapping, call_id: str = "", start: float | None = None, end: float | None = None) -> None:
    """A short span for one demo moment (start and end, epoch seconds, make it cover a stretch that is already over). Only SPAN_KEYS pass; a string is an id or code (a reason must be a registered audit
    reason), never free text. Never raises: tracing must not fail the call.

    Inside a call request, the span exports only once the request is authenticated for that call (CALL_AUTHED, or
    STAFF_AUTHED on a staff route) and the call has a root (CALL_ROOT), and then hangs on that root span, never on the
    request's unexported scratch span. Before that, or for another call, nothing is exported. A staff-only request on a call
    whose root is not adopted yet exports nothing: only an authenticated call request makes that root (see _TraceRequests).
    Outside a call request in a process with a stored-trace hook (use_moments), the span hangs on its call's stored root
    span; no call id, no stored root: nothing is exported."""
    try:
        context = None
        if (req := _REQUEST_CALL.get()) is not None:
            scope, cid = req
            root = scope.get(CALL_ROOT)
            if not cid or root is None or call_id not in ("", cid):
                return
            context, keep = root
            if cid != scope.get(CALL_AUTHED) and (keep is not None or cid != scope.get(STAFF_AUTHED)):
                return
        elif _stored is not None:
            root = _call_root(_stored, call_id) if call_id else None
            if root is None or root[1] is not None:
                return
            context = root[0]
        safe = {k: v for k, v in attrs.items() if k in SPAN_KEYS and _span_value_ok(k, v)} | trace_labels()
        if call_id:
            safe |= {k: v for k, v in call_attributes(call_id, "").items() if k != AGENT_KEY}
        moment = (name, context, safe, time.time_ns() if start is None else int(start * 1e9),
                  time.time_ns() if end is None else int(end * 1e9))
        if (p := _PENDING.get()) is not None and context is not None \
                and trace.get_current_span(context).get_span_context().span_id == p[0]:
            p[1].append(moment)  # its root is not exported yet
            return
        _moment(*moment)
    except Exception as e:
        warn_limited("trace moment span", e)


def generation_sink(e: "UsageEvent") -> None:
    """A usage sink (usage.add_sink): a model call made inside a recording span (a Builder turn) becomes an ended generation
    span under it, on the use_moments tracer. Model and token counts only, never a message, prompt or tool argument. Outside
    such a span nothing: the same process runs evals with no turn. Never raises."""
    try:
        if not trace.get_current_span().is_recording():
            return
        end = time.time_ns()  # usage.emit runs right after the call; e.at keeps whole seconds, so the span could start before its turn
        tracer = _moments or trace.get_tracer("synapse.moments")
        span = tracer.start_span("llm_request", start_time=end - int((e.seconds or 0) * 1e9), attributes={
            "langfuse.observation.type": "generation", "gen_ai.operation.name": "chat", "gen_ai.request.model": e.model,
            "gen_ai.usage.input_tokens": e.input, "gen_ai.usage.output_tokens": e.output,
            "gen_ai.usage.cache_read.input_tokens": e.cache_read, "gen_ai.usage.cache_write.input_tokens": e.cache_write,
            "synapse.outcome": e.outcome, **trace_labels()})
        span.end(end)
    except Exception as err:
        warn_limited("trace generation span", err)


def _moment(name, context, attrs, start: int, end: int) -> None:
    span = (_moments or trace.get_tracer("synapse.moments")).start_span(name, context=context, attributes=attrs, start_time=start)
    span.end(end)
    _count_moment(name, attrs, span)


def _count_moment(name: str, attrs: Mapping, span) -> None:
    """synapse.moments for every moment, and synapse.tool.duration for a tool call. The exemplar is the span's own trace;
    a span that was not exported is a no-op with no valid context, so it is counted with no exemplar and none dangles.
    Imported here: otel imports this module. Nothing when telemetry is off."""
    from synapse import otel
    ctx = trace.set_span_in_context(span)
    labels = {"synapse.moment": name, **{k: attrs[k] for k in _MOMENT_LABELS if k in attrs}}
    otel.count(__name__, "synapse.moments", attrs=labels, unit="{moment}", context=ctx,
               description="Moments, one per moment span built. The exemplar opens the span in Langfuse and is set only when the span was exported.")
    if name == "tool.call" and isinstance(lat := attrs.get("synapse.tool.latency_s"), (int, float)):
        otel.observe(__name__, "synapse.tool.duration", lat, {"gen_ai.tool.name": attrs.get("synapse.tool.name"),
                                                             "synapse.tool.outcome": attrs.get("synapse.tool.outcome")},
                     unit="s", context=ctx)


def _release(held: list) -> None:
    """The root these moments hang on is exported: now they may be."""
    for m in held:
        try:
            _moment(*m)
        except Exception as e:
            warn_limited("trace moment span", e)


def staff_authed() -> None:
    """The staff token check passed: the current call request (if any) may export moment spans into its call's trace."""
    if (req := _REQUEST_CALL.get()) is not None and req[1]:
        req[0][STAFF_AUTHED] = req[1]


def join_call(call_id: str, traceparent) -> None:
    """A service with no stored trace of its own (memory, knowledge, mcp): call-state accepted this request's credential for
    `call_id` and named the call's root span. From here the request and its spans export under that root. Anything else:
    nothing exports. A route with the call id in its path must name that call; a body-keyed route (see trace_requests)
    takes the call id from here, once."""
    if (req := _REQUEST_CALL.get()) is None or req[1] not in ("", call_id) or not isinstance(traceparent, str) \
            or not _CALL_ID_RE.fullmatch(call_id) or JOINED_CALL in req[0]:
        return
    try:
        sc = trace.get_current_span(extract({"traceparent": traceparent})).get_span_context()
    except Exception as e:
        warn_limited("trace join call", e)
        return
    if sc.is_valid:
        req[0][CALL_ROOT] = (trace.set_span_in_context(trace.NonRecordingSpan(sc)), None)
        req[0][CALL_AUTHED] = req[0][JOINED_CALL] = call_id


def root_handed_out() -> None:
    """Inside a call creation: its span's ids went out in a dispatch's traceparent. A worker may hang spans on that span,
    so it exports even if the call is then removed (a dispatch that failed after reaching LiveKit)."""
    if (h := _HANDED.get()) is not None:
        h.append(True)


def set_call(call_id: str, channel: str = "voice") -> None:
    """The creation span, the call's root, names its call and its trace: `chat` for a chat, `call` for a voice call."""
    if (u := UNEXPORTED.get()) is not None:
        u[0] = False  # the creation span now names a call: its log lines carry its ids
    span = trace.get_current_span()
    agent = (getattr(span, "attributes", None) or {}).get(AGENT_KEY, "caller")
    span.set_attributes(call_attributes(call_id, agent) | {TRACE_NAME_KEY: "chat" if channel == "chat" else "call"})


class _RecordOnly(Sampler):
    """The scratch span records (its attributes are copied on export) but is never sampled, so no metric exemplar points at it."""

    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None, links=None, trace_state=None):
        return SamplingResult(Decision.RECORD_ONLY, attributes)

    def get_description(self) -> str:
        return "RecordOnly"


class _TraceRequests:
    """Pure ASGI middleware: one SERVER span per call request. Never records headers, queries or bodies.

    A created call is a fresh root; every other call request exports only under its call's root span (see __call__). An
    incoming traceparent is a link, and the X-Synapse-Agent header never labels a span: both are forgeable before any
    credential is checked."""

    def __init__(self, app, service: str, provider: TracerProvider,
                 stored_trace: Callable[[str], tuple[str, str] | None] | None = None,
                 adopt: Callable[[str, str, str, Callable[[], trace.Span]], trace.Span | None] | None = None,
                 paths: Sequence[str] = ()):
        self.app, self.service, self.tracer = app, service, provider.get_tracer("synapse.service")
        self.paths = tuple(paths)
        self.tracer.id_generator = _AdoptIds()  # random unless _ADOPT is set: an exported copy keeps its scratch span's ids
        self.scratch = TracerProvider(sampler=_RecordOnly(), shutdown_on_exit=False).get_tracer("synapse.scratch")
        # never exported, sampled as the real provider would: a creation request's span, whose ids the call stores before
        # anyone knows the request makes a call
        self.pending = TracerProvider(sampler=provider.sampler, shutdown_on_exit=False).get_tracer(PENDING_SCOPE)
        self.stored_trace, self.adopt = stored_trace, adopt

    @staticmethod
    def _claimed_link(scope) -> list[Link]:
        """A syntactically valid traceparent is only a claim: it becomes a link, never the parent."""
        try:
            carrier = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"] if k == b"traceparent"}
            sc = trace.get_current_span(extract(carrier)).get_span_context()
            return [Link(sc)] if sc.is_valid else []
        except Exception as e:
            warn_limited("trace claimed link", e)
            return []

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        body_keyed = next((p for p in self.paths if path == p or path.startswith(p + "/")), "")
        if scope["type"] != "http" or not (body_keyed or path == "/calls" or path.startswith("/calls/") or _CALL_PATH.match(path)):
            return await self.app(scope, receive, send)
        scope[ROUTE_LABEL] = body_keyed
        attrs = {AGENT_KEY: "console"} if path.startswith("/staff/") else {}
        status = 500

        async def send_wrapper(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        # A created call is the one fresh root: the call's trace starts here, and a refused creation (origin, rate limit, a line
        # nobody serves, a failed dispatch) is not a call and exports nothing. Every other call request runs on an unexported
        # scratch span until the handler says whether the request carried a valid credential bound to this call: that one joins
        # the call's trace under its root span (CALL_ROOT) whatever its outcome (a refused 404/409/429 included). A staff
        # request that passed the staff token check exports a root linked to the call's root. An unauthenticated or wrong-call
        # request came from anyone who knows the call id and exports nothing, as does any request for a call with no stored
        # root (an unknown or malformed id belongs to no call). Call-state finds the root from its own store (stored-trace
        # hook, off the loop: it may wait on SQLite); memory gets it from call-state's answer to its credential check
        # (join_call). The scratch span runs under the call's trace, so the handler's log lines carry the call's trace id.
        creating = bool(self.stored_trace) and scope["method"] == "POST" and path == "/calls"
        call_id = m.group(1) if (m := _CALL_PATH.match(path)) else ""
        if self.stored_trace and call_id and (root := await asyncio.to_thread(_call_root, self.stored_trace, call_id)):
            scope[CALL_ROOT] = root
        started = time.time_ns()
        with (self.pending if creating else self.scratch).start_as_current_span(
                f"{self.service} {scope['method']} unmatched", kind=SpanKind.SERVER,
                context=scope[CALL_ROOT][0] if CALL_ROOT in scope else otel_context.Context(),
                links=self._claimed_link(scope), attributes=attrs, record_exception=False, set_status_on_exception=False) as span:
            failed, held, handed = False, [], []
            # a creation has no call to gate on yet; it only notes whether its ids went out to a worker
            gate = _HANDED.set(handed) if creating else _REQUEST_CALL.set((scope, call_id))
            # a creation not yet naming a call, or a request under no call's root: a random trace nothing exports (logtrace)
            unexported = UNEXPORTED.set([creating or CALL_ROOT not in scope])
            # a created call's root, or an old row's adopted one, is exported at the request's end, if at all: moments wait for it
            hold = None
            if creating:
                hold = _PENDING.set((span.get_span_context().span_id, held))
            elif CALL_ROOT in scope and scope[CALL_ROOT][1] is not None:
                hold = _PENDING.set((trace.get_current_span(scope[CALL_ROOT][0]).get_span_context().span_id, held))
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception:
                failed = True
                raise
            finally:
                if hold is not None:
                    _PENDING.reset(hold)
                (_HANDED if creating else _REQUEST_CALL).reset(gate)
                UNEXPORTED.reset(unexported)
                try:
                    call_id = call_id or scope.get(JOINED_CALL, "")  # a body-keyed route names its call only once call-state vouched for it
                    self._finish(span, scope, status, failed)
                    real = await (self._export_created(span, started, handed) if creating
                                  else self._export(span, scope, call_id, path, started))
                    if real is not None:
                        scope[REQUEST_CONTEXT] = trace.set_span_in_context(real)
                        _release(held)
                except Exception as e:
                    warn_limited("trace call export", e)

    async def _export_created(self, span, started: int, handed: list) -> trace.Span | None:
        """The creation span exports, with its own ids, only when a call stored it as its root or its ids went out to a
        worker (root_handed_out): a refusal is not a call, but a span a worker may hang on must exist."""
        sc, cid = span.get_span_context(), span.attributes.get("langfuse.session.id")
        if not isinstance(cid, str) or not handed and tuple(await asyncio.to_thread(self.stored_trace, cid) or ()) != (
                format(sc.trace_id, "032x"), format(sc.span_id, "016x")):
            return None
        return self._as_root(span, sc, started)

    async def _export(self, scratch, scope, call_id: str, path: str, started: int) -> trace.Span | None:
        if not call_id or (root := scope.get(CALL_ROOT)) is None:
            return None
        context, keep = root
        if scope.get(CALL_AUTHED) == call_id:
            if keep is None:
                return self._export_scratch(scratch, context, started)
            # An old row: this span becomes the call's root, with the id its moments wait on. adopt exports it under the app
            # lock and only then stores its id, so nothing ever names a root that did not leave. A busy lock or another
            # request that adopted first: nothing, never a second root. A raised export: nothing stored, the next request adopts.
            sc = trace.get_current_span(context).get_span_context()
            if not self.adopt:
                return None
            return await asyncio.to_thread(self.adopt, call_id, format(sc.span_id, "016x"), keep,  # the app lock: off the loop
                                           lambda: self._as_root(scratch, sc, started))
        # a staff read (the console's view of a call) is no call event and exports nothing: as its own root it was a second trace
        # in the call's session. A staff action (monitor, take over, end) stays a root linked to the call's root
        if path.startswith("/staff/") and scope["method"] not in ("GET", "HEAD") and scope.get(STAFF_AUTHED) == call_id and keep is None:
            return self._export_scratch(scratch, otel_context.Context(), started,
                                        [Link(trace.get_current_span(context).get_span_context())])
        return None

    def _as_root(self, scratch, sc: trace.SpanContext, started: int) -> trace.Span:
        """Export the scratch span as a root with the ids `sc` names (its moments and the stored row already use them)."""
        token = _ADOPT.set((sc.trace_id, sc.span_id))
        try:
            return self._export_scratch(scratch, otel_context.Context(), started)
        finally:
            _ADOPT.reset(token)

    def _export_scratch(self, scratch, context, started: int, extra_links: Sequence[Link] = ()) -> trace.Span:
        real = self.tracer.start_span(scratch.name, kind=SpanKind.SERVER, context=context,
                                      links=[*scratch.links, *extra_links],
                                      attributes=dict(scratch.attributes), start_time=started)
        real.set_status(scratch.status)
        real.end()
        return real

    def _finish(self, span, scope, status: int, failed: bool) -> None:
        if not span.is_recording():
            return
        route = getattr(scope.get("route"), "path", None) or scope.get(ROUTE_LABEL) or "unmatched"  # never the raw caller-controlled path
        span.update_name(f"{self.service} {scope['method']} {route}")
        span.set_attributes({"http.request.method": scope["method"], "http.route": route,
                             "http.response.status_code": status})
        call_id = scope.get("path_params", {}).get("call_id") or scope.get(JOINED_CALL)
        if isinstance(call_id, str) and _CALL_ID_RE.fullmatch(call_id):
            span.set_attributes({k: v for k, v in call_attributes(call_id, "").items() if k != AGENT_KEY})
        if failed or status >= 500:
            span.set_status(Status(StatusCode.ERROR))  # the code only: an exception text can quote the caller
        if "synapse.outcome" not in span.attributes:
            outcome = "error" if failed or status >= 500 else "refused" if status >= 400 else "allowed"
            span.set_attribute("synapse.outcome", outcome)
            if outcome == "refused":
                span.set_attribute("synapse.refusal_reason", f"http {status}")


def adopt_live_roots(provider: TracerProvider, service: str, live: Mapping[str, float | None], stored_trace, adopt) -> None:
    """Call-state's start: each live call (call id -> its start, epoch seconds) whose row has a trace id but no root span id
    (stored before span ids were kept) gets its root now, so a worker redispatched for it carries a traceparent. The same
    derived id and adopt hook as a request (_call_root, adopt): a later request finds the id kept. Bounded by the live calls."""
    tracer = provider.get_tracer("synapse.service")
    tracer.id_generator = _AdoptIds()
    for cid, started in live.items():
        if (root := _call_root(stored_trace, cid)) is None or root[1] is None:
            continue
        sc = trace.get_current_span(root[0]).get_span_context()

        def export(cid=cid, sc=sc, started=started) -> trace.Span:
            token = _ADOPT.set((sc.trace_id, sc.span_id))
            try:
                span = tracer.start_span(f"{service} adopted call root", kind=SpanKind.SERVER, context=otel_context.Context(),
                                         attributes={k: v for k, v in call_attributes(cid, "").items() if k != AGENT_KEY},
                                         start_time=int(started * 1e9) if started else None)
            finally:
                _ADOPT.reset(token)
            span.end()
            return span
        try:  # never stops the start: the call's next authenticated request adopts instead
            adopt(cid, format(sc.span_id, "016x"), root[1], export)
        except Exception as e:
            warn_limited("trace adopt at start", e)


def trace_requests(app, service: str, provider: TracerProvider, stored_trace=None, adopt=None, paths: Sequence[str] = ()) -> None:
    """stored_trace(call id) -> (trace id, root span id) and adopt(call id, span id, keep, export) -> the exported root or
    None, which, only if an old row still holds `keep`, runs `export` and then stores the span id: call-state's hooks. A
    service without them exports a call request only after join_call. `paths`: route prefixes that carry no call id in the
    path (a search body, an MCP tool call) and are traced too: such a request exports only once its handler has called
    join_call, so an unjoined one exports nothing."""
    app.add_middleware(_TraceRequests, service=service, provider=provider, stored_trace=stored_trace, adopt=adopt, paths=paths)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(a):
        async with inner(a) as state:
            yield state
        await asyncio.to_thread(flush, provider, 2.0)  # bounded: the join inside flush is the limit

    app.router.lifespan_context = lifespan

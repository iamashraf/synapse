"""Observers: one forced-tool model call each, strict output, usage counted. Nothing here raises to its caller."""
import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field, field_validator

from synapse.guard import mask_display, mask_keeping, quote_untrusted
from synapse.providers.legacy import LEGACY_MODEL
from synapse.prompts.registry import PROMPTS_ROOT, load_active

MODEL = LEGACY_MODEL
MAX_TOKENS = 200
REVIEW_MAX_TOKENS = 900
OBSERVERS = ("sentiment", "guardrail", "quality", "supervisor", "reviewer")
ESCALATE_ON = frozenset({"NoToolCall", "ValidationError"})  # a failed validation; a timeout or an outage never escalates
log = logging.getLogger(__name__)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SentimentOut(_Strict):
    label: Literal["calm", "frustrated", "angry", "distressed"]
    reason: str = Field(max_length=200)


class GuardOut(_Strict):
    risk: Literal["none", "low", "medium", "high"]
    reason: str = Field(max_length=200)


class QualityOut(_Strict):
    on_policy: bool
    grounded: bool
    progressed: bool
    reason: str = Field(max_length=200)


class SupervisorOut(_Strict):
    action: Literal["none", "flag", "lock"]
    reason: str = Field(max_length=200)


class ReviewOut(BaseModel):
    # facts only (score_review sets the score). Lax on purpose: a weaker model's "false", null or long text is read,
    # a missing or unreadable fact still fails.
    summary: str = ""
    asked: str
    done: bool
    declined_ok: bool
    confirmed: bool
    fault: str
    fault_turn: int | None = None
    went_well: str = ""

    @field_validator("summary", "asked", "fault", "went_well", mode="before")
    @classmethod
    def _text(cls, v: Any, info: Any) -> Any:
        if isinstance(v, list):
            v = v[0] if v else ""
        if v is None or v is False or (isinstance(v, str) and v.strip().lower() in ("none", "null", "n/a", "no", "[]")):
            return ""
        return v[:600 if info.field_name == "summary" else 160] if isinstance(v, str) else v

    @field_validator("fault_turn")
    @classmethod
    def _line(cls, v: int | None) -> int | None:
        return v if v is None or v >= 0 else None


def score_review(f: ReviewOut) -> dict:
    """The fixed rule. quality_by is the fact that set the score."""
    if f.fault:
        quality, by = 1, "fault"
    elif f.done:
        quality, by = (5, "done_confirmed") if f.confirmed else (4, "done")
    elif not f.asked:
        quality, by = 3, "nothing_asked"
    else:
        quality, by = (4, "declined_ok") if f.declined_ok else (2, "left_undone")
    return {"quality": quality, "quality_by": by,
            "went_well": [f.went_well] if f.went_well and not f.fault else [],
            "went_badly": [f.fault] if f.fault else [],
            "questions": [{"turn": f.fault_turn, "about": f.fault}] if f.fault else []}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0


@dataclass
class Observation:
    observer: str
    output: BaseModel | None = None
    usage: Usage = field(default_factory=Usage)
    error: str | None = None
    seconds: float = 0.0
    model: str | None = None  # set when the stronger model answered


def _forced(tool: str) -> dict:
    """The one place that forces the tool choice."""
    return {"type": "tool", "name": tool}


class NoToolCall(Exception):
    """The reply held no single call of the forced tool. Not LookupError: a KeyError or IndexError from a bug would read as this."""


class ObserverModel:
    def __init__(self, sdk: Any = None, prompts: dict[str, str] | None = None, escalate_sdk: Any = None):
        from synapse.providers.factory import make_async_sdk
        # no SDK retry: a guard verdict must not wait on a backoff
        self._sdk = sdk if sdk is not None else make_async_sdk("observer")
        self.model = getattr(getattr(self._sdk, "resolved", None), "model", MODEL)
        self._prompts = prompts
        esc = getattr(getattr(self._sdk, "resolved", None), "escalate", None) if sdk is None else None
        self._escalate = escalate_sdk if escalate_sdk is not None else (make_async_sdk("observer", entry=esc) if esc else None)

    def system(self, observer: str) -> str:
        return self._prompts[observer] if self._prompts is not None else load_active(observer).text

    async def ask(self, observer: str, system: str, user: str, schema: type[BaseModel], timeout: float,
                  max_tokens: int = MAX_TOKENS) -> Observation:
        obs = await self._attempt(self._sdk, self.model, observer, system, user, schema, timeout, max_tokens)
        if obs.error not in ESCALATE_ON or self._escalate is None:
            return obs
        to = self._escalate.resolved
        line = {"event": "llm_escalate", "role": "observer", "observer": observer, "from": self._sdk.resolved.entry_name,
                "to": to.entry_name, "reason": obs.error}
        log.info(json.dumps(line))
        trace.get_current_span().set_attribute("synapse.llm_escalate", f"{line['from']}->{line['to']}")
        # room for a model that thinks before it answers
        again = await self._attempt(self._escalate, to.model, observer, system, user, schema, timeout, max_tokens + 1024)
        u, v = obs.usage, again.usage
        again.usage = Usage(u.input_tokens + v.input_tokens, u.output_tokens + v.output_tokens,
                            u.cache_read_tokens + v.cache_read_tokens, u.cache_creation_tokens + v.cache_creation_tokens)
        again.seconds += obs.seconds
        again.model = to.model
        return again

    async def _attempt(self, sdk: Any, model: str, observer: str, system: str, user: str, schema: type[BaseModel],
                       timeout: float, max_tokens: int = MAX_TOKENS) -> Observation:
        t0, usage, tool = time.monotonic(), Usage(), schema.__name__
        try:
            r = await asyncio.wait_for(sdk.messages.create(
                model=model, max_tokens=max_tokens, system=system,
                tools=[{"name": tool, "description": "Record your answer.", "input_schema": schema.model_json_schema()}],
                tool_choice=_forced(tool), messages=[{"role": "user", "content": user}]), timeout)
            u = r.usage
            usage = Usage(u.input_tokens or 0, u.output_tokens or 0, getattr(u, "cache_read_input_tokens", 0) or 0,
                          getattr(u, "cache_creation_input_tokens", 0) or 0)
            calls = [b for b in r.content if getattr(b, "type", None) == "tool_use" and getattr(b, "name", None) == tool]
            if len(calls) != 1:
                raise NoToolCall
            return Observation(observer, schema.model_validate(calls[0].input), usage, None, time.monotonic() - t0)
        except Exception as e:
            return Observation(observer, None, usage, "NoToolCall" if isinstance(e, NoToolCall) else type(e).__name__,
                               time.monotonic() - t0)


def _user(*parts: str) -> str:
    return "\n".join(p for p in parts if p)


def _quote(text: str, source: str, keep=()) -> str:
    """Card numbers, PINs and tokens are withheld before any part reaches the model. keep: a tool's declared-public values."""
    return quote_untrusted(mask_keeping(text, keep) if keep else mask_display(text), source)


async def run_sentiment(model: ObserverModel, text: str, summary: str, timeout: float) -> Observation:
    return await model.ask("sentiment", model.system("sentiment"), _user(
        _quote(summary, "call_record") if summary else "", _quote(text, "caller_speech")),
        SentimentOut, timeout)


async def run_guard(model: ObserverModel, text: str, untrusted: list[str], summary: str, timeout: float, keep=()) -> Observation:
    return await model.ask("guardrail", model.system("guardrail"), _user(
        _quote(summary, "call_record") if summary else "", _quote(text, "caller_speech"),
        *(_quote(u, "tool_result", keep) for u in untrusted)), GuardOut, timeout)


async def run_quality(model: ObserverModel, agent_text: str, tool_outputs: list[str], timeout: float, keep=()) -> Observation:
    return await model.ask("quality", model.system("quality"), _user(
        _quote(agent_text, "call_record"), *(_quote(t, "tool_result", keep) for t in tool_outputs)),
        QualityOut, timeout)


def review_input(lines: list[dict], decisions: list[dict]) -> str:
    """The reviewer's one message: each line quoted as untrusted data with its seq and speaker, then call-state's closed
    decision rows (codes only). Masked again before it leaves."""
    said = [_quote(f"[{l['seq']}] {l['who']}: {l['text']}", "call_record") for l in lines]
    acts = [" ".join(f"{k}={d[k]}" for k in ("action", "outcome", "reason", "step") if d.get(k)) for d in decisions]
    return _user(*said, _quote("\n".join(acts), "call_record") if acts else "")


async def run_review(model: ObserverModel, lines: list[dict], decisions: list[dict], timeout: float) -> Observation:
    return await model.ask("reviewer", model.system("reviewer"), review_input(lines, decisions), ReviewOut, timeout,
                           REVIEW_MAX_TOKENS)


_RANK = {"calm": 0, "frustrated": 1, "angry": 2, "distressed": 2}


def sentiment_trend(labels: list[str]) -> str:
    if len(labels) < 2:
        return "steady"
    a, b = _RANK[labels[-2]], _RANK[labels[-1]]
    return "worsening" if b > a else "improving" if b < a else "steady"


def observer_prompts(root=PROMPTS_ROOT) -> tuple[dict[str, str], dict[str, str]]:
    """({name: active prompt text}, {name: why it has none}). Each observer stands alone: one without an active prompt
    reports itself as not running and the rest still run."""
    found, missing = {}, {}
    for name in OBSERVERS:
        try:
            found[name] = load_active(name, root).text
        except ValueError as e:  # class only: a message can name a path
            missing[name] = type(e).__name__
    return found, missing

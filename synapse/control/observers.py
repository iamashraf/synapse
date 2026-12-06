"""Observers: one forced-tool Haiku call each, strict output, usage counted. Nothing here raises to its caller."""
import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Literal

from opentelemetry import trace
from pydantic import BaseModel, ConfigDict, Field

from synapse.guard import mask_display, quote_untrusted
from synapse.providers.legacy import LEGACY_MODEL
from synapse.prompts.registry import PROMPTS_ROOT, load_active

MODEL = LEGACY_MODEL  # the fallback name for an injected SDK; a bound SDK names its own model
MAX_TOKENS = 200
REVIEW_MAX_TOKENS = 900  # the post-call review writes a summary and short lists: one call per call, after it ends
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


class ReviewQuestion(_Strict):
    turn: int | None = Field(ge=0)  # the transcript line seq the decision was on; null: the call as a whole
    about: str = Field(max_length=160)


class ReviewOut(_Strict):
    """The post-call review: what happened, how well, and which decisions a person should look at. Text only about the call."""
    summary: str = Field(max_length=600)
    quality: int = Field(ge=1, le=5)
    went_well: list[str] = Field(max_length=5)
    went_badly: list[str] = Field(max_length=5)
    questions: list[ReviewQuestion] = Field(max_length=5)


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
    error: str | None = None  # the exception class name only
    seconds: float = 0.0


def _forced(tool: str) -> dict:
    """The one place that forces the tool. Haiku accepts it. If that changes,
    swap this for {"type": "auto"}: the strict schema and the one-block check in ask() already hold the line."""
    return {"type": "tool", "name": tool}


class ObserverModel:
    def __init__(self, sdk: Any = None, prompts: dict[str, str] | None = None, escalate_sdk: Any = None):
        from synapse.providers.factory import make_async_sdk  # lazy: building the SDK reads the provider config
        # no SDK retry (roles.observer retries = 0): the caller owns the policy, and a guard verdict must not wait on a backoff
        self._sdk = sdk if sdk is not None else make_async_sdk("observer")
        self.model = getattr(getattr(self._sdk, "resolved", None), "model", MODEL)
        self._prompts = prompts  # the control service passes observer_prompts(); None reads the registry per call
        # roles.observer escalate: one retry on the next tier after a failed validation (deploy/providers.local.toml)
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
        again = await self._attempt(self._escalate, to.model, observer, system, user, schema, timeout, max_tokens)
        u, v = obs.usage, again.usage
        # shortcut: the engine's per-call ledger books the sum under the primary model; both tiers are local and free today
        again.usage = Usage(u.input_tokens + v.input_tokens, u.output_tokens + v.output_tokens,
                            u.cache_read_tokens + v.cache_read_tokens, u.cache_creation_tokens + v.cache_creation_tokens)
        again.seconds += obs.seconds
        return again

    async def _attempt(self, sdk: Any, model: str, observer: str, system: str, user: str, schema: type[BaseModel],
                       timeout: float, max_tokens: int = MAX_TOKENS) -> Observation:
        t0, usage, tool = time.monotonic(), Usage(), schema.__name__
        try:
            r = await asyncio.wait_for(sdk.messages.create(
                model=model, max_tokens=max_tokens, thinking={"type": "disabled"}, system=system,
                tools=[{"name": tool, "description": "Record your answer.", "input_schema": schema.model_json_schema()}],
                tool_choice=_forced(tool), messages=[{"role": "user", "content": user}]), timeout)
            u = r.usage
            usage = Usage(u.input_tokens or 0, u.output_tokens or 0, getattr(u, "cache_read_input_tokens", 0) or 0,
                          getattr(u, "cache_creation_input_tokens", 0) or 0)
            calls = [b for b in r.content if getattr(b, "type", None) == "tool_use" and getattr(b, "name", None) == tool]
            if len(calls) != 1:
                raise LookupError
            return Observation(observer, schema.model_validate(calls[0].input), usage, None, time.monotonic() - t0)
        except Exception as e:
            # the class name only: a message can quote the caller
            return Observation(observer, None, usage, "NoToolCall" if isinstance(e, LookupError) else type(e).__name__,
                               time.monotonic() - t0)


def _user(*parts: str) -> str:
    return "\n".join(p for p in parts if p)


def _quote(text: str, source: str) -> str:
    """Card numbers, PINs and tokens are withheld before any part reaches the model."""
    return quote_untrusted(mask_display(text), source)


async def run_sentiment(model: ObserverModel, text: str, summary: str, timeout: float) -> Observation:
    return await model.ask("sentiment", model.system("sentiment"), _user(
        _quote(summary, "call_record") if summary else "", _quote(text, "caller_speech")),
        SentimentOut, timeout)


async def run_guard(model: ObserverModel, text: str, untrusted: list[str], summary: str, timeout: float) -> Observation:
    return await model.ask("guardrail", model.system("guardrail"), _user(
        _quote(summary, "call_record") if summary else "", _quote(text, "caller_speech"),
        *(_quote(u, "tool_result") for u in untrusted)), GuardOut, timeout)


async def run_quality(model: ObserverModel, agent_text: str, tool_outputs: list[str], timeout: float) -> Observation:
    return await model.ask("quality", model.system("quality"), _user(
        _quote(agent_text, "call_record"), *(_quote(t, "tool_result") for t in tool_outputs)),
        QualityOut, timeout)


def review_input(lines: list[dict], decisions: list[dict]) -> str:
    """The reviewer's one message: each line quoted as untrusted data with its seq and speaker, then call-state's closed
    decision rows (codes only). Masked again before it leaves."""
    said = [_quote(f"[{l['seq']}] {l['who']}: {l['text']}", "call_record") for l in lines]
    acts = [" ".join(f"{k}={d[k]}" for k in ("action", "outcome", "reason", "step") if d.get(k)) for d in decisions]
    return _user(*said, _quote("\n".join(acts), "call_decisions") if acts else "")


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
        except ValueError as e:  # no active version, or a stale one: the class only, a message can name a path
            missing[name] = type(e).__name__
    return found, missing

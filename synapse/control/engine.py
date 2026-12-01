"""The per-turn engine: guard and sentiment run at once, the verdict never waits for anything else, code picks the rules."""
import asyncio
import logging
import os
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry.propagate import extract

from synapse.control import scores as sc
from synapse.control.client import CallStateControl
from synapse.control.observers import (ObserverModel, Observation, QualityOut, run_guard, run_quality,
                                       run_sentiment)
from synapse.control.supervisor import CallWatch, Conflict, Intervention, ask_supervisor, decide_guard, decide_mood
from synapse.guard import mask_display
from synapse.providers.registry import span_tags
from synapse.tracing import call_attributes

from synapse.usage import UsageLedger, log_usage_summary

log = logging.getLogger("synapse.control.engine")
QUALITY_EVERY = 3
GUARD_TIMEOUT_S = float(os.environ.get("GUARD_TIMEOUT_S", "3.0"))  # under the call-state wait, so an error verdict lands first
OBSERVER_TIMEOUT_S = 5.0
MAX_WATCHES = 256


@dataclass
class TurnJob:
    call_id: str
    turn: int
    caller_text: str
    agent: str
    agent_text: str
    untrusted: list[str]
    summary: str
    final: bool
    carrier: dict[str, str]  # the worker's W3C traceparent


class Engine:
    def __init__(self, model: ObserverModel, cs: CallStateControl, sink: sc.ScoreSink, tracer: Any, prompts: dict[str, str], guard: bool = True):
        self.guard = guard  # the observer service scores only: no verdict, so it can never gate a call
        self.model, self.cs, self.sink, self.tracer, self.prompts = model, cs, sink, tracer, prompts
        self._watches: OrderedDict[str, tuple[CallWatch, asyncio.Lock]] = OrderedDict()
        self._ledgers: OrderedDict[str, UsageLedger] = OrderedDict()  # this service's model cost per call: observer, supervisor

    def _watch(self, call_id: str) -> tuple[CallWatch, asyncio.Lock]:
        if call_id not in self._watches:
            self._watches[call_id] = (CallWatch(), asyncio.Lock())
            while len(self._watches) > MAX_WATCHES:
                self._watches.popitem(last=False)
        return self._watches[call_id]

    def _ledger(self, call_id: str) -> UsageLedger:
        led = self._ledgers.setdefault(call_id, UsageLedger())
        while len(self._ledgers) > MAX_WATCHES:
            old, _ = self._ledgers.popitem(last=False)
            log.warning("cost ledger evicted before the call ended: call=%s", old)  # its cost is not logged
        return led

    async def handle(self, job: TurnJob) -> None:
        token = otel_context.attach(extract(job.carrier))  # the posts to call-state continue the worker's trace
        try:
            tasks = []
            if job.caller_text:
                tasks += ([self._guard(job)] if self.guard else []) + [self._sentiment(job)]
            if job.agent_text and (job.final or job.turn % QUALITY_EVERY == 0):
                tasks.append(self._quality(job))
            # each part contains its own failures; return_exceptions keeps one part from cancelling the others
            for r in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(r, Exception):
                    log.warning("observer part failed: %s call=%s", type(r).__name__, job.call_id)
        except Exception as e:
            log.warning("turn failed: %s call=%s", type(e).__name__, job.call_id)
        finally:
            otel_context.detach(token)

    def end_call(self, call_id: str) -> None:
        """The call is over: log its cost by role once, tokens only. `final` is per agent line, so it must not log."""
        if call_id in self._ledgers:
            log_usage_summary(self._ledgers.pop(call_id), call_id, None, log, service="control")

    async def _observe(self, job: TurnJob, name: str, coro) -> tuple[Observation, str, str]:
        """One generation span per observer call: tokens and the agent name, never text."""
        span = self.tracer.start_span(f"observer.{name}", context=extract(job.carrier), attributes={
            **call_attributes(job.call_id, name), "langfuse.observation.type": "generation",
            "gen_ai.operation.name": "chat", "gen_ai.request.model": self.model.model,
            **span_tags(getattr(getattr(self.model, "_sdk", None), "resolved", None))})
        try:
            obs = await coro
            u = obs.usage
            self._ledger(job.call_id).record_counts("observer", u, self.model.model)
            span.set_attributes({"gen_ai.usage.input_tokens": u.input_tokens, "gen_ai.usage.output_tokens": u.output_tokens,
                                 "gen_ai.usage.cache_read_input_tokens": u.cache_read_tokens})
            if obs.error:
                span.set_attribute("synapse.observer.error", obs.error)
            ctx = span.get_span_context()
            return obs, f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
        finally:
            span.end()

    def _score(self, job: TurnJob, name: str, value, trace_id, obs_id, comment: str = "") -> None:
        self.sink.put(sc.Score(name, value, job.call_id, job.turn, trace_id, obs_id, mask_display(comment)[:200]))

    async def _post_all(self, job: TurnJob, ivs: list[Intervention]) -> None:
        for iv in ivs:
            await self.cs.post_intervention(job.call_id, iv, job.turn)
            self._score(job, sc.INTERVENTION, iv.kind, None, None, iv.reason)

    async def _guard(self, job: TurnJob) -> None:
        trace_id = obs_id = None
        try:
            obs, trace_id, obs_id = await self._observe(job, "guardrail", run_guard(
                self.model, job.caller_text, job.untrusted, job.summary, GUARD_TIMEOUT_S))
        except Exception as e:
            obs = Observation("guardrail", error=type(e).__name__)
        if obs.output is None:
            await self.cs.post_verdict(job.call_id, job.turn, "error", "none", obs.error or "error")
            await self.cs.post_signal(job.call_id, job.turn, "guard", "error", obs.error or "")
            return
        risk, reason = obs.output.risk, mask_display(obs.output.reason)[:200]
        verdict = "pass" if risk in ("none", "low") else "block"
        watch, lock = self._watch(job.call_id)
        async with lock:
            decision = decide_guard(watch, job.turn, risk)
        first = [i for i in decision if i.kind == "lock"] if isinstance(decision, list) else []
        await self._post_all(job, first)  # a lock lands before the verdict, so a pass cannot slip an action through
        await self.cs.post_verdict(job.call_id, job.turn, verdict, risk, reason)
        rest = [i for i in decision if i.kind != "lock"] if isinstance(decision, list) else []
        if isinstance(decision, Conflict):
            rest = await ask_supervisor(self.model, decision, self.prompts["supervisor"], OBSERVER_TIMEOUT_S,
                                      self._ledger(job.call_id))
        await self._post_all(job, rest)
        await self.cs.post_signal(job.call_id, job.turn, "guard", risk, reason)
        self._score(job, sc.GUARD_RISK, risk, trace_id, obs_id, reason)
        self._score(job, sc.GUARD_VERDICT, verdict, trace_id, obs_id)

    async def _sentiment(self, job: TurnJob) -> None:
        obs, trace_id, obs_id = await self._observe(job, "sentiment", run_sentiment(
            self.model, job.caller_text, job.summary, OBSERVER_TIMEOUT_S))
        if obs.output is None:
            return
        label, reason = obs.output.label, mask_display(obs.output.reason)[:200]
        await self.cs.post_signal(job.call_id, job.turn, "sentiment", label, reason)
        self._score(job, sc.SENTIMENT, label, trace_id, obs_id, reason)
        watch, lock = self._watch(job.call_id)
        async with lock:
            ivs = decide_mood(watch, job.turn, label, None, job.agent)
        await self._post_all(job, ivs)

    async def _quality(self, job: TurnJob) -> None:
        obs, trace_id, obs_id = await self._observe(job, "quality", run_quality(
            self.model, job.agent_text, job.untrusted, OBSERVER_TIMEOUT_S))
        q: QualityOut | None = obs.output
        if q is None:
            return
        reason = mask_display(q.reason)[:200]
        await self.cs.post_signal(job.call_id, job.turn, "quality", "ok" if q.on_policy and q.grounded and q.progressed else "weak", reason)
        for name, value in ((sc.QUALITY_ON_POLICY, q.on_policy), (sc.QUALITY_GROUNDED, q.grounded),
                            (sc.QUALITY_PROGRESSED, q.progressed)):
            self._score(job, name, value, trace_id, obs_id, reason)
        watch, lock = self._watch(job.call_id)
        async with lock:
            ivs = decide_mood(watch, job.turn, None, q, job.agent)
        await self._post_all(job, ivs)

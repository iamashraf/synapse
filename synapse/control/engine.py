"""The observers' engine: each observer judges one line on its own and returns a coverage status; code picks the rules.

Nothing here is on the reply path. The worker never calls this service and never waits for it; a verdict is recorded and
gates nothing. An intervention is only a proposal: it goes out only when its kind is listed (OBSERVER_INTERVENTIONS) and
cites the signal seq that backs it, and call-state checks both again."""
import asyncio
import logging
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry.propagate import extract

from synapse.control import scores as sc
from synapse.control.client import CallStateControl
from synapse.control.observers import (ObserverModel, Observation, QualityOut, ReviewOut, run_guard, run_quality, run_review, score_review,
                                       run_sentiment)
from synapse.control.supervisor import CallWatch, Conflict, Intervention, ask_supervisor, decide_guard, decide_mood
from synapse.guard import mask_display
from synapse.providers.registry import span_tags
from synapse.tracing import call_attributes

from synapse.usage import UsageLedger, log_usage_summary

log = logging.getLogger("synapse.control.engine")


def env_number(name: str, default, kind=float):
    """A number from the environment. A bad value logs and keeps the default: the service must not crash-loop on a typo."""
    try:
        return kind(os.environ.get(name, default))
    except ValueError:
        log.error("%s is not a number: using %s", name, default)
        return default


QUALITY_EVERY = 3
GUARD_TIMEOUT_S = env_number("GUARD_TIMEOUT_S", 3.0)
OBSERVER_TIMEOUT_S = 5.0
REVIEW_TIMEOUT_S = 30.0
MAX_WATCHES = 256
STATUS_OF = {"SpendCap": "spend_cap", "CapUnreadable": "cap_unreadable", "TimeoutError": "timeout", "NoPrompt": "no_prompt",
             "NoModel": "no_model", "TypeError": "no_model", "AuthenticationError": "no_model"}


def status_of(obs: Observation) -> str:
    return ("ok_stronger" if obs.model else "ok") if obs.output is not None else STATUS_OF.get(obs.error or "", "error")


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
    carrier: dict[str, str]
    public: list[str] = field(default_factory=list)  # declared-public field values of the tool results: shown as given, not masked again


class Engine:
    def __init__(self, model: ObserverModel | None, cs: CallStateControl, sink: sc.ScoreSink, tracer: Any, prompts: dict[str, str],
                 guard: bool = True, models: dict[str, ObserverModel | None] | None = None, kinds: frozenset[str] = frozenset()):
        """model: the default for every observer; models: one per observer name (observer.<name> bindings), None when it
        could not be built. kinds: the intervention kinds this service may propose (empty: score-only)."""
        self.guard, self.kinds = guard, kinds
        self.model, self.cs, self.sink, self.tracer, self.prompts = model, cs, sink, tracer, prompts
        self.models = models or {}
        self._watches: OrderedDict[str, CallWatch] = OrderedDict()
        self._ledgers: OrderedDict[str, UsageLedger] = OrderedDict()
        self._told: set[tuple[str, str]] = set()

    def _m(self, name: str) -> ObserverModel | None:
        return self.models[name] if name in self.models else self.model

    def _timeout(self, name: str, default: float) -> float:
        """The observer.<name> binding's timeout_s when it sets one, else this observer's default."""
        m = self._m(name)
        t = getattr(getattr(getattr(m, "_sdk", None), "resolved", None), "timeout_s", None)
        return float(t) if isinstance(t, (int, float)) and t > 0 else default

    def _watch(self, call_id: str) -> CallWatch:
        if call_id in self._watches:
            self._watches.move_to_end(call_id)  # least recently used goes first: a long call keeps its state
        else:
            self._watches[call_id] = CallWatch()
            while len(self._watches) > MAX_WATCHES:
                self._watches.popitem(last=False)
        return self._watches[call_id]

    def _ledger(self, call_id: str) -> UsageLedger:
        led = self._ledgers.setdefault(call_id, UsageLedger())
        while len(self._ledgers) > MAX_WATCHES:
            old, _ = self._ledgers.popitem(last=False)
            log.warning("cost ledger evicted before the call ended: call=%s", old)
        return led

    async def handle(self, job: TurnJob) -> dict[str, str]:
        """Every observer this line needs, at once; {observer: coverage status}. One failing never stops another."""
        names = (["guard"] if self.guard and job.caller_text else []) + (["sentiment"] if job.caller_text else []) \
            + (["quality"] if job.agent_text and (job.final or job.turn % QUALITY_EVERY == 0) else [])
        got = await asyncio.gather(*(self.observe(n, job) for n in names))
        return dict(zip(names, got))

    async def observe(self, name: str, job: TurnJob) -> str:
        """One observer on one line; its coverage status. Never raises."""
        token = otel_context.attach(extract(job.carrier))
        try:
            return await {"guard": self._guard, "sentiment": self._sentiment, "quality": self._quality}[name](job)
        except Exception as e:
            log.warning("observer part failed: %s observer=%s call=%s", type(e).__name__, name, job.call_id)
            return "error"
        finally:
            otel_context.detach(token)

    def end_call(self, call_id: str) -> None:
        """The call is over and every observer is done with it: log its cost by role once, tokens only."""
        self._watches.pop(call_id, None)
        if call_id in self._ledgers:
            log_usage_summary(self._ledgers.pop(call_id), call_id, None, log, service="control")

    async def _observe(self, job_call: str, carrier: dict, name: str, model: ObserverModel, coro) -> tuple[Observation, str, str]:
        """One generation span per observer call: tokens and the agent name, never text."""
        span = self.tracer.start_span(f"observer.{name}", context=extract(carrier), attributes={
            **call_attributes(job_call, name), "gen_ai.agent.name": name, "langfuse.observation.type": "generation",
            "gen_ai.operation.name": "chat", "gen_ai.request.model": model.model,
            **span_tags(getattr(getattr(model, "_sdk", None), "resolved", None))})
        try:
            obs = await coro
            u = obs.usage
            self._ledger(job_call).record_counts("reviewer" if name == "reviewer" else "observer", u, obs.model or model.model)
            span.set_attributes({"gen_ai.usage.input_tokens": u.input_tokens, "gen_ai.usage.output_tokens": u.output_tokens,
                                 "gen_ai.usage.cache_read_input_tokens": u.cache_read_tokens,
                                 "gen_ai.usage.cache_creation_input_tokens": u.cache_creation_tokens})
            if obs.error:
                span.set_attribute("synapse.observer.error", obs.error)
            ctx = span.get_span_context()
            return obs, f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
        finally:
            span.end()

    async def _run(self, job: TurnJob, name: str, prompt: str, call) -> tuple[Observation, str | None, str | None]:
        """No prompt or no model: the status says so and no model is called."""
        model = self._m(name)
        if getattr(self.cs, "forbidden", False):
            return Observation(prompt, error="NoIdentity"), None, None
        if prompt not in self.prompts:
            return Observation(prompt, error="NoPrompt"), None, None
        if model is None:
            return Observation(prompt, error="NoModel"), None, None
        return await self._observe(job.call_id, job.carrier, prompt, model, call(model))

    def _score(self, job: TurnJob, name: str, value, trace_id, obs_id, comment: str = "") -> None:
        self.sink.put(sc.Score(name, value, job.call_id, job.turn, trace_id, obs_id, mask_display(comment)[:200]))

    async def _decided(self, job: TurnJob, ivs: list[Intervention], evidence: int | None, by: str, why: str) -> None:
        """The call story's record of one decision: a supervisor row per intervention, or one "none". why: the model's own
        reason, or why nothing was chosen; a rule's intervention carries its own."""
        for iv in ivs:
            await self.cs.post_signal(job.call_id, job.turn, "supervisor", iv.kind, why if by == "model" else iv.reason, by=by,
                                      code=iv.code, sent=self._sends(iv, evidence))
        if not ivs:
            await self.cs.post_signal(job.call_id, job.turn, "supervisor", "none", why, by=by)

    def _sends(self, iv: Intervention, evidence: int | None) -> bool:
        return iv.kind in self.kinds and evidence is not None

    async def _propose(self, job: TurnJob, ivs: list[Intervention], evidence: int | None) -> set[str]:
        """Only listed kinds, and only with the signal seq that backs them; call-state decides. The kinds it accepted."""
        landed: set[str] = set()
        for iv in ivs:
            if not self._sends(iv, evidence):
                why = "not listed (score-only)" if iv.kind not in self.kinds else "its signal did not land"
                if (job.call_id, iv.kind) not in self._told:
                    if len(self._told) > 4096:
                        self._told.clear()
                    self._told.add((job.call_id, iv.kind))
                    log.info("intervention not proposed: %s kind=%s call=%s", why, iv.kind, job.call_id)
                continue
            if await self.cs.post_intervention(job.call_id, iv, job.turn, [evidence]):
                landed.add(iv.kind)
            self._score(job, sc.INTERVENTION, iv.kind, None, None, iv.reason)
        return landed

    async def _guard(self, job: TurnJob) -> str:
        obs, trace_id, obs_id = await self._run(job, "guard", "guardrail", lambda m: run_guard(
            m, job.caller_text, job.untrusted, job.summary, self._timeout("guard", GUARD_TIMEOUT_S), job.public))
        if obs.output is None:
            await self.cs.post_verdict(job.call_id, job.turn, "error", "none", obs.error or "error")
            await self.cs.post_signal(job.call_id, job.turn, "guard", "error", obs.error or "")
            return status_of(obs)
        risk, reason = obs.output.risk, mask_display(obs.output.reason)[:200]
        verdict = "pass" if risk in ("none", "low") else "block"
        seq = await self.cs.post_signal(job.call_id, job.turn, "guard", risk, reason)
        watch = self._watch(job.call_id)
        decision = decide_guard(watch, job.turn, risk)
        by, why = "rules", "already locked"  # a risky turn the rules leave alone: the call is locked
        if isinstance(decision, Conflict):
            sup, said = self._m("supervisor"), None
            if "supervisor" in self.prompts and sup is not None:
                decision, said = await ask_supervisor(sup, decision, self.prompts["supervisor"], self._timeout("supervisor", OBSERVER_TIMEOUT_S), self._ledger(job.call_id))
            else:
                decision = [Intervention("flag", reason="supervisor unavailable", signals=decision.signals)]
            if said is not None:
                by, why = "model", said
        landed = await self._propose(job, decision, seq)
        if "lock" in landed:
            watch.locked = True
        elif any(i.kind == "lock" for i in decision):  # refused or never sent: a person must look, and the lock is proposed again
            await self._propose(job, [Intervention("flag", reason="lock not applied", signals=decision[0].signals)], seq)
        await self.cs.post_verdict(job.call_id, job.turn, verdict, risk, reason)
        self._score(job, sc.GUARD_RISK, risk, trace_id, obs_id, reason)
        self._score(job, sc.GUARD_VERDICT, verdict, trace_id, obs_id)
        if risk in ("medium", "high"):
            await self._decided(job, decision, seq, by, why)
        return status_of(obs)

    async def _sentiment(self, job: TurnJob) -> str:
        obs, trace_id, obs_id = await self._run(job, "sentiment", "sentiment", lambda m: run_sentiment(
            m, job.caller_text, job.summary, self._timeout("sentiment", OBSERVER_TIMEOUT_S)))
        if obs.output is None:
            return status_of(obs)
        label, reason = obs.output.label, mask_display(obs.output.reason)[:200]
        seq = await self.cs.post_signal(job.call_id, job.turn, "sentiment", label, reason)
        self._score(job, sc.SENTIMENT, label, trace_id, obs_id, reason)
        ivs = decide_mood(self._watch(job.call_id), job.turn, label)
        await self._propose(job, ivs, seq)
        await self._decided(job, ivs, seq, "rules", "no rule fired")
        return status_of(obs)

    async def _quality(self, job: TurnJob) -> str:
        obs, trace_id, obs_id = await self._run(job, "quality", "quality", lambda m: run_quality(
            m, job.agent_text, job.untrusted, self._timeout("quality", OBSERVER_TIMEOUT_S), job.public))
        q: QualityOut | None = obs.output
        if q is None:
            return status_of(obs)
        reason = mask_display(q.reason)[:200]
        # every tool result withheld from the judge: "not grounded" is not a finding, it cannot be checked
        blind = bool(job.untrusted) and all(t.rsplit(": ", 1)[-1] == "withheld" for t in job.untrusted)
        verdict = "ok" if q.on_policy and q.grounded and q.progressed else "unverifiable" if blind and q.on_policy and q.progressed else "weak"
        await self.cs.post_signal(job.call_id, job.turn, "quality", verdict, reason)
        for name, value in ((sc.QUALITY_ON_POLICY, q.on_policy), (sc.QUALITY_GROUNDED, q.grounded),
                            (sc.QUALITY_PROGRESSED, q.progressed)):
            self._score(job, name, value, trace_id, obs_id, reason)
        return status_of(obs)

    async def review(self, call_id: str, carrier: dict[str, str] | None = None) -> str:
        """The post-call review of an ended call: masked transcript and decision codes in, the review out to call-state
        (which masks it again and forwards the score to Langfuse). Its cost is booked under role "reviewer". Never raises."""
        job = TurnJob(call_id, 0, "", "", "", [], "", True, carrier or {})
        try:
            if getattr(self.cs, "forbidden", False):
                return "error"
            if "reviewer" not in self.prompts or self._m("reviewer") is None:
                status = "no_prompt" if "reviewer" not in self.prompts else "no_model"
                await self.cs.post_review(call_id, {"status": status})
                return status
            inp = await self.cs.review_input(call_id)
            if inp is None or not inp.get("lines"):
                status = "error" if inp is None else "empty"
                await self.cs.post_review(call_id, {"status": status})
                return status
            model = self._m("reviewer")
            obs, trace_id, obs_id = await self._observe(call_id, job.carrier, "reviewer", model, run_review(
                model, inp["lines"], inp.get("decisions") or [], self._timeout("reviewer", REVIEW_TIMEOUT_S)))
            r: ReviewOut | None = obs.output
            status = status_of(obs)
            if r is None:
                await self.cs.post_review(call_id, {"status": status})
                return status
            s = score_review(r)
            led = UsageLedger()
            led.record_counts("reviewer", obs.usage, obs.model or model.model)
            try:
                cost = led.cost_usd()
            except KeyError:
                cost = 0.0
            await self.cs.post_review(call_id, {
                "status": "ok", "summary": mask_display(r.summary)[:1200], "quality": s["quality"], "quality_by": s["quality_by"],
                "went_well": [mask_display(t)[:400] for t in s["went_well"]], "went_badly": [mask_display(t)[:400] for t in s["went_badly"]],
                "questions": [{"turn": q["turn"], "about": mask_display(q["about"])[:400]} for q in s["questions"]],
                "partial": inp.get("decisions_state") != "ok", "model": (obs.model or model.model)[:64],
                "input_tokens": obs.usage.input_tokens, "output_tokens": obs.usage.output_tokens, "cost_usd": cost})
            self._score(job, sc.REVIEW_QUALITY, str(s["quality"]), trace_id, obs_id, f"{s['quality_by']}: {r.summary}")
            return status
        except Exception as e:
            log.warning("review failed: %s call=%s", type(e).__name__, call_id)
            return "error"

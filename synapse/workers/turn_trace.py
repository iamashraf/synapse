"""One span per caller turn, `turn N: <class>`, with a child span per stage at its real start and end, so Langfuse's
timeline shows where each second of the turn went. Built when the turn closes (the next caller line or the session's end):
the class and the latencies are known only then, and LiveKit's own turn spans cannot be re-parented. Stages are recorded
as plain tuples on the turn path; the spans are made one loop pass after the close. Ids, labels and numbers only, never a word of the call."""
import asyncio
import json
import time
from collections.abc import Mapping
from itertools import pairwise

from livekit.agents.telemetry import tracer
from opentelemetry import context as otel_context
from opentelemetry import trace

from synapse import otel
from synapse.errlog import warn_limited
from synapse.tracing import AGENT_KEY, TURN_KEYS, _count_moment

P = "synapse.turn."
CONTAINERS = ("turn_hook", "handoff")  # a stage inside one of these, in time, is its child
MAX_STAGES = 64
HANDOFF_STAGES = ("handoff_span", "handoff_switch", "handoff_callstate", "transfer_line_gap", "new_agent_gap")  # by agent pair


def _num(v) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


def _ns(t: float) -> int:
    return int(t * 1e9)


class _Turn:
    def __init__(self, index: int, agent: str, start: float | None = None, msg_id=None, hooked: bool = False):
        self.index, self.agent, self.start, self.msg_id, self.hooked = index, agent, start, msg_id, hooked
        self.stages: list[tuple] = []  # (name, start, end, attrs, agent)
        self.more = 0
        self.caller: dict = {}  # the caller line's metrics
        self.caller_seen = False  # its message item arrived
        self.eot: tuple[float, float] | None = None  # (probability, threshold) of the detector's last prediction
        self.answer: tuple[dict, dict] | None = None  # (metrics, taken evidence) of the first line that answers
        self.attrs: dict = {}  # the turn_metrics keys of the caller line and the answer
        self.handoff: dict | None = None
        self.knowledge = False
        self.tools: list[str] = []


class TurnTrace:
    """The call's turns. Turn 0 is what came before the first caller line. `root()` gives the context the turn spans hang
    on (LiveKit's session root); the context current at construction (the call's adopted trace) stands in for none.
    `pins(agent)` gives an agent's prompt and flow ids (common.job_pins): the spans are made after the turn, when the job
    may run another agent, so each span takes the pins of the agent its stage ran under."""

    def __init__(self, agent: str = "", root=None, pins=None):
        self._ctx = otel_context.get_current()
        self.root, self.pins = root, pins
        self.agent = agent
        self._eot: tuple[float, float] | None = None
        self.turn = _Turn(0, agent)
        self.longest: float | None = None  # the call's longest dead air so far: caller stop to first answer audio

    # --- recording, on the turn path: appends only

    def stage(self, name: str, start: float, end: float, attrs: Mapping | None = None) -> None:
        t = self.turn
        if len(t.stages) < MAX_STAGES:
            t.stages.append((name, start, max(start, end), dict(attrs or {}), self.agent))
        else:
            t.more += 1
        if name.startswith("tool "):
            t.tools.append(name[5:])

    def eot(self, probability: float, threshold: float) -> None:
        """The detector's verdict on the coming caller line: below the threshold the library waits its ceiling."""
        self._eot = (probability, threshold)

    def output(self, event: str, calls=()) -> None:
        """What the output check did with the model's text: clause (sent early), held (an announcement), dropped (at a call)."""
        now = time.time()
        self.stage("output_check", now, now, {P + "output": event, **({"synapse.tool.name": calls[0]} if calls else {})})

    def knowledge(self, status: str, seconds: float, dropped: int = 0, dropped_figure: int = 0) -> None:
        now = time.time()
        self.turn.knowledge = True
        self.stage("knowledge", now - seconds, now, {"synapse.knowledge.status": status, "synapse.knowledge.dropped": dropped,
                                                     "synapse.knowledge.dropped_figure": dropped_figure})

    def caller(self, message, agent: str = "") -> None:
        """The turn hook of `agent` starts on a caller line: the last turn closes and this one opens."""
        t = self.turn
        if t.hooked and not t.caller_seen and t.msg_id == getattr(message, "id", None):
            return
        self.agent = agent or self.agent
        self._open(message, hooked=True)

    def message(self, item, agent: str, line: Mapping, taken: dict | None) -> None:
        """Each message item (log_turn_metrics). A caller line opens a turn unless its hook already did; an agent line is a
        playout stage, and the first one that answers gives the turn its latencies."""
        metrics = dict(getattr(item, "metrics", None) or {})
        keys = {k: v for k, v in line.items() if k not in ("event", "call_id", "agent", "role", "line")}
        if item.role == "user":
            if not (self.turn.hooked and not self.turn.caller_seen):  # a typed line runs no hook
                self.agent = agent
                self._open(item, hooked=False)
            t = self.turn
            t.caller_seen = True
            t.caller |= metrics
            t.attrs |= keys
            return
        if item.role != "assistant":
            return
        self.agent = self.agent or agent  # after a hand-off the job's agent name is set late: handoff() named the new one
        self.turn.agent = self.turn.agent or self.agent
        start = _num(metrics.get("started_speaking_at")) or _num(getattr(item, "created_at", None)) or time.time()
        end = _num(metrics.get("stopped_speaking_at")) or start
        self.stage("playout", start, end, {**({P + "line": line["line"]} if line.get("line") else {}),
                                           P + "interrupted": bool(getattr(item, "interrupted", False)), P + "answer": taken is not None})
        t = self.turn
        if (h := t.handoff) is not None and start >= h["at"]:
            h.setdefault("first", start)
            if taken is not None:
                h.setdefault("line" if line.get("line") else "answer", start)  # code speaks a fixed line; the model, an answer
        if taken is not None and t.answer is None:
            t.answer = (metrics, taken)
            t.attrs |= keys

    def handoff(self, item, old: str, new: str) -> None:
        """The agent switch. Its span starts at the transfer tool that asked for it, if one ran in this turn, and ends at the
        new agent's first speech."""
        at = _num(getattr(item, "created_at", None)) or time.time()
        tool = next((s for s in reversed(self.turn.stages) if s[0] == "tool transfer"), None)
        self.turn.handoff = {"at": at, "start": tool[1] if tool else at, "from": old, "to": new}
        self.agent = new

    def _open(self, message, hooked: bool) -> None:
        metrics = dict(getattr(message, "metrics", None) or {})
        stop = _num(metrics.get("stopped_speaking_at"))
        if stop is None:  # the hook starts at the commit, end_of_turn_delay after the caller stopped; a typed line has neither
            stop = time.time() - (_num(metrics.get("end_of_turn_delay")) or 0.0)
        self.close()  # what was recorded before the hook stays with the last turn: the agent may still have been speaking
        t = self.turn = _Turn(self.turn.index + 1, self.agent, stop, getattr(message, "id", None), hooked)
        t.caller, t.eot, self._eot = metrics, self._eot, None

    # --- the close: spans are made here

    def close(self, final: bool = False) -> None:
        """End the open turn. Its spans are built on the loop's next pass, not on the caller line's path (about 25 us a span).
        `final` (the session's end) also counts the call's longest dead air, once."""
        t = self.turn
        self.turn = _Turn(t.index, self.agent)
        self.turn.caller_seen = True  # nothing joins a closed turn; what comes before the next caller line waits here
        try:
            root = (self.root() if self.root else None) or self._ctx  # now: livekit clears its root once the session closes
        except Exception as e:
            warn_limited("turn span", e)
            root = self._ctx
        if final:  # the session is over: nobody waits on the loop, and the job's flush must find the numbers
            self._emit_safe(t, root, final)
            return
        try:
            asyncio.get_running_loop().call_soon(self._emit_safe, t, root)
        except RuntimeError:  # no loop: now
            self._emit_safe(t, root)

    def _emit_safe(self, t: _Turn, root, final: bool = False) -> None:
        try:
            self._emit(t, root)
        except Exception as e:  # tracing never fails the call
            warn_limited("turn span", e)
        if final and self.longest is not None:
            otel.observe(__name__, "synapse.call.longest_dead_air", self.longest, unit="s", buckets=otel.TURN_BUCKETS)
            self.longest = None

    def _ids(self, agent: str) -> dict:
        """The agent's own name and pins on its spans, so CallSpanProcessor stamps none of the job's current agent."""
        if not agent:
            return {}
        try:
            pins = dict(self.pins(agent)) if self.pins else {}
        except Exception as e:
            warn_limited("turn span pins", e)
            pins = {}
        return {**pins, AGENT_KEY: agent}

    def _emit(self, t: _Turn, root) -> None:
        stages = list(t.stages)
        eot, hook, stt = (_num(t.caller.get(k)) for k in ("end_of_turn_delay", "on_user_turn_completed_delay", "transcription_delay"))
        if t.start is not None:
            if eot is not None:
                a = {P + "eot.delay_s": round(eot, 3), P + "eot.source": "model" if t.eot else "silence"}
                if t.eot:
                    a |= {P + "eot.probability": round(t.eot[0], 3), P + "eot.threshold": round(t.eot[1], 3),
                          P + "eot.ceiling_hit": t.eot[0] < t.eot[1]}
                stages.append(("eot_wait", t.start, t.start + eot, a, t.agent))
            if stt is not None:
                stages.append(("stt", t.start, t.start + stt, {}, t.agent))
            if hook is not None and not any(s[0] == "turn_hook" for s in stages):  # the hook's own timing (human.turn_hook) first
                commit = t.start + (eot or 0.0)
                stages.append(("turn_hook", commit, commit + hook, {}, t.agent))
        if hook is None:
            hook = next((s[2] - s[1] for s in stages if s[0] == "turn_hook"), None)
        if (h := t.handoff) is not None:
            stages.append(("handoff", h["start"], h.get("first") or time.time(),
                           {"synapse.handoff.from": h["from"], "synapse.handoff.to": h["to"]}, h["from"]))
        if not stages and t.start is None:
            return
        cls = self._class(t)
        latency = self._latency(t, eot, stt, hook)
        begin =t.start if t.start is not None else min(s[1] for s in stages)
        end = max([s[2] for s in stages] + [begin])
        attrs = {P + k: json.dumps(v) if isinstance(v, dict) else v for k, v in t.attrs.items() if k in TURN_KEYS} | {
            P + "index": t.index, P + "class": cls, P + "summary": self._summary(t, cls, latency),
            **{P + "latency." + k: round(v, 3) for k, v in latency.items()}, **self._ids(t.agent)}
        if t.eot:
            attrs[P + "eot.ceiling_hit"] = t.eot[0] < t.eot[1]
        if t.more:
            attrs[P + "stages_more"] = t.more
        span = tracer.start_span(f"turn {t.index}: {cls}", context=root, start_time=_ns(begin), attributes=attrs)
        containers: list[tuple[float, float, trace.Span]] = []
        for name, s0, s1, a, agent in sorted(stages, key=lambda s: (s[1], s[0] not in CONTAINERS)):
            parent = next((c[2] for c in reversed(containers) if c[0] <= s0 and s1 <= c[1] + 1e-6), span)
            child = tracer.start_span(name, context=trace.set_span_in_context(parent), start_time=_ns(s0),
                                      attributes={**self._ids(agent), **a})
            child.end(_ns(s1))
            if name == "handoff":  # synapse.moments{handoff}: one count per hand-off span, as when it was a moment
                _count_moment(name, a, child)
            if name in CONTAINERS:
                containers.append((s0, s1, child))
        span.end(_ns(end))
        self._metrics(t, cls, latency, stages)  # after the span: a metric fault never costs the turn its span

    def _metrics(self, t: _Turn, cls: str, latency: dict, stages: list) -> None:
        """synapse.turns and synapse.turn.stage for Grafana, which cannot read the spans. Labels: the agent, the class and
        the end-of-turn decision on e2e, the agent pair on the hand-off stages; never an id. About 7 to 11 us a value, built with the spans."""
        agent = {"gen_ai.agent.name": t.agent} if t.agent else {}
        eot = {"synapse.turn.eot": "held" if t.eot[0] < t.eot[1] else "fast"} if t.eot else \
            {"synapse.turn.eot": "silence"} if "eot" in latency else {}  # a typed line has no end-of-turn wait
        if t.start is not None:  # a caller line; turn 0 (the greeting) answers none
            otel.count(__name__, "synapse.turns", attrs={**agent, "synapse.turn.class": cls, **eot}, unit="{turn}")
        values = {"e2e" if k == "e2e_server" else k: v for k, v in latency.items()}
        if (h := t.handoff) is not None:
            if h["start"] < h["at"]:  # the transfer tool ran: its start to the agent switch, the old agent's speech included
                values["handoff_switch"] = h["at"] - h["start"]
            if hops := [s[2] - s[1] for s in stages if s[0] == "http handoff"]:
                values["handoff_callstate"] = sum(hops)
        pair = {"synapse.handoff.from": h["from"], "synapse.handoff.to": h["to"]} if h else {}
        for stage, v in values.items():
            attrs = pair if stage in HANDOFF_STAGES else {**agent, "synapse.turn.class": cls, **eot} if stage == "e2e" else \
                {**agent, **eot} if stage == "eot" else agent
            otel.observe(__name__, "synapse.turn.stage", v, {"synapse.turn.stage": stage, **attrs}, unit="s", buckets=otel.TURN_BUCKETS)
        if "e2e" in values:
            self.longest = max(self.longest or 0.0, values["e2e"])

    @staticmethod
    def _class(t: _Turn) -> str:
        if not t.index:
            return "opening"
        if t.handoff is not None or "transfer" in t.tools:
            return "handoff"
        if t.knowledge or any("knowledge" in n for n in t.tools):
            return "knowledge"
        return "tool" if t.tools else "no_tool"

    @staticmethod
    def _latency(t: _Turn, eot, stt, hook) -> dict[str, float]:
        """The numbers scripts/perf/traces.py reports: the first answering line's, the longest silence after a filler (its end to the
        next line's start), and the hand-off's gaps from the caller stop."""
        out = {k: v for k, v in (("eot", eot), ("stt", stt), ("turn_hook", hook)) if v is not None and v >= 0}
        if t.answer is not None:
            metrics, taken = t.answer
            e2e = _num(metrics.get("e2e_latency"))
            if e2e is None and t.start is not None and (spoke := _num(metrics.get("started_speaking_at"))) is not None:
                e2e = spoke - t.start
            ttft = [v for v in taken.get("model_ttft") or [] if _num(v) is not None and v >= 0]
            runs = [r["s"] for r in taken.get("tool_runs") or [] if _num(r.get("s")) is not None]
            for k, v in (("e2e_server", e2e), ("llm1", ttft[0] if ttft else None), ("llm2", ttft[1] if len(ttft) > 1 else None),
                         ("tts_ttfb", _num(metrics.get("tts_node_ttfb"))), ("tool", sum(runs) if runs else None)):
                if v is not None and v >= 0:
                    out[k] = v
        plays = sorted((s for s in t.stages if s[0] == "playout"), key=lambda s: s[1])
        if gaps := [b[1] - a[2] for a, b in pairwise(plays) if not a[3].get(P + "answer")]:   # a line that does not answer is a filler
            out["filler_silence"] = max(0.0, *gaps)
        if (h := t.handoff) is not None:
            if h.get("first") is not None:
                out["handoff_span"] = h["first"] - h["at"]
            if t.start is not None:
                out |= {k: h[n] - t.start for k, n in (("transfer_line_gap", "line"), ("new_agent_gap", "answer"))
                        if h.get(n) is not None and h[n] >= t.start}
        return out

    @staticmethod
    def _summary(t: _Turn, cls: str, latency: dict) -> str:
        """One plain line from ids and numbers: the kind of turn, who, and where its time went."""
        parts = [cls, f"{t.handoff['from']}>{t.handoff['to']}" if t.handoff else t.agent or "agent"]
        for k in ("e2e_server", "eot", "turn_hook", "llm1", "tool", "llm2", "tts_ttfb", "transfer_line_gap", "new_agent_gap"):
            if k in latency:
                parts.append(f"{k.removesuffix('_server')} {latency[k]:.2f}")
                if k == "eot" and t.eot and t.eot[0] < t.eot[1]:
                    parts.append("ceiling")
        return " ".join(parts)[:240]

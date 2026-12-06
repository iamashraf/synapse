"""The flow engine interface: what a worker needs from an engine that runs a declared call flow. No graph import here.
`PositionView` is plain data from call-state's flow view; `StepGuardLLM` keeps the model to the step's tools."""
from __future__ import annotations

import dataclasses
import functools
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Protocol

from livekit.agents import llm
from livekit.agents.llm import ChatChunk, FunctionToolCall
from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS, NOT_GIVEN

from synapse.tracing import DELEGATING_LLM_SPAN, emit_span
from synapse.workers.base import STEP_REFUSED_TOOL

log = logging.getLogger(__name__)


@functools.cache
def _known_tools() -> frozenset[str]:
    from synapse.tools.spec import builtin_specs  # here, not at import: the specs pull in the studio catalogue
    return frozenset(builtin_specs())


def _tool_label(name: str | None) -> str:
    """A model-chosen name leaves (log, span) only when it is a built-in or registered tool: a made-up one can carry digits ("pin_4821")."""
    from synapse.workers.connector_tools import registered  # here, as _known_tools: the worker modules import this one
    return name if name in _known_tools() or registered(name) else "unknown"


ENGINES =("direct", "langgraph")


async def confirm_over_without_engine(client, event: str) -> None:
    """The legacy path (no engine): a confirmation ended without a yes. Call-state still holds the confirm step, so the
    outcome is posted through the client's own flow routes, only while it still shows that step; a 409 is ignored.
    A call with no flow, or a client without flow routes, has nothing to tell."""
    try:
        d = await client.get_flow()
        if d.get("type") == "confirm" and "refused" not in d:
            await client.flow_event(event, d["step"], d["seq"])
    except Exception as e:  # the type only; the confirmation's own lines are said by the caller of this
        log.warning("call %s: confirmation outcome not posted: %s", getattr(client, "call_id", "?"), type(e).__name__)


@dataclass(frozen=True)
class PositionView:
    """Where the call is, as call-state reports it (not synapse.flow.machine.Position). `seq` is the transitions so far.
    The step body comes from the pinned flow's graph; without it the step has no tools."""
    flow: str
    version: str
    sha256: str
    step: str
    type: str
    deadline_in: float | None
    turns: int
    effects_done: bool
    seq: int
    agent: str | None = None
    tools: tuple[str, ...] = ()
    entry_line: str | None = None
    on: tuple[tuple[str, str], ...] = ()  # event -> next step
    lines: tuple[tuple[str, str], ...] = ()  # event -> the edge's line id
    line: str | None = None  # an `end` (or `say`) step's own line id
    required: bool = False  # say: repeat the line once if the caller cut it off
    prompt_line: str | None = None  # collect: the question's line id
    tries: int = 1  # collect: asks in total
    options: tuple[tuple[str, tuple[str, ...]], ...] = ()  # collect: label -> phrases
    goal: str = ""  # agent: the step's goal, shown to the agent as a note at step entry
    path: tuple[tuple[str, str], ...] = field(default=(), compare=False)  # the moves so far, oldest first: (destination step, event)

    @classmethod
    def from_view(cls, d: Mapping, graph: Mapping | None = None) -> PositionView:
        """`d` is call-state's flow view; `graph` its `flow/graph` answer's `graph` (the pinned flow, which never
        changes in a call). The step body comes from the graph only; no graph, or a step it lacks: no body."""
        deadline = d["deadline_in"]
        if d.get("studio_agents"):  # the call's pinned studio agents: verified once, before any step resolves one
            from synapse.workers import studio_agent
            studio_agent.register(d["studio_agents"])
        node = next((n for n in (graph or {}).get("nodes", ()) if n["id"] == d["step"]), None)
        edges = [e for e in (graph or {}).get("edges", ()) if node is not None and e["from"] == d["step"]]
        body = {} if node is None else {
            "agent": node.get("agent"), "tools": tuple(node.get("tools") or ()), "entry_line": node.get("entry_line"),
            "line": node.get("line"), "required": bool(node.get("required")), "prompt_line": node.get("prompt_line"),
            "tries": node.get("tries", 1), "options": tuple((k, tuple(v)) for k, v in (node.get("options") or {}).items()),
            "goal": node.get("goal") or "",
            "on": tuple((e["event"], e["to"]) for e in edges),
            "lines": tuple((e["event"], e["line"]) for e in edges if "line" in e)}
        return cls(flow=d["flow"], version=d["version"], sha256=d["sha256"], step=d["step"], type=d["type"],
                   deadline_in=None if deadline is None else float(deadline), turns=d["turns"],
                   effects_done=bool(d["effects_done"]), seq=d["seq"], **body,
                   path=tuple((t["step"], t["event"]) for t in d.get("path") or () if t["event"] not in ("spoken", "start")))

    @property
    def handoffs(self) -> tuple[str, ...]:
        return tuple(e.removeprefix("handoff_") for e, _ in self.on if e.startswith("handoff_"))

    @property
    def tool_names(self) -> frozenset[str]:
        """What the model may be offered at this step: its tools, plus `transfer` when it has a handoff edge, plus
        `request_human` (the agent holds that tool only when a person edge or the humans flag gave it one), plus `end_call`
        (held by every agent unless SYNAPSE_CLOSING_FEEDBACK=0: closing.py)."""
        if self.type in ("action", "confirm", "review"):  # call-state runs these; the model only answers a caller who talks
            return frozenset()
        return frozenset(self.tools) | ({"transfer"} if self.handoffs else frozenset()) | ({"request_human", "end_call"} if self.agent else frozenset())


class FlowRefused(Exception):
    """Call-state said no, or the graph and call-state disagreed. The reason is for logs and audit, never spoken."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class FlowEngine(Protocol):
    async def start(self) -> PositionView: ...  # read the position, realise its step
    async def deliver(self, event: str, detail: Mapping[str, str] | None = None) -> PositionView: ...  # a worker event
    async def observed(self, view: PositionView) -> None: ...  # call-state moved the position itself
    def llm(self, inner: llm.LLM) -> llm.LLM: ...  # the model path; reads the cached position only
    async def aclose(self) -> None: ...


def make_engine(name: str | None = None, **kw) -> FlowEngine:
    """The engine named by `name`, or by FLOW_ENGINE (default `direct`). An unknown name ends the worker at start-up."""
    name = os.environ.get("FLOW_ENGINE", "direct") if name is None else name
    if name not in ENGINES:
        raise SystemExit(f"FLOW_ENGINE must be one of: {', '.join(ENGINES)}")
    if name == "langgraph":
        from synapse.workers.flow_langgraph import LangGraphEngine  # the langgraph group is imported only when asked for
        return LangGraphEngine(**kw)
    from synapse.workers.flow_direct import DirectEngine
    return DirectEngine(**kw)


class StepGuardLLM(llm.LLM):
    """The session's model: the inner model, offered only the current step's tools (a connector tool too only when the
    step lists it; the registry gates it again). Every chunk is forwarded unchanged,
    except a tool call for a tool the step does not list: that call is renamed to the agent's `step_refused` tool, so
    the model gets a fixed refusal result and nothing is said as if the action happened. Never calls the service."""

    def __init__(self, inner: llm.LLM, view: Callable[[], PositionView | None]):
        super().__init__()
        self._inner, self._view = inner, view

    @property
    def label(self) -> str:
        return self._inner.label

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def provider(self) -> str:
        return self._inner.provider

    def chat(self, *, chat_ctx, tools=None, conn_options=DEFAULT_API_CONNECT_OPTIONS, parallel_tool_calls=NOT_GIVEN,
             tool_choice=NOT_GIVEN, extra_kwargs=NOT_GIVEN) -> llm.LLMStream:
        view = self._view()
        self._admit(view)
        allowed = view.tool_names if view is not None else frozenset()  # no position: no tools
        return _GuardStream(self, chat_ctx=chat_ctx, tools=[t for t in tools or [] if t.id in allowed],
                            conn_options=conn_options, allowed=allowed,
                            extra=(parallel_tool_calls, tool_choice, extra_kwargs))

    def _admit(self, view: PositionView | None) -> None:
        """A hook for a subclass: raise to refuse a request before any token. The guard itself refuses nothing."""

    async def aclose(self) -> None:
        await super().aclose()
        await self._inner.aclose()


class _GuardStream(llm.LLMStream):
    # a delegating stream, as livekit's fallback adapter is: its own span name, no per-attempt span, no usage of its own
    # (the inner stream's llm_request is the one generation); metrics_collected still fires for the cost ledger
    _llm_request_span_name: ClassVar[str] = DELEGATING_LLM_SPAN
    _llm_attempt_span_name: ClassVar[str | None] = None
    _genai_operation_name: ClassVar[str | None] = None

    def __init__(self, guard: StepGuardLLM, *, chat_ctx, tools, conn_options, allowed, extra):
        super().__init__(guard, chat_ctx=chat_ctx, tools=tools, conn_options=conn_options)
        self._guard, self._allowed, self._extra = guard, allowed, extra

    async def _run(self) -> None:
        parallel, choice, kwargs = self._extra
        # the inner model's own retries are off: this stream's retry covers the request once
        opts = dataclasses.replace(self._conn_options, max_retry=0)
        async with self._guard._inner.chat(chat_ctx=self._chat_ctx, tools=self._tools, conn_options=opts,
                                           parallel_tool_calls=parallel, tool_choice=choice, extra_kwargs=kwargs) as stream:
            async for chunk in stream:
                self._event_ch.send_nowait(self._checked(chunk))

    def _checked(self, chunk: ChatChunk) -> ChatChunk:
        if chunk.delta is None or all(c.name in self._allowed for c in chunk.delta.tool_calls):
            return chunk
        calls = []
        for c in chunk.delta.tool_calls:
            if c.name not in self._allowed:
                name = _tool_label(c.name)  # never the arguments, never free text
                log.warning("tool %s is not in this step's list: refused", name)
                # the only place that knows the tried name; the worker's span processor stamps the call on it
                emit_span("tool.refused", {"synapse.tool.name": name, "synapse.tool.outcome": "refused", "synapse.tool.reason": "tool_not_in_step"})
                c = FunctionToolCall(name=STEP_REFUSED_TOOL, arguments="{}", call_id=c.call_id)
            calls.append(c)
        return chunk.model_copy(update={"delta": chunk.delta.model_copy(update={"tool_calls": calls})})

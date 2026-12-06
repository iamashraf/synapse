"""Flow validation. `validate_structure` checks the graph alone (no catalogue, no prompts); every issue is reported,
not just the first. Pure: the document is never changed."""
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from synapse import specialists
from synapse.errlog import warn_limited
from synapse.flow.catalogue import DEFAULT, RESERVED, Catalogue
from synapse.flow.model import MAX_EVENTS, ActionStep, AgentStep, CollectStep, ConfirmStep, EndStep, FlowDoc, ReviewStep, Step
from synapse.prompts.registry import PROMPTS_ROOT, load_active
from synapse.studio.blocks.common import check_text
from synapse.studio.catalogue import FRONT_DOOR_NAMES, PLANNED

# Names a step may never list as a connector tool, even in load mode: built-ins (a studio catalogue may leave one out),
# front-door tools, the planned open_dispute and the control names.
NOT_CONNECTORS: frozenset[str] = frozenset(t.name for t in DEFAULT.tools) | FRONT_DOOR_NAMES | PLANNED | RESERVED

# The events each step type must have a target for. Optional families are in PREFIXES_BY_TYPE.
EVENTS_BY_TYPE: dict[str, frozenset[str]] = {
    "say": frozenset({"ok", "timeout"}),
    "collect": frozenset({"unclear", "timeout"}),  # plus choice_<label> for every option
    "agent": frozenset({"timeout", "max_turns"}),
    "confirm": frozenset({"yes", "no", "unclear", "failed", "timeout"}),
    "review": frozenset({"approved", "edited", "rejected", "timeout"}),  # call-state's own events, from a person's decision or the clock
    "action": frozenset({"ok", "refused", "error"}),
    "end": frozenset(),
    "escalate": frozenset(),
}
# Events the type may also emit: `handoff_<agent>` and `confirm_<tool>` are what let `transfer` and a state-changing
# tool exist in an agent step. `choice_<label>` is required, one per option.
PREFIXES_BY_TYPE: dict[str, tuple[str, ...]] = {"collect": ("choice_",), "agent": ("handoff_", "confirm_")}
TERMINAL = frozenset({"end", "escalate"})
# A collect label may not be any fixed event name: `unclear` is the classifier's fallback, so an option with that label
# could not be told from it.
RESERVED_LABELS = frozenset().union(*EVENTS_BY_TYPE.values())


@dataclass(frozen=True)
class Issue:
    code: str
    step: str | None
    message: str


@dataclass(frozen=True)
class Report:
    issues: tuple[Issue, ...]

    @property
    def ok(self) -> bool:
        return not self.issues


def required_events(step: Step) -> frozenset[str]:
    extra = frozenset(f"choice_{label}" for label in step.options) if isinstance(step, CollectStep) else frozenset()
    return EVENTS_BY_TYPE[step.type] | extra


def event_allowed(step: Step, event: str) -> bool:
    if event in required_events(step):
        return True
    if isinstance(step, CollectStep):
        return False  # a choice event must name one of its options
    return any(event.startswith(p) and len(event) > len(p) for p in PREFIXES_BY_TYPE.get(step.type, ()))


def _successors(doc: FlowDoc, step_id: str) -> set[str]:
    return {t for t in doc.steps[step_id].on.values() if t in doc.steps}


def _reach(roots: set[str], edges: dict[str, set[str]]) -> set[str]:
    seen, queue = set(roots), deque(roots)
    while queue:
        for nxt in edges.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return seen


def validate_structure(doc: FlowDoc) -> list[Issue]:
    issues: list[Issue] = []

    def add(code: str, step: str | None, message: str) -> None:
        issues.append(Issue(code, step, message))

    if doc.start not in doc.steps:
        add("start_missing", None, f"start step {doc.start} is not a step")
    for sid, step in doc.steps.items():
        if len(step.on) > MAX_EVENTS:
            add("too_many_events", sid, f"{len(step.on)} events, at most {MAX_EVENTS}")
        for event, target in step.on.items():
            if target not in doc.steps:
                add("target_missing", sid, f"event {event} goes to {target}, which is not a step")
            if not event_allowed(step, event):
                add("event_not_allowed", sid, f"a {step.type} step cannot emit {event}")
        for event in sorted(step.lines.keys() - step.on.keys()):
            add("edge_line_no_edge", sid, f"a line is set for {event}, which is not an event of this step")
        for event in sorted(required_events(step) - step.on.keys()):
            add("event_missing", sid, f"a {step.type} step needs a target for {event}")
        if isinstance(step, CollectStep):
            for label in sorted(step.options.keys() & RESERVED_LABELS):
                add("option_label_reserved", sid, f"option label {label} is a fixed event name")
        targets = set(step.on.values())
        if targets == {sid}:
            add("self_loop", sid, "every exit returns to this step")

    if not any(s.type in TERMINAL for s in doc.steps.values()):
        add("no_terminal", None, "no end or escalate step")

    edges = {sid: _successors(doc, sid) for sid in doc.steps}
    if doc.start in doc.steps:
        reachable = _reach({doc.start}, edges)
        for sid in doc.steps:
            if sid not in reachable:
                add("unreachable", sid, "not reachable from start")
        back: dict[str, set[str]] = {sid: set() for sid in doc.steps}
        for sid, outs in edges.items():
            for t in outs:
                back[t].add(sid)
        can_exit = _reach({s for s, st in doc.steps.items() if st.type in TERMINAL}, back)
        for sid in doc.steps:
            if sid in reachable and sid not in can_exit:
                add("no_exit", sid, "no end or escalate step can be reached from here")

    # a cycle that waits for no one (confirm and action steps only) could spin without the caller or a timeout
    loose = {sid for sid, s in doc.steps.items() if s.type in ("confirm", "action")}
    loose_edges = {sid: edges[sid] & loose for sid in loose}
    for sid in sorted(loose):
        if sid in _reach(loose_edges[sid], loose_edges):
            add("cycle_unbounded", sid, "on a cycle of confirm and action steps with no agent, collect or say")
    return issues


def _known_agent(name: str, cat: Catalogue = DEFAULT) -> bool:
    return name == specialists.FRONT_DOOR or name in specialists.names() or name in cat.agents


def _prompt_active(agent: str, root: Path, cache: dict[str, bool]) -> bool:
    if agent not in cache:
        try:
            load_active(agent, root)
            cache[agent] = True
        except Exception as e:  # any registry fault (missing, no active version, hash mismatch) means not usable
            warn_limited("prompt registry", e)  # a fixed site: a draft's agent name is not trusted text
            cache[agent] = False
    return cache[agent]


def validate_policy(doc: FlowDoc, cat: Catalogue = DEFAULT, *, prompts_root: Path = PROMPTS_ROOT) -> list[Issue]:
    """What the flow may name and grant. It can only restrict: call-state still enforces policy when it runs."""
    issues: list[Issue] = []

    def add(code: str, step: str | None, message: str) -> None:
        issues.append(Issue(code, step, message))

    prompts: dict[str, bool] = {}
    incoming: dict[str, list[tuple[str, str]]] = {sid: [] for sid in doc.steps}
    for sid, step in doc.steps.items():
        for event, target in step.on.items():
            if target in incoming:
                incoming[target].append((sid, event))

    for sid, step in doc.steps.items():
        for line in (getattr(step, "line", None), getattr(step, "entry_line", None), getattr(step, "prompt_line", None)):
            if line is not None and line not in cat.line_ids:
                add("unknown_line", sid, f"line {line} is not a fixed line")
        for event, line in step.lines.items():
            built = cat.built_line(line)
            if built is None and line not in cat.line_ids:
                add("unknown_line", sid, f"edge line {line} on {event} is not a fixed or built line")
            elif built is not None and not event.startswith(built.events):
                add("built_line_misplaced", sid, f"{line} cannot be spoken on {event}")
        if step.type == "escalate":
            pass  # live only with ESCALATION_HUMANS=1 (call-state routes); a flow that has one still validates
        elif isinstance(step, CollectStep):
            if step.slot == "verification":
                add("kind_unsupported", sid, "collect kind verification is not available yet")
        elif isinstance(step, AgentStep):
            _agent_policy(doc, cat, sid, step, add, prompts, prompts_root)
            _goal_policy(cat, sid, step, add)
        elif isinstance(step, ConfirmStep):
            _confirm_policy(doc, cat, sid, step, add)
        elif isinstance(step, ReviewStep):
            _review_policy(doc, cat, sid, step, add, incoming[sid])
        elif isinstance(step, ActionStep):
            if step.action not in cat.runnable_actions:
                add("action_not_runnable", sid, f"{step.action} is not an action call-state can run in a step")
            if specialists.state_changing(step.action):
                entered = incoming[sid]
                confirmed = {(src, ev) for src, ev in entered if doc.steps[src].type == "confirm" and ev == "yes"}
                if doc.start == sid or any(e not in confirmed for e in entered):
                    add("action_unconfirmed", sid, f"{step.action} changes state and is reachable without a confirmed yes")
    return issues


def _agent_policy(doc, cat, sid, step, add, prompts, prompts_root) -> None:
    known = _known_agent(step.agent, cat)
    studio = step.agent in cat.agents and step.agent not in specialists.names() | {specialists.FRONT_DOOR}
    if not known:
        add("unknown_agent", sid, f"agent {step.agent} is not the front door or a specialist")
    elif not studio and not _prompt_active(step.agent, prompts_root, prompts):
        add("agent_prompt_inactive", sid, f"agent {step.agent} has no usable active prompt")
    if studio:  # what its grants give it; call-state enforces the same set from the pinned definition
        allowed = frozenset().union(*(t.call_actions for t in cat.tools if step.agent in t.agents))
    else:
        allowed = specialists.allowed_actions(step.agent) if known else frozenset()
    for name in step.tools:
        tool = cat.tool(name)
        if tool is None:
            # a connector tool: call-state's connector_call decision is its policy, and a read needs no confirm edge
            if name in NOT_CONNECTORS or (cat.connectors is not None and name not in cat.connectors):
                add("unknown_tool", sid, f"tool {name} is not in the catalogue")
            continue
        if step.agent not in tool.agents:
            add("tool_not_for_agent", sid, f"tool {name} is not implemented for agent {step.agent}")
        if known and not tool.call_actions <= allowed:
            add("tool_not_in_policy", sid, f"policy does not allow {step.agent} to run {name}")
        if tool.state_changing and f"confirm_{name}" not in step.on:
            add("confirm_missing", sid, f"tool {name} changes state and needs a confirm_{name} event")
    for event, target in step.on.items():
        if event.startswith("confirm_"):
            tool_name = event.removeprefix("confirm_")
            dest = doc.steps.get(target)
            if tool_name not in step.tools or not isinstance(dest, ConfirmStep | ReviewStep) or dest.action != tool_name:
                add("confirm_target_wrong", sid, f"{event} must lead to a confirm or review step for {tool_name}, and the step must grant it")
        elif event.startswith("handoff_"):
            to = event.removeprefix("handoff_")
            dest = doc.steps.get(target)
            if to == "human":  # not an agent: the edge is the person_line trigger and leads to an escalate step
                if dest is None or dest.type != "escalate":
                    add("handoff_human_target_wrong", sid, f"{event} must lead to an escalate step")
            elif not _known_agent(to, cat):
                add("handoff_target_unknown", sid, f"{event}: {to} is not the front door or a specialist")
            elif to == step.agent:
                add("handoff_to_self", sid, f"{event} hands off to the same agent")
            elif not isinstance(dest, AgentStep) or dest.agent != to:
                add("handoff_target_wrong_agent", sid, f"{event} must lead to an agent step for {to}")


def _goal_policy(cat, sid, step, add) -> None:
    """The goal is text the model sees: one bounded line that names no tool the step does not grant. The tool-word check
    reads the catalogue itself, so it holds even when Studio's tool names were never registered."""
    # a handoff edge grants transfer at run time (workers.base _step_tools)
    granted = frozenset(step.tools) | ({"transfer"} if any(e.startswith("handoff_") and e != "handoff_human" for e in step.on) else set())
    for issue in check_text(step.goal, f"{sid}.goal", allowed_tools=granted, max_len=200):
        add("goal_invalid", sid, f"goal: {issue.message}")
    if step.goal and not step.goal.strip():
        add("goal_invalid", sid, "goal: text is only whitespace")
    tools = {t.name for t in cat.tools} | set(cat.connectors or ()) | RESERVED
    # an identifier (snake_case), or one of the fixed reserved words; any other plain word is prose, so a registered name
    # like "help" never refuses ordinary text (new tool names need an underscore: console tools_api.create_tool)
    named = {w for w in re.findall(r"[a-z_]+", step.goal.lower()) if "_" in w or w in RESERVED}
    for word in sorted(named & tools - granted):
        add("goal_names_tool", sid, f"goal names {word}, which this step does not grant")


def _confirm_policy(doc, cat, sid, step, add) -> None:
    tool = cat.tool(step.action)
    if tool is None:
        add("unknown_tool", sid, f"tool {step.action} is not in the catalogue")
        return
    if not tool.state_changing:
        add("confirm_target_wrong", sid, f"{step.action} does not change state, so it has nothing to confirm")
    for event in ("yes", "no", "unclear", "failed", "timeout"):
        dest = doc.steps.get(step.on.get(event, ""))
        back = isinstance(dest, AgentStep) and step.action in dest.tools
        if event == "timeout" and isinstance(dest, EndStep):
            continue  # a lapsed confirmation may end the call; it may never run the action
        # a yes may also run the confirmed action itself, in an action step for one of the tool's actions
        runs = event == "yes" and isinstance(dest, ActionStep) and dest.action in tool.call_actions
        if dest is not None and not (back or runs):
            add("confirm_not_returning", sid, f"{event} must lead to an agent step that grants {step.action}"
                + (" or an end step" if event == "timeout" else ""))


def _review_policy(doc, cat, sid, step, add, incoming) -> None:
    """A review sits between the agent's request and the caller's yes: entered only on the agent's confirm_<tool> edge, and a
    person's approval or edit always leads to a confirm step for the same tool, so the caller hears a fresh read-back."""
    tool = cat.tool(step.action)
    if tool is None or not tool.state_changing:
        add("review_target_wrong", sid, f"{step.action} is not a catalogue tool that changes state")
        return
    if any(ev != f"confirm_{step.action}" or not isinstance(doc.steps[src], AgentStep) for src, ev in incoming) or doc.start == sid:
        add("review_entered_wrong", sid, f"a review step is entered only on an agent step's confirm_{step.action} edge")
    for event in ("approved", "edited"):
        dest = doc.steps.get(step.on.get(event, ""))
        if dest is not None and not (isinstance(dest, ConfirmStep) and dest.action == step.action):
            add("review_skips_readback", sid, f"{event} must lead to a confirm step for {step.action}")
    for event in ("rejected", "timeout"):
        dest = doc.steps.get(step.on.get(event, ""))
        if dest is not None and not ((isinstance(dest, AgentStep) and step.action in dest.tools) or isinstance(dest, EndStep)):
            add("review_not_returning", sid, f"{event} must lead to an agent step that grants {step.action} or an end step")


def validate(doc: FlowDoc, cat: Catalogue = DEFAULT, *, prompts_root: Path = PROMPTS_ROOT) -> Report:
    return Report(tuple(validate_structure(doc)) + tuple(validate_policy(doc, cat, prompts_root=prompts_root)))

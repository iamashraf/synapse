"""Step templates: generators of plain 4b steps. The stored flow holds the expanded steps; no step type is added."""
import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from pydantic import Field, ValidationError

from synapse import specialists
from synapse.flow.catalogue import Catalogue
from synapse.flow.model import (STEP_ID, ActionStep, AgentStep, CollectStep, ConfirmStep, EndStep, Label, LineId,
                                MAX_EVENTS, Name, Phrase, SayStep, Step)
from synapse.flow.validate import RESERVED_LABELS
from synapse.studio.blocks.common import BlockError, BlockIssue, Strict, Text

TEMPLATE_KINDS = ("choice_menu", "confirmed_action", "say_then", "end_call", "lookup_then")
PREFIX = re.compile(r"[a-z][a-z0-9_]{0,9}")


class TemplateDef(Strict):
    name: Name
    title: Text(60)
    kind: Literal[TEMPLATE_KINDS]
    params: dict[str, Any]


class _ChoiceMenu(Strict):
    prompt_line: LineId
    options: dict[Label, list[Phrase]] = Field(min_length=2, max_length=6)
    tries: int = Field(ge=1, le=5)
    timeout_s: int = Field(ge=5, le=300)


class _ConfirmedAction(Strict):
    agent: Name
    tool: Name
    entry_line: LineId | None = None
    max_turns: int = Field(ge=1, le=500)
    timeout_s: int = Field(ge=5, le=1800)


class _SayThen(Strict):
    line: LineId
    required: bool = False
    timeout_s: int = Field(ge=5, le=120)


class _EndCall(Strict):
    line: LineId


class _LookupThen(Strict):
    action: Name
    timeout_s: int = Field(ge=5, le=60)


_PARAMS = {"choice_menu": _ChoiceMenu, "confirmed_action": _ConfirmedAction, "say_then": _SayThen,
           "end_call": _EndCall, "lookup_then": _LookupThen}
_MSG = {
    "param_invalid": "parameter is missing, unknown or out of range",
    "unknown_line": "line id is not a fixed line",
    "label_reserved": "option label is a reserved event name",
    "too_many_events": "menu has too many events",
    "tool_unknown": "tool is not in the catalogue",
    "tool_not_for_agent": "tool is not implemented for this agent",
    "tool_not_state_changing": "tool does not change state, so it has nothing to confirm",
    "action_not_runnable": "action cannot run in a step",
    "prefix_invalid": "prefix must match the prefix pattern",
    "target_missing": "an outcome has no target",
    "target_unknown": "a target names no outcome of this template",
    "target_invalid": "target is not a step id",
}


@dataclass(frozen=True)
class Expansion:
    entry: str
    steps: Mapping[str, Step]
    needs: tuple[str, ...]


def _issues(found: list[tuple[str, str]]) -> list[BlockIssue]:
    return [BlockIssue(code, path, _MSG[code]) for code, path in found]


def _parse(t: TemplateDef) -> tuple[Any, list[tuple[str, str]]]:
    try:
        return _PARAMS[t.kind].model_validate(t.params), []
    except ValidationError as e:
        return None, [("param_invalid", "params." + ".".join(str(p) for p in err["loc"]).rstrip(".")) for err in e.errors()]


def validate_template(t: TemplateDef, cat: Catalogue) -> list[BlockIssue]:
    p, found = _parse(t)
    if p is None:
        return _issues(found)
    for field in ("prompt_line", "entry_line", "line"):
        line = getattr(p, field, None)
        if line is not None and line not in cat.line_ids:
            found.append(("unknown_line", f"params.{field}"))
    if t.kind == "choice_menu":
        found += [("label_reserved", f"params.options.{k}") for k in p.options if k in RESERVED_LABELS]
        if len(p.options) + 2 > MAX_EVENTS:
            found.append(("too_many_events", "params.options"))
    elif t.kind == "confirmed_action":
        tool = cat.tool(p.tool)
        if tool is None:
            found.append(("tool_unknown", "params.tool"))
        else:
            if p.agent not in tool.agents:
                found.append(("tool_not_for_agent", "params.agent"))
            if not tool.state_changing:
                found.append(("tool_not_state_changing", "params.tool"))
    # a lookup never changes state, even an action call-state may run in a step (stricter than the flow catalogue)
    elif t.kind == "lookup_then" and (p.action not in cat.runnable_actions or specialists.state_changing(p.action)):
        found.append(("action_not_runnable", "params.action"))
    return _issues(found)


def _needs(t: TemplateDef, p: Any) -> tuple[str, ...]:
    return {"choice_menu": lambda: tuple(f"choice_{k}" for k in p.options) + ("unclear", "timeout"),
            "confirmed_action": lambda: ("timeout", "max_turns"),
            "say_then": lambda: ("ok", "timeout"),
            "end_call": lambda: (),
            "lookup_then": lambda: ("ok", "refused", "error")}[t.kind]()


def expand(t: TemplateDef, *, prefix: str, targets: Mapping[str, str], cat: Catalogue) -> Expansion:
    if not PREFIX.fullmatch(prefix):
        raise BlockError(tuple(_issues([("prefix_invalid", "prefix")])))
    issues = validate_template(t, cat)
    if issues:
        raise BlockError(tuple(issues))
    p = _PARAMS[t.kind].model_validate(t.params)
    needs = _needs(t, p)
    optional = lambda k: t.kind == "confirmed_action" and k.startswith("handoff_") and len(k) > len("handoff_")  # noqa: E731
    found = [("target_missing", f"targets.{n}") for n in needs if n not in targets]
    found += [("target_unknown", f"targets.{k}") for k in targets if k not in needs and not optional(k)]
    found += [("target_invalid", f"targets.{k}") for k, v in targets.items() if not STEP_ID.fullmatch(v)]
    if found:
        raise BlockError(tuple(_issues(found)))
    on = {k: targets[k] for k in targets}
    if t.kind == "choice_menu":
        sid = f"{prefix}_menu"
        steps = {sid: CollectStep(type="collect", slot="choice", options=p.options, prompt_line=p.prompt_line,
                                  tries=p.tries, timeout_s=p.timeout_s, on=on)}
    elif t.kind == "confirmed_action":
        sid, cid = f"{prefix}_agent", f"{prefix}_confirm"
        steps = {
            sid: AgentStep(type="agent", agent=p.agent, tools=[p.tool], entry_line=p.entry_line, max_turns=p.max_turns,
                           timeout_s=p.timeout_s, on={**on, f"confirm_{p.tool}": cid}),
            cid: ConfirmStep(type="confirm", action=p.tool, on={e: sid for e in ("yes", "no", "unclear", "failed", "timeout")}),
        }
    elif t.kind == "say_then":
        sid = f"{prefix}_say"
        steps = {sid: SayStep(type="say", line=p.line, required=p.required, timeout_s=p.timeout_s, on=on)}
    elif t.kind == "end_call":
        sid = f"{prefix}_end"
        steps = {sid: EndStep(type="end", line=p.line)}
    else:
        sid = f"{prefix}_lookup"
        steps = {sid: ActionStep(type="action", action=p.action, timeout_s=p.timeout_s, on=on)}
    return Expansion(sid, steps, needs)

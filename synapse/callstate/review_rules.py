"""Which pending actions a person must approve before they run: a small rules file (data, not code), plus any flow that routes a
tool's confirmation through a `review` step. With neither, nothing is reviewed and every call behaves as before.

REVIEW_RULES_FILE (JSON, optional):

    {"schema": 1, "deadline_s": 90, "lease_s": 30,
     "rules": [{"tool": "order_replacement_card", "approvers": ["agent", "supervisor"], "edit": ["card"]}]}

A rule names a catalogue tool that changes state. `approvers` are the console roles that may decide; `edit` the tool fields a
reviewer may change (only `card`, a handle of the caller's own cards, exists). A malformed file stops call-state: a rule that
silently dropped would let the action run unreviewed.
"""
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from synapse.flow.catalogue import DEFAULT, Catalogue
from synapse.policy.conditions import CARDLESS
from synapse.providers.config import ConfigError

DEADLINE_S, LEASE_S = 90, 30
ROLES = ("agent", "supervisor")


@dataclass(frozen=True)
class Need:
    """What a review of one pending action asks for."""
    tool: str
    approvers: tuple[str, ...]
    edit: tuple[str, ...]
    deadline_s: float
    lease_s: float


class _Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: str
    approvers: list[Literal["agent", "supervisor"]] = Field(min_length=1, max_length=2)
    edit: list[Literal["card"]] = Field(default_factory=list, max_length=1)


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    schema_: Literal[1] = Field(alias="schema")
    deadline_s: int = Field(DEADLINE_S, ge=30, le=300)
    lease_s: int = Field(LEASE_S, ge=10, le=120)
    rules: list[_Rule] = Field(default_factory=list, max_length=32)

    @field_validator("rules")
    @classmethod
    def _one_each(cls, v):
        if len({r.tool for r in v}) != len(v):
            raise ValueError("one rule per tool")
        return v


@dataclass(frozen=True)
class Rules:
    deadline_s: float = DEADLINE_S
    lease_s: float = LEASE_S
    by_tool: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = ()  # (tool, approvers, edit)

    def need(self, tool: str, review_step_timeout: float | None) -> Need | None:
        """The review this tool's pending action needs: a rule's, or the flow's review step with the defaults; None for neither.
        A flow step's timeout is the deadline, so the step and the record share one clock reading."""
        rule = next((r for r in self.by_tool if r[0] == tool), None)
        if rule is None and review_step_timeout is None:
            return None
        approvers, edit = (rule[1], rule[2]) if rule else (ROLES, ())
        deadline = review_step_timeout if review_step_timeout is not None else self.deadline_s
        return Need(tool, approvers, edit, float(deadline), float(self.lease_s))


NONE = Rules()


def reviewable(cat: Catalogue = DEFAULT) -> dict[str, tuple[str, str, str] | None]:
    """What a review can hold, from catalogue metadata only: tool -> (request, confirm, run) for every flow catalogue tool that
    reads an action back and runs it, and tool -> None for a built-in tool spec that writes after a read-back but has no such
    actions (forget_me: its own routes record the yes and run it)."""
    from synapse.tools.spec import builtin_specs
    out: dict[str, tuple[str, str, str] | None] = {
        n: None for n, s in builtin_specs().items() if s.side_effect == "write" and s.confirm == "readback"}
    for t in cat.tools:
        req = [a for a in t.call_actions if a.startswith("request_")]
        conf = [a for a in t.call_actions if a.startswith("confirm_")]
        run = sorted(t.call_actions - set(req) - set(conf))
        if t.state_changing and len(req) == len(conf) == len(run) == 1:
            out[t.name] = (req[0], conf[0], run[0])
    return out


def parse(text: str, source: str = "REVIEW_RULES_FILE") -> Rules:
    try:
        f = _File.model_validate(json.loads(text))
    except (ValueError, ValidationError) as e:  # the field names only, never the values
        where = ", ".join(".".join(map(str, err["loc"])) for err in e.errors()) if isinstance(e, ValidationError) else "json"
        raise ConfigError(f"{source}: invalid ({where})") from None
    known = reviewable()
    for r in f.rules:
        if r.tool not in known:
            raise ConfigError(f"{source}: rules: not a reviewable tool")
        if r.edit and (known[r.tool] is None or set(known[r.tool]) <= CARDLESS):
            raise ConfigError(f"{source}: rules: this tool has no card to edit")
    return Rules(f.deadline_s, f.lease_s, tuple((r.tool, tuple(dict.fromkeys(r.approvers)), tuple(r.edit)) for r in f.rules))


def load(path: str | None = None) -> Rules:
    """The rules from REVIEW_RULES_FILE; unset means none (nothing is reviewed unless a flow says so)."""
    path = path if path is not None else os.environ.get("REVIEW_RULES_FILE", "")
    if not path:
        return NONE
    try:
        text = Path(path).read_text()
    except OSError:
        raise ConfigError("REVIEW_RULES_FILE: cannot be read") from None
    return parse(text)

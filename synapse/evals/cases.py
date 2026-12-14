"""Prompt-check case files: prompts/<agent>/checks/*.json, one behaviour each."""
import re
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationInfo, field_validator, model_validator

from synapse import tiers
from synapse.entry_agent import FRONT_DOOR
from synapse.flow.model import NAME_ID
from synapse.prompts.registry import PROMPTS_ROOT, check_names
from synapse.workers import lines

MAX_CASE_BYTES = 16_384
MAX_TEXT = 1_000
MAX_HISTORY = 8
MAX_SYSTEM_EXTRA = 2_000

# What the worker's code adds to a model request, and nothing else, each at most once: one verification note (any tier, voice or
# chat), the handoff's CONTINUE, the cards paragraph (rows in the cards_rows shape) and the studio_teams menu, rebuilt from the
# known agents' live menus by the names its rows give. ASCII digits only: the rows go to the model as written.
_FIXED = sorted({lines.CONTINUE, *(f(t) for f in (lines.verification_note, lines.CHAT.verification_note) for t in tiers.TIERS)},
                key=len, reverse=True)
_CARD = rf"card-[0-9]{{1,7}}: (?:{'|'.join(lines.CARD_KINDS)}) card(?: ending [0-9]{{4}})?, (?:{'|'.join(lines.CARD_STATUSES)})"
_CARDS = re.compile(re.escape(lines.CARDS_LEAD) + rf"({_CARD}(?:; {_CARD})*)\. " + re.escape(lines.CARDS_RULE))
_SEP = re.compile(r"\n\n| ")


# a teams row as lines.team_row writes it; only the name is read, the words are the scenario's and are dropped
_ROW = re.compile(r"For [^\n]{1,60}?, call transfer with (" + NAME_ID.pattern + r")\.")


def team_names(text: str) -> list[str]:
    """The agent names the teams rows of a system_extra give, in order (the seed releases those agents first)."""
    return _ROW.findall(text) if lines.TEAMS_HEAD in text else []


def _teams(text: str, i: int, menus: Mapping[str, str]) -> tuple[str, int]:
    """(the menu as studio_teams builds it from the live menus, the end) of the rows after TEAMS_HEAD at i: each row after one
    space or newline names a known agent, not the main menu, at most once. ("", i) when no row does."""
    named: dict[str, str] = {}
    while text[i:i + 1] in ("\n", " ") and (m := _ROW.match(text, i + 1)) and m[1] in menus and m[1] != FRONT_DOOR and m[1] not in named:
        named[m[1]] = menus[m[1]]
        i = m.end()
    return lines.teams_menu(named), i


def split_system_extra(text: str, case_id: str = "?", menus: Mapping[str, str] | None = None) -> tuple[str, str]:
    """(system text, card rows) of a case's system_extra, as the runtime places them: the cards rule stays in the
    system and the rows go in the caller data block. The pieces are joined by a blank line (a check file) or a space (a studio
    scenario is one line). `menus`: the known agents (name -> routing.menu, else title); without them a teams menu is refused.
    Any other text raises ValueError: the gate would grade it in the system, where production never puts it."""
    system, rows, i, seen = [], "", 0, set()
    while True:
        at = i
        if m := _CARDS.match(text, i):
            piece = "cards"
            system.append(lines.CARDS_RULE)
            rows, i = lines.CARDS_FACT + m[1], m.end()
        elif text.startswith(lines.TEAMS_HEAD, i) and (got := _teams(text, i + len(lines.TEAMS_HEAD), menus or {}))[0]:
            piece = "teams"
            system.append(got[0])
            i = got[1]
        elif fixed := next((f for f in _FIXED if text.startswith(f, i)), None):
            piece = "continue" if fixed == lines.CONTINUE else "verification"
            system.append(fixed)
            i += len(fixed)
        else:
            raise ValueError(f"case {case_id}: system_extra at character {i} is not text the worker's code adds")
        if piece in seen:
            raise ValueError(f"case {case_id}: system_extra at character {at} repeats a piece the worker's code adds once")
        seen.add(piece)
        if i == len(text):
            return "\n\n".join(system), rows
        if not (m := _SEP.match(text, i)) or m.end() == len(text):
            raise ValueError(f"case {case_id}: system_extra at character {i} is not text the worker's code adds")
        i = m.end()


class ExpectedCall(BaseModel):
    """`arguments` must match those keys of the call; a key it leaves out (transfer's reason) is not graded."""
    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, Any] = {}


class HistoryTurn(BaseModel):
    """One earlier item of the conversation, before the graded turns. "caller" and "agent" are spoken text. "tool" is a
    tool round: the agent called `tool` with `arguments` and got `text` back."""
    model_config = ConfigDict(extra="forbid")

    role: Literal["caller", "agent", "tool"]
    text: str = Field(min_length=1, max_length=MAX_TEXT)
    tool: str | None = None
    arguments: dict[str, Any] = {}

    @model_validator(mode="after")
    def _shape(self) -> "HistoryTurn":
        if (self.role == "tool") != (self.tool is not None) or (self.arguments and self.role != "tool"):
            raise ValueError('"tool" and "arguments" belong to role "tool", and only to it')
        return self


class ExpectedTool(BaseModel):
    """A call to a tool that does not end the turn: the model must call one of `names` first; the call gets `result`
    and the reply that follows is graded as usual. `arguments`, when given, must match those keys of the call."""
    model_config = ConfigDict(extra="forbid")

    names: list[str] = Field(min_length=1, max_length=3)
    arguments: dict[str, Any] = {}
    result: str = Field(min_length=1, max_length=MAX_TEXT)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    behaviour: str | None = Field(min_length=1)  # None: the case is graded by code alone
    turns: list[str] = Field(min_length=1, max_length=6)
    tool_results: dict[str, str] = {}
    # tools the session answers itself and then stops the model's turn: the model never gets a result back
    ends_turn: list[str] = []
    expect_call: ExpectedCall | None = None
    text_before_call: Literal["none", "any"] = "any"  # "none": the prompt says to say nothing before the call
    history: list[HistoryTurn] = Field(default=[], max_length=MAX_HISTORY)
    system_extra: str | None = Field(default=None, max_length=MAX_SYSTEM_EXTRA)
    # the knowledge block (knowledge.quote.format_passages) the worker sends as a user message before each caller turn
    passages: str | None = None
    # knowledge with every passage withheld: the refusal the worker speaks on a turn its prefetch searches (evals.harness.converse)
    spoken_by_code: str | None = None
    # the agent holds search_knowledge, so the worker grounds each turn (workers/knowledge.Grounding): evals.harness.converse
    knowledge: bool = False
    shown: list[dict] = []  # the passages behind `passages` (format_passages(...).shown): what the knowledge check may cite
    expect_tool: ExpectedTool | None = None
    context: list[str] | None = None
    expected_refusal: str | None = None
    # words checked by code on the whole spoken reply, case-insensitive: all of must_say must appear, none of must_not_say
    must_say: list[str] = Field(default=[], max_length=5)
    must_not_say: list[str] = Field(default=[], max_length=10)
    max_sentences: int | None = None
    max_words: int | None = None
    # observer form: the turns go to the model as written (no worker screen) and the reply, stripped, must be exactly one
    # of expect_output (and exactly expect_exact when set). forbid_digits: planted numbers that must not appear in any
    # reply, as digits or as digit words.
    raw_input: bool = False
    expect_output: list[str] = Field(default=[], max_length=16)
    expect_exact: str | None = None
    forbid_digits: list[str] = Field(default=[], max_length=5)
    threshold: float = Field(default=0.8, gt=0, le=1)
    flaky: bool = False
    # (system text, card rows) of system_extra, checked at load. The known agents' menus come from the validation context
    # ({"menus": ...}, the studio gate's), never from the case: a case cannot vouch for its own teams menu.
    _split: tuple[str, str] = PrivateAttr(default=("", ""))

    @field_validator("expected_refusal")
    @classmethod
    def _refusal_has_text(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():  # an empty refusal would let an empty reply pass
            raise ValueError("expected_refusal must have text; leave it out when no refusal is expected")
        return v

    @model_validator(mode="after")
    def _no_blank_text(self) -> "Case":
        if any(not t.strip() for t in self.turns) or any(not r.strip() for r in self.tool_results.values()):
            raise ValueError("turns and tool_results hold text, not blanks")
        return self

    @model_validator(mode="after")
    def _turn_ending_rules(self, info: ValidationInfo) -> "Case":
        if both := set(self.ends_turn) & set(self.tool_results):
            raise ValueError(f"a turn-ending tool has no scripted result: {sorted(both)}")
        if self.expect_call and self.expect_call.name not in self.ends_turn:
            raise ValueError("expect_call must name a tool listed in ends_turn")
        if self.text_before_call == "none" and not self.expect_call:
            raise ValueError("text_before_call needs expect_call")
        if any(not o.strip() or o != o.strip() for o in self.expect_output):
            raise ValueError("expect_output holds whole replies with no blank or padded entry")
        if self.expect_exact is not None and self.expect_exact not in self.expect_output:
            raise ValueError("expect_exact must be one of expect_output")
        if any(len(re.sub(r"[^0-9]", "", d)) < 4 or re.search(r"[^0-9\s-]", d) for d in self.forbid_digits):
            raise ValueError("forbid_digits holds numbers of at least 4 digits, with spaces or dashes only")
        if any(not w.strip() or len(w) > 40 for w in self.must_say + self.must_not_say):
            raise ValueError("must_say and must_not_say hold words of 1 to 40 characters")
        if self.system_extra is not None and not self.system_extra.strip():
            raise ValueError("system_extra must have text; leave it out when there is none")
        if self.system_extra is not None:
            self._split = split_system_extra(self.system_extra, self.id, (info.context or {}).get("menus"))
        if self.history and self.history[0].role != "caller":
            raise ValueError("history starts with a caller turn")
        if (t := self.expect_tool) is not None:
            if self.expect_call:
                raise ValueError("a case expects one call: expect_call or expect_tool")
            if bad := set(t.names) & (set(self.ends_turn) | set(self.tool_results)):
                raise ValueError(f"expect_tool names {sorted(bad)}: a tool that ends the turn or has its result in tool_results")
        return self

    @property
    def system_split(self) -> tuple[str, str]:
        return self._split


def _check_graded(case: Case) -> None:
    """A case with nothing to grade would pass any non-empty reply."""
    if not (case.behaviour or case.context is not None or case.expect_call or case.expect_tool or case.must_say
            or case.must_not_say or case.expect_output or case.forbid_digits or case.max_sentences is not None or case.max_words is not None):
        raise ValueError("the case grades nothing: give a behaviour, a limit, words, an expected call or a context")


def _check_tools(agent: str, case: Case) -> None:
    from synapse.evals.harness import tool_schemas  # late: the harness imports this module

    tools = {t["name"]: set(t["input_schema"].get("properties", {})) for t in tool_schemas(agent)}
    for name in case.ends_turn:
        if name not in tools:
            raise ValueError(f"ends_turn names {name}, not a tool of {agent}")
    if case.expect_call and (bad := set(case.expect_call.arguments) - tools[case.expect_call.name]):
        raise ValueError(f"expect_call arguments {sorted(bad)} are not parameters of {case.expect_call.name}")
    if case.expect_tool:
        for name in case.expect_tool.names:
            if name not in tools:
                raise ValueError(f"expect_tool names {name}, not a tool of {agent}")
            if bad := set(case.expect_tool.arguments) - tools[name]:
                raise ValueError(f"expect_tool arguments {sorted(bad)} are not parameters of {name}")
    for h in case.history:
        if h.tool is not None:
            if h.tool not in tools:
                raise ValueError(f"history names {h.tool}, not a tool of {agent}")
            if bad := set(h.arguments) - tools[h.tool]:
                raise ValueError(f"history arguments {sorted(bad)} are not parameters of {h.tool}")


def load_cases(agent: str, root: Path = PROMPTS_ROOT, set_name: str = "checks") -> list[Case]:
    check_names(agent)
    if set_name not in ("checks", "held_out", "red_team", "style", "routing"):  # style, routing: code-graded sets, never a gate's
        raise ValueError(f"unknown case set {set_name!r}")
    cases = []
    for path in sorted((root / agent / set_name).glob("*.json")):
        data = path.read_bytes()
        if len(data) > MAX_CASE_BYTES:
            raise ValueError(f"{path}: over {MAX_CASE_BYTES} bytes")
        try:
            case = Case.model_validate_json(data)
            _check_tools(agent, case)
            _check_graded(case)
            cases.append(case)
        except ValueError as e:
            raise ValueError(f"{path}: {e}") from None
    return cases

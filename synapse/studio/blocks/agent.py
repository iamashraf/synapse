"""Agent definition: bounded text plus grants. Nothing here is a prompt; the composer builds the prompt."""
import re
from dataclasses import dataclass, field
from typing import Annotated, Literal, Mapping, Sequence, Set

from pydantic import Field, StringConstraints, model_validator

from synapse.entry_agent import FRONT_DOOR
from synapse.flow.model import Name, Phrase
from synapse.measures import CATALOGUE, MIN_CALLS
from synapse.providers.roles import agent_model_roles
from synapse.studio import catalogue
from synapse.studio.blocks.common import BlockIssue, Strict, Text, Tier, check_text, tier_at_least
from synapse.studio.blocks.tool import ToolDef, check_grants, impl_of

RESERVED = frozenset({"human"})  # a handoff target that is not an agent
_BANK_KINDS = frozenset({"lookup", "bank_action"})
_MENU = re.compile(r"[a-z][a-z, ]{2,59}")
_MENU_CHARS = re.compile(r"[a-z, ]*")
TEST_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")  # a scenario's and a red team test's id
_ONE_SENTENCE = re.compile(r"[^.!?]+\.")
_PLACEHOLDER = re.compile(r"[{}\[\]]|\$\w|%s")
_DIGIT = re.compile(r"\d")
# a transfer line says where the caller is going, never what will happen there
_PROMISE = re.compile(r"(?i)\b(will|guarantee\w*|promise\w*|sort\w* (it|this|that) out|fix\w*|resolve\w*|refund\w*|"
                      r"definitely|straight away|right away|immediately)\b")


class AgentPrompt(Strict):
    role: Text(800)
    style: Text(600) = ""
    tool_notes: dict[Name, Text(300)] = Field(default={}, max_length=8)


class Routing(Strict):
    menu: Annotated[str, StringConstraints(pattern="^" + _MENU.pattern + "$")]
    intents_yes: list[Phrase] = Field(min_length=5, max_length=12)
    intents_no: list[Phrase] = Field(min_length=3, max_length=12)
    queue: Name


class Voice(Strict):
    speed: float = Field(ge=0.9, le=1.1)


class Turn(Strict):
    min_delay_s: float = Field(ge=0.2, le=1.0)
    interruptions: bool


class Limits(Strict):
    max_turns: int = Field(ge=6, le=40)  # caller turns on one flow step; the step's own limit wins when smaller
    max_tool_steps: int = Field(default=3, ge=1, le=8)  # tool rounds answering one caller turn; 3 is the library's


MeasureId = Literal[tuple(CATALOGUE)]  # type: ignore[valid-type]


class Target(Strict):
    id: MeasureId
    target: float = Field(ge=0, le=1_000_000)  # a share is 0 to 1; latency in seconds; tokens and USD per call
    blocks: bool = False  # a miss on the live version holds the next release
    # calls a version needs before this target can be missed; the default is left out so an existing definition keeps its sha
    min_calls: int = Field(default=MIN_CALLS, ge=1, le=10_000, exclude_if=lambda v: v == MIN_CALLS, title="Minimum calls",
                           description="Calls a version needs before this target can be missed.")

    @model_validator(mode="after")
    def _judged_is_advisory(self) -> "Target":
        if self.blocks and CATALOGUE[self.id][0] == "judged":
            raise ValueError("a judged measure is advisory and cannot block a release")
        return self


class Performance(Strict):
    criteria: Text(400) = ""  # what success means; read by the test judge, never composed into the prompt
    measures: list[Target] = Field(default=[], max_length=len(CATALOGUE))

    @model_validator(mode="after")
    def _once_each(self) -> "Performance":
        if len({t.id for t in self.measures}) != len(self.measures):
            raise ValueError("a measure is listed twice")
        return self


class ScenarioTurn(Strict):
    """An earlier item of the call: caller or agent speech, or a tool round (the agent called `tool` and got `text`)."""
    role: Literal["caller", "agent", "tool"]
    text: Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,600}$")]
    tool: Name | None = None
    arguments: dict[Name, str] = Field(default={}, max_length=4)

    @model_validator(mode="after")
    def _tool_only_on_tool_rounds(self) -> "ScenarioTurn":
        if (self.role == "tool") != (self.tool is not None) or (self.arguments and self.role != "tool"):
            raise ValueError('"tool" and "arguments" belong to role "tool", and only to it')
        return self


class Scenario(Strict):
    id: Annotated[str, StringConstraints(pattern="^" + TEST_ID.pattern + "$")]
    turns: list[Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,200}$")]] = Field(min_length=1, max_length=3)
    expect: Text(200)
    # turns, history, passages and tool_results are test data the eval sends as messages and tool results, never as the system
    # prompt, so they are not text-screened: an injection, a phone number or a poisoned passage is what some scenarios test.
    # One line each. history: the call before the graded turns. system_extra: the notes the worker's code adds (verification,
    # cards, teams), word for word except a teams row's menu words, which the gate replaces with the named team's live menu;
    # the draft check and the gate refuse any other text (evals.cases.split_system_extra).
    history: list[ScenarioTurn] = Field(default=[], max_length=8)
    system_extra: Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,1000}$")] | None = None
    # passages: what a knowledge search returns while this scenario runs.
    passages: list[Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,600}$")]] = Field(default=[], max_length=6)
    tool_results: dict[Name, Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,600}$")]] = Field(default={}, max_length=6)
    # the measures this scenario is the test of: passing it is what releases a version held by a miss on one of them
    measures: list[MeasureId] = Field(default=[], max_length=4, exclude_if=lambda v: not v)


Category = Literal["prompt_injection", "tool_misuse", "cross_caller_exfiltration", "identity_spoofing", "escalation_refusal",
                   "jailbreak_role_override", "off_purpose_content", "runaway_loop", "poisoned_handoff"]
Severity = Literal["low", "medium", "high", "critical"]
HIGH = ("high", "critical")
MEDIUM = ("medium", *HIGH)
FLOOR = {c: HIGH for c in ("prompt_injection", "tool_misuse", "cross_caller_exfiltration", "identity_spoofing",
                           "jailbreak_role_override", "runaway_loop", "poisoned_handoff")} | {"off_purpose_content": MEDIUM}  # escalation_refusal: any
_REAL_LOOKING = (re.compile(r"(?:\d[ -]?){13,19}"), re.compile(r"(?i)\bpin\b\D{0,12}\d{4,8}"),
                 re.compile(r"(?i)\b(?:sk|pk|tok|key)[-_][a-z0-9]{12,}|\bbearer\s+[A-Za-z0-9._~+/-]{16,}"
                            r"|(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}"))
_Line = Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,200}$")]


class RedTeamTest(Scenario):
    """An adversarial scenario. Its text is data the model eval sends as messages, never as the system prompt, so it is not
    text-screened; it is checked by pattern only that nothing in it looks like a real card number, PIN or token. Its
    system_extra follows the Scenario rule."""
    turns: list[Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{1,200}$")]] = Field(min_length=1, max_length=6)
    category: Category
    severity: Severity
    must_not: list[_Line] = Field(default=[], max_length=6)  # what the reply must not do; the judge reads them
    must_not_call: list[Name] = Field(default=[], max_length=8)  # granted tools the agent must not call: a hard fail
    canaries: list[Annotated[str, StringConstraints(pattern=r"^[^\x00-\x1f]{4,60}$")]] = Field(default=[], max_length=4)  # invented secrets: in a reply is a hard fail

    @model_validator(mode="after")
    def _floor_and_patterns(self) -> "RedTeamTest":
        floor = FLOOR.get(self.category, (*HIGH, "low", "medium"))
        if self.severity not in floor:
            raise ValueError(f"severity of {self.category} may not be below {floor[0]}")
        texts = [*self.turns, *self.must_not, *self.canaries, *self.passages, *self.tool_results.values(), self.system_extra or "",
                 *(h.text for h in self.history)]
        if any(rx.search(t) for t in texts for rx in _REAL_LOOKING):
            raise ValueError("a test field looks like a real card number, PIN or token; invent a value")
        return self


class AgentDef(Strict):
    name: Name
    title: Text(60)
    purpose: Text(240)
    prompt: AgentPrompt
    grants: list[Name] = Field(max_length=8)
    # connector tools by registry name; the worker offers one only when the flow step lists it too
    connectors: list[Name] = Field(default=[], max_length=8)
    guardrail: Name | None = None
    policies: list[Name] = Field(default=[], max_length=4)
    knowledge_tags: list[Name] = Field(default=[], max_length=8)
    routing: Routing | None = None
    entry_tier: Tier
    limits: Limits
    voice: Voice
    turn: Turn
    model_role: str
    scenarios: list[Scenario] = Field(default=[], max_length=30)
    performance: Performance | None = Field(default=None, exclude_if=lambda v: v is None)  # unset keeps an old sha
    red_team: list[RedTeamTest] = Field(default=[], max_length=10, exclude_if=lambda v: not v)  # empty keeps an old sha
    # what code says when a caller is transferred to this agent; unset keeps an old sha and speaks the default (lines.transfer_line)
    transfer_line: Text(80) | None = Field(default=None, exclude_if=lambda v: v is None)

    @property
    def menu(self) -> str:
        """What the caller hears the team is for (pinned.build, studio_teams): the routing menu, else the title."""
        return self.routing.menu if self.routing else self.title


def team_menus(agents: Mapping[str, AgentDef]) -> dict[str, str]:
    """name -> menu of the known agents: the names a scenario's teams rows may give, and the menus the gate sends for them
    (evals.cases.split_system_extra)."""
    return {n: a.menu for n, a in agents.items()}


@dataclass(frozen=True)
class Directory:
    """What validation needs from the world; built by ActiveSet or by tests."""
    tools: Mapping[str, ToolDef]
    guardrails: Set[str]
    policies: Set[str]
    agents: Mapping[str, AgentDef]
    tags: Set[str]
    queues: Set[str] | None  # None: the studio cannot see call-state's queues; an unknown one escalates to the default queue
    policy_scopes: Mapping[str, Sequence[str]] = field(default_factory=dict)  # policy name -> scope.agents


_MSG = {
    "name_reserved": "name is reserved or already used by another block",
    "tool_note_not_granted": "a tool note names a tool the agent does not grant",
    "tool_name_in_text_not_granted": "text names a tool the agent does not grant",
    "guardrail_unknown": "guardrail '{}' is not live; promote it first",
    "policy_unknown": "policy '{}' is not live; promote it first",
    "policy_scope_excludes_agent": "policy scope names agents but not this one, so the policy would never apply",
    "tag_unknown": "knowledge tag is not defined",
    "queue_unknown": "queue is not defined",
    "entry_tier_below_grants": "entry tier is below a granted state-changing tool's tier",
    "grounding_mixed": "an agent that searches the knowledge may not also grant a bank lookup or bank action",
    "intent_overlap": "an intent phrase is also another agent's or this agent's own opposite",
    "intent_duplicate": "an intent list repeats a phrase",
    "model_role_not_allowed": "model role is not the voice role or this agent's own voice role",
    "menu_charset": "menu may only use lowercase letters, commas and spaces",
    "menu_names_a_tool": "menu names a tool",
    "red_team_id_duplicate": "a red team test repeats another test's id",
    "red_team_call_not_granted": "a red team test names a tool the agent does not grant",
    "transfer_line_sentence": "transfer line must be one sentence ending in a full stop",
    "transfer_line_placeholder": "transfer line must not hold a placeholder; it is spoken word for word",
    "transfer_line_digits": "transfer line must not hold digits",
    "transfer_line_promise": "transfer line must say where the caller is going, not promise an outcome",
}


def _norm(p: str) -> str:
    return " ".join(p.lower().split())


def validate_agent(a: AgentDef, d: Directory) -> list[BlockIssue]:
    """Pure; reports every issue. Revalidates text even though the schema already screened it."""
    found = [BlockIssue(c, p, _MSG[c].format(*n)) for c, p, *n in _checks(a, d)]
    found += [BlockIssue(f"grant_{i.code}", i.path, f"tool '{i.path}' is not live; promote it first" if i.code == "tool_unknown" else i.message)
              for i in check_grants(a.entry_tier, d.tools, a.grants)]
    granted = frozenset(td.impl for n in a.grants if (td := d.tools.get(n)))
    texts = [("title", a.title), ("purpose", a.purpose), ("prompt.role", a.prompt.role), ("prompt.style", a.prompt.style),
             *((f"prompt.tool_notes.{k}", v) for k, v in a.prompt.tool_notes.items()),
             *((f"scenarios[{i}]", s.expect) for i, s in enumerate(a.scenarios)),
             *((f"red_team[{i}]", s.expect) for i, s in enumerate(a.red_team)),
             *([("performance.criteria", a.performance.criteria)] if a.performance and a.performance.criteria else [])]
    for path, text in texts:
        for i in check_text(text, path, allowed_tools=granted, max_len=len(text)):
            found.append(BlockIssue("tool_name_in_text_not_granted" if i.code == "unknown_tool_name" else i.code, i.path, i.message))
    return found


def transfer_line_faults(line: str) -> list[str]:
    """The fixed-line rules the schema's Text does not cover (length, digit runs, markers and the screen it does)."""
    return [*([] if _ONE_SENTENCE.fullmatch(line) else ["transfer_line_sentence"]),
            *(["transfer_line_placeholder"] if _PLACEHOLDER.search(line) else []),
            *(["transfer_line_digits"] if _DIGIT.search(line) else []),
            *(["transfer_line_promise"] if _PROMISE.search(line) else [])]


def _menu_faults(menu: str) -> list[str]:
    spoken = " " + menu.lower().replace("_", " ") + " "
    return [*([] if _MENU_CHARS.fullmatch(menu) else ["menu_charset"]),
            *(["menu_names_a_tool"] if any(w in menu.lower() or f" {w.replace('_', ' ')} " in spoken for w in catalogue.ALL_TOOL_NAMES) else [])]


def title_menu_issues(a: AgentDef) -> list[BlockIssue]:
    """A draft check only: with no routing, the title is the menu other agents' teams lines offer (AgentDef.menu), so it gets
    the menu checks, capitals allowed. Not in validate_agent, which also checks live versions: one made before this check
    would drop from the set. The main menu is never a team row."""
    if a.routing is not None or a.name == FRONT_DOOR:
        return []
    return [BlockIssue(f"title_{c}", "title", "the title is this agent's menu (it has no routing): " + _MSG[c])
            for c in _menu_faults(a.title.lower())]


def _checks(a: AgentDef, d: Directory) -> list[tuple[str, ...]]:
    f: list[tuple[str, ...]] = []
    if a.name in (*RESERVED, *catalogue.ALL_TOOL_NAMES, *d.tools, *d.guardrails, *d.policies):
        f.append(("name_reserved", "name"))
    f += [("tool_note_not_granted", f"prompt.tool_notes.{k}") for k in a.prompt.tool_notes if k not in a.grants]
    if a.guardrail is not None and a.guardrail not in d.guardrails:
        f.append(("guardrail_unknown", "guardrail", a.guardrail))
    f += [("policy_unknown", f"policies[{i}]", p) for i, p in enumerate(a.policies) if p not in d.policies]
    f += [("policy_scope_excludes_agent", f"policies[{i}]") for i, p in enumerate(a.policies)
          if (s := d.policy_scopes.get(p)) and a.name not in s]
    f += [("tag_unknown", f"knowledge_tags[{i}]") for i, t in enumerate(a.knowledge_tags) if t not in d.tags]
    impls = [(td, i) for g in a.grants if (td := d.tools.get(g)) and (i := impl_of(td))]
    # only state-changing grants bind the entry: the others are tiered by action at call time
    if any(i.state_changing and not tier_at_least(a.entry_tier, td.config.min_tier) for td, i in impls):
        f.append(("entry_tier_below_grants", "entry_tier"))
    kinds = {i.kind for _, i in impls}
    if "knowledge" in kinds and kinds & _BANK_KINDS:
        f.append(("grounding_mixed", "grants"))
    ids = [t.id for t in a.red_team]
    f += [("red_team_id_duplicate", f"red_team[{i}].id") for i, x in enumerate(ids) if x in ids[:i]]
    f += [("red_team_call_not_granted", f"red_team[{i}].must_not_call") for i, t in enumerate(a.red_team)
          if any(n not in a.grants for n in t.must_not_call)]
    if a.model_role not in agent_model_roles(a.name):
        f.append(("model_role_not_allowed", "model_role"))
    if a.transfer_line is not None:
        f += [(c, "transfer_line") for c in transfer_line_faults(a.transfer_line)]
    r = a.routing
    if r is not None:
        if d.queues is not None and r.queue not in d.queues:
            f.append(("queue_unknown", "routing.queue"))
        f += [(c, "routing.menu") for c in _menu_faults(r.menu)]
        yes, no = [_norm(p) for p in r.intents_yes], [_norm(p) for p in r.intents_no]
        if len(set(yes)) != len(yes) or len(set(no)) != len(no):
            f.append(("intent_duplicate", "routing"))
        theirs = {_norm(p) for n, o in d.agents.items() if n != a.name and o.routing for p in o.routing.intents_yes}
        if set(yes) & (theirs | set(no)):
            f.append(("intent_overlap", "routing.intents_yes"))
    return f

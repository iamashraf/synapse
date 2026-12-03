"""Agent definition: bounded text plus grants. Nothing here is a prompt; the composer builds the prompt (Task 10)."""
import re
from dataclasses import dataclass
from typing import Annotated, Mapping, Set

from pydantic import Field, StringConstraints

from synapse import specialists
from synapse.flow.model import Name, Phrase
from synapse.studio import catalogue
from synapse.studio.blocks.common import BlockIssue, Strict, Text, Tier, check_text, tier_at_least
from synapse.studio.blocks.tool import ToolDef, check_grants

# Piece 4c's synapse.providers.roles.STUDIO_ROLES is not merged; replace this constant with it when it is.
STUDIO_ROLES = frozenset({"voice.studio"})
_MENU = re.compile(r"[a-z][a-z, ]{2,59}")
_MENU_CHARS = re.compile(r"[a-z, ]*")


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
    max_turns: int = Field(ge=6, le=40)


class Scenario(Strict):
    id: Name
    turns: list[Text(200)] = Field(min_length=1, max_length=3)
    expect: Text(200)


class AgentDef(Strict):
    name: Name
    title: Text(60)
    purpose: Text(240)
    prompt: AgentPrompt
    grants: list[Name] = Field(max_length=8)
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


@dataclass(frozen=True)
class Directory:
    """What validation needs from the world; built by ActiveSet (Task 11) or by tests."""
    tools: Mapping[str, ToolDef]
    guardrails: Set[str]
    policies: Set[str]
    agents: Mapping[str, AgentDef]
    tags: Set[str]
    queues: Set[str]


_MSG = {
    "name_reserved": "name is reserved or already used by another block",
    "tool_note_not_granted": "a tool note names a tool the agent does not grant",
    "tool_name_in_text_not_granted": "text names a tool the agent does not grant",
    "guardrail_unknown": "guardrail is not defined",
    "policy_unknown": "policy is not defined",
    "tag_unknown": "knowledge tag is not defined",
    "queue_unknown": "queue is not defined",
    "entry_tier_below_grants": "entry tier is below a granted tool's tier",
    "intent_overlap": "an intent phrase is also another agent's or this agent's own opposite",
    "intent_duplicate": "an intent list repeats a phrase",
    "model_role_not_allowed": "model role is not a studio role",
    "menu_charset": "menu may only use lowercase letters, commas and spaces",
    "menu_names_a_tool": "menu names a tool",
}


def _norm(p: str) -> str:
    return " ".join(p.lower().split())


def validate_agent(a: AgentDef, d: Directory) -> list[BlockIssue]:
    """Pure; reports every issue. Revalidates text even though the schema already screened it."""
    found = [BlockIssue(c, p, _MSG[c]) for c, p in _checks(a, d)]
    tools = {n: td for n, td in d.tools.items()}
    found += [BlockIssue(f"grant_{i.code}", i.path, i.message) for i in check_grants(a.entry_tier, tools, a.grants)]
    granted = frozenset(td.impl for n in a.grants if (td := d.tools.get(n)))
    texts = [("title", a.title), ("purpose", a.purpose), ("prompt.role", a.prompt.role), ("prompt.style", a.prompt.style),
             *((f"prompt.tool_notes.{k}", v) for k, v in a.prompt.tool_notes.items()),
             *((f"scenarios[{i}]", t) for i, s in enumerate(a.scenarios) for t in (*s.turns, s.expect))]
    for path, text in texts:
        for i in check_text(text, path, allowed_tools=granted, max_len=len(text)):
            found.append(BlockIssue("tool_name_in_text_not_granted" if i.code == "unknown_tool_name" else i.code, i.path, i.message))
    return found


def _checks(a: AgentDef, d: Directory) -> list[tuple[str, str]]:
    f: list[tuple[str, str]] = []
    if a.name in (specialists.FRONT_DOOR, *specialists.names(), *catalogue.FRONT_DOOR_NAMES, *d.tools, *d.guardrails, *d.policies):
        f.append(("name_reserved", "name"))
    f += [("tool_note_not_granted", f"prompt.tool_notes.{k}") for k in a.prompt.tool_notes if k not in a.grants]
    if a.guardrail is not None and a.guardrail not in d.guardrails:
        f.append(("guardrail_unknown", "guardrail"))
    f += [("policy_unknown", f"policies[{i}]") for i, p in enumerate(a.policies) if p not in d.policies]
    f += [("tag_unknown", f"knowledge_tags[{i}]") for i, t in enumerate(a.knowledge_tags) if t not in d.tags]
    tiers = [d.tools[g].config.min_tier for g in a.grants if g in d.tools]
    if any(not tier_at_least(a.entry_tier, t) for t in tiers):
        f.append(("entry_tier_below_grants", "entry_tier"))
    if a.model_role not in STUDIO_ROLES:
        f.append(("model_role_not_allowed", "model_role"))
    r = a.routing
    if r is not None:
        if r.queue not in d.queues:
            f.append(("queue_unknown", "routing.queue"))
        if not _MENU_CHARS.fullmatch(r.menu):
            f.append(("menu_charset", "routing.menu"))
        spoken = " " + r.menu.lower().replace("_", " ") + " "
        if any(w in r.menu.lower() or f" {w.replace('_', ' ')} " in spoken for w in catalogue.ALL_TOOL_NAMES):
            f.append(("menu_names_a_tool", "routing.menu"))
        yes, no = [_norm(p) for p in r.intents_yes], [_norm(p) for p in r.intents_no]
        if len(set(yes)) != len(yes) or len(set(no)) != len(no):
            f.append(("intent_duplicate", "routing"))
        theirs = {_norm(p) for n, o in d.agents.items() if n != a.name and o.routing for p in o.routing.intents_yes}
        if set(yes) & (theirs | set(no)):
            f.append(("intent_overlap", "routing.intents_yes"))
    return f

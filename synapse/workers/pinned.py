"""Agents pinned on the call, as the worker verified them. No LiveKit import: call-state reads menus and tiers through
synapse.workers.lines.

The worker builds an agent only from the pinned record, delivered with the flow view. It never runs code from the bundle:
the definition and tool bodies are re-parsed with the worker's own models, the catalogue, floor and pack hashes must equal
the worker's, the composer must give the pinned prompt sha256, and every granted tool must be a catalogue impl, whose
factory the worker holds, or a tool of another kind (http, sql, system, mcp) with its pinned version, which runs through
the MCP server. Anything else refuses the agent."""
import logging
import os
from dataclasses import dataclass, field

from synapse.guard.floor import FLOOR_SHA256, Profile
from synapse.guard.sensitivity_baseline import SENSITIVITY_BASELINE_SHA
from synapse.guard.slots import Slot
from synapse.guard.vocab import Vocab
from synapse.providers.gating import ungated_agents
from synapse.studio.blocks.guardrail import GuardrailDef, to_profile, validate_guardrail
from synapse.studio import catalogue
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.common import sha256_of
from synapse.studio.blocks.sensitivity import SensitivityDef, compile_vocab, slots_for, validate_sensitivity
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.studio.catalogue import CATALOGUE_SHA
from synapse.studio.compose import compose_studio
from synapse.studio.lifecycle import sensitivity_loosened
from synapse.studio.packs import PACKS_SHA256

log = logging.getLogger(__name__)
REQUIRE_EVAL_ENV = "SYNAPSE_REQUIRE_AGENT_EVAL"


class Refused(Exception):
    """code: ungated, stale_image, body_invalid, factory_missing, compose_failed, hash_mismatch."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Pinned:
    """What the worker takes from a verified record."""
    name: str
    text: str  # the composed system prompt
    grants: tuple[str, ...]  # catalogue impl ids, sorted
    tags: tuple[str, ...]
    menu: str
    entry_tier: str  # call-state's, computed at pin time
    transfer_line: str | None = None  # the definition's own; None: lines.transfer_line says the default
    connectors: tuple[str, ...] = ()  # connector tool names it may be offered
    guard: Profile | None = None  # the pinned guardrail; None adds nothing to the base checks
    model_role: str = "voice"
    speed: float = 1.0
    min_delay_s: float | None = None  # None: the worker's own endpointing delay
    interruptions: bool = True
    max_tool_steps: int = 3
    http: tuple[tuple[str, str, ToolDef], ...] = ()  # (name, pinned version, body) of each tool the MCP server runs, by name
    version: str = ""  # the studio version, for the agent span
    slots: tuple[Slot, ...] = ()  # the identifier classes its tools declare and the pinned policy defines; () passes nothing
    vocab: Vocab | None = None  # the pinned policy's word lists; None: the code default
    policy_version: str = ""
    policy: SensitivityDef | None = None  # kept so a live tightening can be applied to the call in progress (live_view)
    policy_sha: str = ""
    max_passages: int | None = None  # the pinned guardrail's cap on passages handed to the model; None: the agent's top_k alone
    tools: dict = field(default_factory=dict)


_live: dict = {}  # (pinned, active sha, version) -> the checked tightening, so it is not validated again every turn


def live_view(p: Pinned, live: dict | None) -> tuple[tuple[Slot, ...], Vocab | None, str]:
    """(slots, vocab, policy version) for this turn. `live` is call-state's view of the active policy (the record's
    `sensitivity_live`). An empty or failed view, the kill switch,
    a disabled pinned version, no active policy or an invalid one pass nothing. A policy that is not looser than the pinned one
    takes over; a looser one waits for the next call."""
    if p.policy is None:
        return p.slots, p.vocab, p.policy_version
    off = ((), p.vocab and p.vocab.without_speak(), p.policy_version)  # nothing is opened, and no issued id is spoken
    if not live or live.get("kill") or p.policy_version in live.get("disabled", ()) or not live.get("active"):
        return off
    act = live["active"]
    if act.get("sha256") == p.policy_sha:
        return p.slots, p.vocab, p.policy_version
    key = (id(p), str(act.get("sha256")), str(act.get("version")))
    if (hit := _live.get(key)) is not None and hit[0] is p:  # p is held in the entry: its id cannot be reused
        return hit[1]
    try:
        new = SensitivityDef.model_validate(act["policy"])
    except (KeyError, TypeError, ValueError):
        return off
    if sensitivity_loosened(p.policy.model_dump(mode="json"), new.model_dump(mode="json")):
        return p.slots, p.vocab, p.policy_version
    if validate_sensitivity(new, load=True) or sha256_of(new) != act.get("sha256"):
        return off
    out = slots_for(new, p.tools), compile_vocab(new), str(act.get("version") or "")
    if len(_live) >= 16:
        _live.clear()
    _live[key] = (p, out)
    return out


def max_passages(guard: GuardrailDef | None) -> int | None:
    return guard.knowledge.max_passages if guard else None


def build(name: str, rec: dict) -> Pinned:
    """The verified agent for one pinned record; Refused with the first failing check."""
    if (rec.get("model_eval") != "passed" and os.environ.get(REQUIRE_EVAL_ENV) == "1"  # fail closed: a missing or odd value is a refusal
            and name not in ungated_agents(os.environ)):
        raise Refused("ungated")
    if (rec.get("catalogue_sha256"), rec.get("floor_sha256"), rec.get("packs_sha256")) != (CATALOGUE_SHA, FLOOR_SHA256, PACKS_SHA256):
        raise Refused("stale_image")
    try:
        a = AgentDef.model_validate(rec["definition"])
        tools = {g: ToolDef.model_validate(b) for g, b in rec["tools"].items()}
        entry = rec["entry_tier"]
        guard = GuardrailDef.model_validate(rec["guardrail"]) if rec.get("guardrail") is not None else None
        http = tuple((g, rec["tool_versions"][g], td) for g, td in sorted(tools.items()) if td.backend != "builtin")
        sens = rec.get("sensitivity") or {}
        policy = SensitivityDef.model_validate(sens["policy"]) if sens.get("policy") is not None else None
    except (KeyError, TypeError, ValueError):
        raise Refused("body_invalid") from None
    if sens and sens.get("baseline_sha256") != SENSITIVITY_BASELINE_SHA:
        raise Refused("stale_image")
    if policy and (validate_sensitivity(policy, load=True) or sha256_of(policy) != sens.get("sha256")):  # the body is the one that was gated
        raise Refused("body_invalid")
    if a.name != name or set(tools) != set(a.grants):
        raise Refused("body_invalid")
    if (guard.name if guard else None) != a.guardrail or (guard and validate_guardrail(guard)):
        raise Refused("body_invalid")
    if any(td.backend == "builtin" and catalogue.get(td.impl) is None for td in tools.values()):
        raise Refused("factory_missing")
    if any(validate_tool(td) or not isinstance(v, str) for _, v, td in http):  # the MCP server would refuse it on every call
        raise Refused("body_invalid")
    try:
        composed = compose_studio(a, tools)
    except (ValueError, KeyError):
        raise Refused("compose_failed") from None
    if composed.system_sha256 != rec.get("system_sha256"):
        raise Refused("hash_mismatch")
    return Pinned(name=name, text=composed.text, grants=tuple(sorted({td.impl for td in tools.values() if td.backend == "builtin"})),
                  tags=tuple(a.knowledge_tags), menu=a.menu, entry_tier=entry, transfer_line=a.transfer_line,
                  connectors=tuple(a.connectors), guard=to_profile(guard) if guard else None,
                  model_role=a.model_role, speed=a.voice.speed, min_delay_s=a.turn.min_delay_s,
                  interruptions=a.turn.interruptions, max_tool_steps=a.limits.max_tool_steps, http=http,
                  version=str(rec.get("version") or ""), slots=slots_for(policy, tools),
                  vocab=compile_vocab(policy) if policy else None, policy_version=str(sens.get("version") or ""),
                  policy=policy, policy_sha=str(sens.get("sha256") or ""), max_passages=max_passages(guard), tools=tools)


# One job per process: the registry holds only this call's pinned agents.
_built: dict[str, tuple[str, Pinned | Refused]] = {}
_titles: dict[str, str] = {}


def register(pinned: dict) -> None:
    """Called with every flow view; each (name, pinned sha256) is verified once. A refusal is kept, and logged once."""
    for name, rec in (pinned or {}).items():
        sha = rec.get("sha256") if isinstance(rec, dict) else None
        if isinstance(rec, dict) and (rec.get("sensitivity") or {}).get("sha256"):
            sha = f"{sha}:{rec['sensitivity']['sha256']}"  # a policy change is verified again, whatever the agent
        if name in _built and _built[name][0] == sha:
            continue
        try:
            if not isinstance(rec, dict):
                raise Refused("body_invalid")
            _built[name] = (sha, build(name, rec))
            _titles[name] = rec["definition"]["title"]
        except Refused as e:
            log.warning("agent %s refused: %s", name, e.code)
            _built[name] = (sha, e)
            _titles.pop(name, None)


def lookup(name: str) -> Pinned | None:
    """The verified agent, None when the name is not pinned; raises Refused for a refused one."""
    found = _built.get(name)
    if found is None:
        return None
    if isinstance(found[1], Refused):
        raise found[1]
    return found[1]


def known(name: str) -> bool:
    """A pinned agent that verified: a transfer may name it."""
    found = _built.get(name)
    return found is not None and not isinstance(found[1], Refused)


def names() -> list[str]:
    """The pinned agents that verified."""
    return [n for n in _built if known(n)]


def team_titles() -> dict[str, str]:
    """id -> display title of the pinned agents. Only ids with an underscore: a one-word id may be an ordinary word."""
    return {n: t for n, t in _titles.items() if "_" in n and n in _built}


def _verified(name: str) -> Pinned:
    found = _built.get(name)
    if found is None or isinstance(found[1], Refused):
        raise KeyError(name)
    return found[1]


def entry_tier(name: str) -> str:
    """The tier a handoff to `name` needs, as call-state computed it at pin time. KeyError for a name that is not pinned."""
    return _verified(name).entry_tier


def transfer_line(name: str) -> str | None:
    """The pinned agent's own transfer line; None when it sets none, or the name is not pinned or was refused."""
    try:
        return _verified(name).transfer_line
    except KeyError:
        return None


def title(name: str) -> str:
    """The pinned agent's display title, else the name in words."""
    return _titles.get(name) or name.replace("_", " ")


def menu(name: str) -> str:
    """What the caller hears the team is for: the pinned routing menu or title, else the name."""
    try:
        return _verified(name).menu
    except KeyError:
        return name

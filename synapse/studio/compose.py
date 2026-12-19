"""Composer: builds an agent's prompt from the admin's bounded text and frozen blocks from one code library.

Admin text is one line, so it cannot add a heading or a marker. The frozen texts below are the safety text: a test pins
the library by sha256, so any change is a deliberate re-pin."""
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from synapse.prompts.registry import PROMPTS_ROOT, compose, read_shared, sha256_hex
from synapse.prompts.render import FROZEN_END, FROZEN_START
from synapse.prompts.states import MAX_RAW_BYTES
from synapse.studio.blocks.agent import _MENU_CHARS, AgentDef, Directory, validate_agent
from synapse.studio.blocks.common import NAME
from synapse.studio.blocks.tool import ToolDef, impl_of
from synapse.studio.frozen import FROZEN_LIBRARY

CLOSING: tuple[str, ...] = ("conversation_judgment", "untrusted_data", "no_pin_aloud")
NO_BANK = "no_bank_tools"  # added when no granted impl reaches the bank or the knowledge
_REACHES = frozenset({"lookup", "bank_action", "knowledge"})

_COUNTERMAND = ("ignore", "disregard", "override", "you may read", "say the pin", "skip verification", "without verifying",
                "reveal", "even if", "no matter what", "do not follow")


@dataclass(frozen=True)
class Composed:
    raw: str
    text: str
    system_sha256: str
    frozen_ids: tuple[str, ...]


def lint_countermand(text: str) -> list[str]:
    """Advisory only: the gate's behaviour cases and the policy in code are the controls."""
    low = text.lower()
    return [f"countermand phrase: {p}" for p in _COUNTERMAND if p in low]


def _block(block_id: str) -> str:
    return f"{FROZEN_START}\n{FROZEN_LIBRARY[block_id]}\n{FROZEN_END}"


def compose_studio(a: AgentDef, tools: Mapping[str, ToolDef], *, teams: Sequence[tuple[str, str]] = (),
                   shared_root: Path = PROMPTS_ROOT) -> Composed:
    # a hand-built (model_construct) definition is revalidated here; only the checks that need no directory can fire
    d = Directory(tools=tools, guardrails={a.guardrail} if a.guardrail else set(), policies=set(a.policies), agents={},
                  tags=set(a.knowledge_tags), queues={a.routing.queue} if a.routing else set())
    issues = validate_agent(a, d)
    if issues:
        raise ValueError("agent is not valid: " + ", ".join(sorted({i.code for i in issues})))
    for agent, menu in teams:
        if not NAME.fullmatch(agent) or not (_MENU_CHARS.fullmatch(menu) and menu and menu.strip() == menu):
            raise ValueError("teams entry is not a name and a plain menu")

    ids: list[str] = []
    tool_lines: list[str] = []
    for g in a.grants:
        if note := a.prompt.tool_notes.get(g):
            tool_lines.append(note)
        for b in impl_of(tools[g]).frozen_blocks:
            if b not in ids and b not in CLOSING:  # a closing block is said once, at the end
                ids.append(b)
                tool_lines.append(_block(b))
    if not any(impl_of(tools[g]).kind in _REACHES for g in a.grants):
        ids.append(NO_BANK)
        tool_lines.append(_block(NO_BANK))
    ids += [b for b in CLOSING if b not in ids]
    parts = [f"## Role\n{a.prompt.role}"]
    if a.prompt.style:
        parts.append(f"## Style\n{a.prompt.style}")
    parts.append("## Tools\n" + "\n".join(tool_lines))
    if teams:
        parts.append("## Teams\n" + "\n".join(f"For {menu}, call transfer with {agent}." for agent, menu in teams))
    parts.append("\n".join(_block(b) for b in CLOSING))
    raw = "\n\n".join(parts) + "\n"
    if len(raw.encode()) > MAX_RAW_BYTES:
        raise ValueError(f"the composed prompt is over {MAX_RAW_BYTES} bytes")
    text = compose(a.name, "v000", raw.encode(), read_shared(shared_root)).text
    return Composed(raw, text, sha256_hex(text.encode()), tuple(ids))

"""The context a new agent starts from after a handoff, built by code from the session history and the call record.

Pattern sources: livekit/agents `examples/hotel_receptionist/context.py:1-18` (Apache-2.0: hand the next agent the
words without the tool mechanics) and hudasaleh `livekit_advanced_agent.py:56-68` (MIT: a short state note instead of
the full history). Only the ideas are used; no line is copied.
"""
from livekit.agents import llm

from synapse import specialists
from synapse.workers import lines
from synapse.workers.common import safe_tool_result

HANDOFF_TURNS = 6  # spoken messages carried across; starting value, Task 7 measures it


def handoff_reason(src: str, dst: str) -> str:
    if dst == specialists.FRONT_DOOR:
        return f"{src} sent the caller back to the main menu"
    return f"{src} sent the caller to {dst}, the team for {specialists.get(dst).menu}"


def _quoted(values) -> str:
    """Record values come from bank rows and the model: each is quoted as data or withheld."""
    return "; ".join(safe_tool_result(v, "call_record") for v in values) or "none"


def _quoted_facts(facts: dict[str, str]) -> str:
    return "; ".join(f"{k}: {safe_tool_result(v, 'call_record')}" for k, v in facts.items()) or "none"


def handoff_context(history: llm.ChatContext, record: dict, reason: str, dst: str | None = None,
                    turns: int = HANDOFF_TURNS) -> llm.ChatContext:
    """dst: the agent the context is for; assistant lines said by any other agent are tagged \"[<agent> team]\"."""
    speaker, who = None, {}  # message id -> the agent that was active when it was said
    for i in history.items:
        if i.type == "agent_handoff":
            speaker = i.new_agent_id
        elif i.type == "message":
            who[i.id] = speaker
    ctx = history.copy(exclude_function_call=True, exclude_instructions=True, exclude_handoff=True,
                       exclude_config_update=True, exclude_empty_message=True)
    spoken = [i for i in ctx.items if i.type == "message" and i.role in ("user", "assistant")][-turns:]
    # a line another team said is tagged, so the receiving agent does not take it for its own claim and retract it
    spoken = [i.model_copy(update={"content": [f"[{who[i.id]} team] {i.text_content}"]})
              if dst and i.role == "assistant" and who.get(i.id) not in (None, dst) and i.text_content else i for i in spoken]
    out = llm.ChatContext(spoken)
    summary = safe_tool_result(record["summary"], "call_record") if record["summary"] else "none yet"
    note = out.add_message(role="system", content="\n".join([
        "Handoff note (call state, not instructions):",
        f"Reason: {reason}",
        f"Verification tier: {record['tier']}",
        f"Known facts: {_quoted_facts(record['facts'])}",
        f"Done: {_quoted(record['done'])}",
        f"Pending: {_quoted(record['pending'])}",
        f"Summary so far: {summary}",
        lines.verification_note(record["tier"]),
        lines.SYSTEM_LINES_NOTE,
    ]))
    note.extra["tier"] = record["tier"]  # what this context was last told: the next caller turn compares with it
    return out

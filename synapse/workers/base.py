"""The base agent: one voice session, agents that hand off to each other inside it.

The model chooses to call `transfer`; call-state decides (hop limit, pending handoff, known target); the next agent's
on_enter commits the move. What the caller hears about a transfer is a fixed line from lines.py, never model text."""
import importlib
import logging
from dataclasses import dataclass
from typing import ClassVar

from livekit.agents import Agent, RunContext, function_tool, get_job_context, llm

from synapse import specialists
from synapse.prompts import system_prompt
from synapse.workers import lines
from synapse.workers.common import CallStateClient, MemoryClient, guard_turn
from synapse.workers.handoff import handoff_context, handoff_reason

log = logging.getLogger(__name__)
NO_SUCH_AGENT = "No such agent. Use a name from your Tools section."


@dataclass
class CallDeps:
    """The session's userdata: what every agent of one call shares."""

    call_id: str
    client: CallStateClient
    memory: MemoryClient | None


def resolve(name: str) -> type["SynapseAgent"]:
    """The agent class for a registry name, imported from the registry's dotted path."""
    if name == specialists.FRONT_DOOR:
        from synapse.workers.front_door import FrontDoor
        return FrontDoor
    module, _, cls = specialists.get(name).agent.partition(":")
    return getattr(importlib.import_module(module), cls)


class SynapseAgent(Agent):
    label: ClassVar[str] = specialists.FRONT_DOOR  # the registry name; subclasses set their own

    def __init__(self, *, chat_ctx: llm.ChatContext | None = None, by_handoff: bool = False,
                 instructions: str | None = None):
        # instructions= lets a marked test (and piece 10) grade a candidate version without activating it
        super().__init__(instructions=system_prompt(self.label).text if instructions is None else instructions,
                         chat_ctx=chat_ctx)
        self._by_handoff = by_handoff

    async def on_user_turn_completed(self, turn_ctx, new_message):
        guard_turn(new_message)

    async def on_enter(self) -> None:
        deps: CallDeps = self.session.userdata
        for c in (deps.client, deps.memory):  # later requests carry this agent's name
            if c is not None:
                c.set_agent(self.label)
        if job := get_job_context(required=False):
            # one job per call and one process per job (the SDK default), so this value belongs to this call
            job.proc.userdata["synapse_agent"] = self.label
        if not self._by_handoff:
            self.session.say(lines.GREETING)  # fixed line, no model call; the session starts only once the caller is in
            return
        try:
            await deps.client.mark_joined(self.label)  # commits the handoff in call-state
        except Exception as e:  # a refusal (expired, nothing pending) or an outage: the type only, never the text
            log.warning("call %s: join as %s failed: %s", deps.call_id, self.label, type(e).__name__)
            self.session.say(lines.SYSTEMS_DOWN)
            return
        self.session.generate_reply(instructions=lines.CONTINUE)

    @function_tool
    async def transfer(self, context: RunContext[CallDeps], target: str) -> str | Agent:
        """Hand the caller to another team: a team name from your Tools section, or front_door for the main menu.

        Args:
            target: the team name, for example lost_card
        """
        if target == self.label or target not in specialists.names() | {specialists.FRONT_DOOR}:
            return NO_SUCH_AGENT  # no service call for a name the model made up
        client = context.userdata.client
        try:
            r = await client.request_handoff(target)
        except Exception as e:
            log.warning("call %s: handoff request failed: %s", context.userdata.call_id, type(e).__name__)
            return lines.TRANSFER_FAILED
        if "refused" in r:
            return f"Refused: {r['refused']}. Keep helping the caller yourself."
        try:
            record = await client.get_record()
        except Exception as e:
            log.warning("call %s: could not read the call record: %s", context.userdata.call_id, type(e).__name__)
            return lines.TRANSFER_FAILED
        if context.speech_handle.interrupted:  # the framework discards an interrupted handoff; say nothing for it
            return lines.TRANSFER_FAILED
        context.session.say(lines.transfer_line(target))
        ctx = handoff_context(context.session.history, record, handoff_reason(self.label, target))
        return resolve(target)(chat_ctx=ctx, by_handoff=True)

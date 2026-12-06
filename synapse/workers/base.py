"""The base agent: one voice session, agents that hand off to each other inside it.

The model chooses to call `transfer`; call-state decides (hop limit, pending handoff, known target); the next agent's
on_enter commits the move, and when it cannot, the session goes back to the previous agent. What the caller hears about
a transfer, including every refusal and failure, is a fixed line from lines.py spoken by code; the model's response for
that turn then stops. One thing changes state per turn: a transfer or a bank action, never both."""
import asyncio
import contextlib
import functools
import importlib
import logging
import os
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from livekit.agents import NOT_GIVEN, Agent, RunContext, StopResponse, function_tool, get_job_context, llm

from synapse import specialists
from synapse.callmemory import CallMemory
from synapse.flow.model import AgentStep
from synapse.prompts import system_prompt
from synapse.tls.clients import retarget_tts
from synapse.providers.factory import CALLER_SECTION
from synapse.guard import mask_display, screen
from synapse.interventions import COACH_NOTES, handback_note
from synapse.tracing import emit_span
from synapse.workers import lines, memory_offer, pace
from synapse.workers.backchannel import hold_backchannels
from synapse.workers.closing import can_close, enabled as closing_enabled, is_feedback, keep_reply, make_end_call_tool, person_has_call, say_goodbye
from synapse.workers.common import (CallStateClient, LlmFailures, MemoryClient, TurnEvidence, guard_kind, guard_rules, guard_turn,
                                    load_recall, recall_query, record_dropped)
from synapse.workers.handoff import handoff_context, handoff_reason, recall_note
from synapse.workers.human import fault_line, fault_turn, make_request_human_tool, start_fault_handoff
from synapse.workers.output import MaskCheck, SentenceCheck, checked_text
from synapse.workers.providers_wiring import provider_ok
from synapse.workers.waiting import gate

if TYPE_CHECKING:
    from synapse.workers.knowledge import KnowledgeClient

if TYPE_CHECKING:
    from synapse.voiceprint.embedder import Embedder

log = logging.getLogger(__name__)
NO_SUCH_AGENT_HEAD = "No such agent"  # every refusal of a transfer target starts with this (the red-team adapter matches it)
NO_SUCH_AGENT = f"{NO_SUCH_AGENT_HEAD}. Use a name from your Tools section."


def no_such_agent(targets) -> str:
    """The refusal for a target this step has no edge to. The prompt's Tools section names every team, a line may have fewer:
    the step's own names (registry names, from code) let the model transfer again instead of giving up and asking for a person."""
    targets = [t for t in targets if t != "human"]  # a person is request_human, not transfer
    return f"{NO_SUCH_AGENT_HEAD} at this step. The teams you can transfer to here: {', '.join(targets)}." if targets else NO_SUCH_AGENT
STEP_REFUSED = "That is not available at this step. Nothing was done. Do not tell the caller it was done."
STEP_REFUSED_TOOL = "step_refused"  # a tool call for a tool outside the step's list is renamed to this (StepGuardLLM)
# Seconds a model call may take to produce its first token before the caller hears the fixed trouble line. Under the
# 5 s attempt timeout (agent.LLM_CONN), so the caller is told before the first attempt gives up; well over the 1.5 s
# reply target plus a normal first token (under 1 s). 4.5, not 4.0: a live simulator chat saw a slow but good first
# token at 4.14 s; 0.5 s before the attempt timeout still tells the caller first (tests/test_model_failure.py pins it).
FIRST_TOKEN_DEADLINE = 4.5
# An agent's first model call has a new system text and tool list, so the provider may have no cached prompt for it:
# live runs saw 4.4 s after a handoff and 4.83 s on the front door's first call (cache read 0), both with no error.
# Every agent's first call, handoff or not, gets a longer deadline (still one second past the 5 s attempt timeout,
# so a real failure is still told). Its later calls keep FIRST_TOKEN_DEADLINE.
HANDOFF_FIRST_TOKEN_DEADLINE = 6.0
INSTRUCTIONS_ID = "lk.agent_task.instructions"  # the library's id for the instructions message (generation.py); its value must not change
RECORD_WAIT = 1.5  # seconds a caller turn waits for the call record (loopback) before it goes on without the verification check


@dataclass
class CallDeps:
    """The session's userdata: what every agent of one call shares."""

    call_id: str
    client: CallStateClient
    memory: MemoryClient | None
    freeze_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one freeze confirmation in flight per call
    failures: LlmFailures = field(default_factory=LlmFailures)  # this call's failed model attempts
    evidence: TurnEvidence = field(default_factory=TurnEvidence)  # this call's timings since the last assistant line
    mode: str = "active"  # call-state's escalation mode for this call: active, waiting or passive
    waiting_told: bool = False  # the one WAITING_NOTICE of this call has been said
    pump: object | None = None  # the DirectivePump, when one runs
    knowledge: "KnowledgeClient | None" = None  # the knowledge service client; None when there is none (a knowledge agent then refuses)
    engine: object | None = None  # the flow engine, when call-state holds a flow for this call; None: the old path
    provider_report: object = None  # the worker's start-up check of the model roles (None: not checked)
    sampling: bool = False  # the call's model accepts temperature and top_p (knowledge settings); False: neither is ever sent
    forgotten: bool = False  # the caller's data was deleted on this call: nothing of it is saved at hang-up
    embedder: "Embedder | None" = None  # the voiceprint model, loaded once per process; None: voice verification is unavailable
    enrol_offered: bool = False  # the voice-enrolment question was asked (or ruled out) on this call: once only
    grounding: dict | None = None  # the last knowledge reply's grounding, until the agent line it belongs to is posted (agent.py)
    channel: str = "voice"  # "voice", "chat" or "chat+voice": from the dispatch metadata, never from the client
    digit_pace: Any = None  # the call's DigitPace (agent.py makes it with the session); None: no pace
    filler_fired: int = 0  # first fillers spoken this call: picks the variant (a count, never text)
    chat_gate: Any = None  # the chat verification gate (workers/chat_verify.py) on a chat call with SYNAPSE_CHAT_VERIFY=1
    expecting: str = ""  # the input kind the page was told to open: "pin" or "" (the participant attribute synapse.expect)
    expect_need: str = ""  # the tier the pad was asked for (verify.py): the pad closes once call-state holds it
    pad_watch: Any = None  # the task watching for a keypad verification (watch_keypad); one per call
    publish_expect: Any = None  # async callable(str) agent.py sets with the room; None: nothing to publish
    ended: asyncio.Event = field(default_factory=asyncio.Event)  # set when the job shuts down or the room disconnects (agent.py): waits stop
    recall_task: Any = None  # the call's one recall fetch, started when the record first shows the recall tier
    offer_item: str | None = None  # the open item recall found for the repeat-caller offer (memory_offer.py); None: no offer
    offer_made: bool = False  # the offer was tried on this call: once only
    offer_open: str | None = None  # the item asked about, until the caller's next words answer it
    coach_seq: int = 0  # the newest coach note already added to a turn (hitl_interventions row id)
    compactor: Any = None  # the call's Compactor (compaction.py); None: the context is never compacted
    closing: str = ""  # end_call (closing.py): "" not asked, "asked" waiting for the caller, "answered", "done" the goodbye is said
    end_reason: str = ""  # why the call ended (store.END_REASONS), the first set wins; the closed report carries it (agent.py)
    end_hint: str = ""  # why the coming end step ends the call (closing.note_end); closing.end takes it
    staff: Any = None  # the call's StaffOnCall (agent.py, with the humans flag); None: no staff voice can be on the call
    fault: Any = None  # human.FaultHandoff once a fault handed the call to a person: the assistant acts no more on this call
    fault_tries: int = 0  # escalation attempts after faults on this call (human.py); a hand-back clears `fault`, not this
    fault_hold: bool = False  # the job is starting (agent.py): a fault's handoff waits for staff and the pump (human.release_faults)
    gave_up: Any = None  # agent.py's relieve: called when a fault handoff gives up (human.fault_again)
    lines: Any = field(init=False)  # the fixed-line set for the channel (lines.py)

    def __post_init__(self):
        self.lines = lines.for_channel(self.channel)


def start_recall(deps: CallDeps, record: dict) -> None:
    """Once per call, the first time the record shows the recall tier: fetch memory of earlier calls in the background
    (no turn waits on it). The next turn's record carries it. Not after a forget, not when the record has it already."""
    if (deps.recall_task is not None or deps.memory is None or deps.forgotten or record.get("recall")
            or not specialists.tier_ok(record.get("tier", "unverified"), "memory.recall")):
        return
    on_pack = (lambda pack: setattr(deps, "offer_item", memory_offer.pick(pack))) if memory_offer.enabled() else None
    deps.recall_task = asyncio.create_task(load_recall(deps.memory, deps.client, recall_query(record), on_pack))
def coach_note(deps: CallDeps, turn_ctx, coach) -> bool:
    """A supervisor's or observer's coach code from the call record: its fixed note goes into this turn's request only, once
    per code (the seq is remembered), never spoken and never into the saved context. A code outside the fixed list is ignored."""
    if not isinstance(coach, dict) or coach.get("code") not in COACH_NOTES or not isinstance(coach.get("seq"), int) \
            or coach["seq"] <= deps.coach_seq:
        return False
    deps.coach_seq = coach["seq"]
    turn_ctx.items.append(llm.ChatMessage(role="system", content=[COACH_NOTES[coach["code"]]], extra={"coach": coach["seq"]}))
    log.info("call %s: coach note added: %s", deps.call_id, coach["code"])  # the code only, a closed list
    return True


EXPECT_KINDS = ("pin", "")  # the only values synapse.expect ever carries: a fixed enum, never text or digits


async def expect_input(deps: CallDeps, kind: str) -> None:
    """Tell the page which input the agent waits for (a voice call has no event stream); anything but "pin" clears it."""
    kind = kind if kind in EXPECT_KINDS else ""
    if deps.publish_expect is None or deps.expecting == kind:
        return
    try:
        await deps.publish_expect(kind)
        deps.expecting = kind
    except Exception as e:
        log.warning("could not publish the expected input: %s", type(e).__name__)


async def settle_expect(deps: CallDeps) -> None:
    """The keypad posts to the gateway, not to the worker: once call-state holds the tier the pad was asked for, clear the ask."""
    if not deps.expecting:
        return
    try:
        have = (await deps.client.get_record())["tier"]
    except Exception as e:
        log.warning("could not read the call record: %s", type(e).__name__)
        return
    if specialists.tier_ok(have, "verify", deps.expect_need):
        await expect_input(deps, "")


# shortcut: polled, as the keypad has no event to the worker; each read is one call-state audit row (about 30 a minute while
# the pad is open), and a caller turn after PAD_WATCH still settles it (settle_expect). Upgrade: a call-state push on verify
PAD_POLL, PAD_WATCH = 2.0, 300.0  # seconds between reads of the tier while the pad is open, and the most it is watched


def watch_keypad(deps: CallDeps, agent: "SynapseAgent") -> None:
    """The keypad posts to call-state, not to the worker, so a caller who verified there heard nothing until they spoke.
    While the pad is open, read the tier; once call-state holds it, close the pad, say VOICE_OK and let the model carry on
    with the caller's request. Nothing is said when a caller turn settled it first, the agent changed, a person has or is
    waited for the call, or the call ended. One watcher per call: a second ask while one runs is left to it."""
    if deps.pad_watch is not None and not deps.pad_watch.done():
        return

    async def run() -> None:
        loop = asyncio.get_running_loop()
        until = loop.time() + PAD_WATCH
        while deps.expecting == "pin" and loop.time() < until:
            try:
                await asyncio.wait_for(deps.ended.wait(), PAD_POLL)
                return
            except TimeoutError:
                pass
            session = agent.session
            if deps.expecting != "pin" or session.current_agent is not agent or deps.mode != "active" or person_has_call(deps) \
                    or getattr(deps, "fault", None) is not None:
                return
            if session.user_state == "speaking":  # the caller's own turn may be saying done: it settles the pad itself
                continue
            try:
                tier = (await deps.client.get_record())["tier"]
            except Exception as e:  # the type only; the next read may work
                log.warning("call %s: could not read the call record: %s", deps.call_id, type(e).__name__)
                continue
            if not specialists.tier_ok(tier, "verify", deps.expect_need) or deps.expecting != "pin":
                continue
            await expect_input(deps, "")
            session.say(lines.VOICE_OK)
            await agent._tell_verification(llm.ChatContext.empty())  # the model learns the tier (and an agent's facts) first
            session.generate_reply(instructions=lines.CONTINUE)
            return
    deps.pad_watch = asyncio.create_task(run())  # held here: the loop keeps only a weak reference to a task


def timed_tool(fn):
    """Put under @function_tool: the tool body's time goes into the turn's evidence under the tool's name, whatever way
    it ends (a result, StopResponse, an error). The signature is kept, as the library reads it. Timing never changes
    what a tool returns: a call with no evidence to write to (a tool run outside a session) is left alone."""
    @functools.wraps(fn)
    async def run(self, *args, **kw):
        started = time.perf_counter()
        try:
            return await fn(self, *args, **kw)
        finally:
            try:
                deps = args[0].userdata if args and hasattr(args[0], "userdata") else self.session.userdata
                deps.evidence.tool(fn.__name__, time.perf_counter() - started)
            except Exception as e:  # evidence never costs the tool call
                log.debug("tool %s: evidence not recorded: %s", fn.__name__, type(e).__name__)
    return run


@function_tool(name=STEP_REFUSED_TOOL, description="Not offered to the model: the answer to a tool call the step does not allow.")
async def step_refused(context: RunContext["CallDeps"]) -> str:
    context.userdata.client.refused_soon("step_refused")  # a row for Refused attempts, in the background; best effort
    return STEP_REFUSED


def resolve(name: str) -> type["SynapseAgent"]:
    """The agent class for a registry name, imported from the registry's dotted path."""
    if name == specialists.FRONT_DOOR:
        from synapse.workers.front_door import FrontDoor
        return FrontDoor
    if name not in specialists.names():  # a studio agent pinned on this call, verified from its record
        from synapse.workers import studio_agent
        if (found := studio_agent.lookup(name)) is None:
            raise KeyError(name)
        return found
    module, _, cls = specialists.get(name).agent.partition(":")
    return getattr(importlib.import_module(module), cls)


def _studio_known(name: str) -> bool:
    from synapse.workers import studio_agent
    return studio_agent.known(name)


def studio_teams(step: AgentStep | None) -> str:
    """For a step whose handoff edges name pinned studio agents: the Teams lines their verified records give (the same
    format the composer uses). Empty for every built-in flow, so a built-in prompt is unchanged."""
    if step is None:
        return ""
    from synapse.workers import studio_agent
    names = [e.removeprefix("handoff_") for e in step.on if e.startswith("handoff_")]
    rows = [f"For {studio_agent.menu(n)}, call transfer with {n}." for n in names if studio_agent.known(n)]
    return ("\n\n## Teams added by this line\n" + "\n".join(rows)) if rows else ""


def nullable_enums(node, path: str = "") -> list[str]:
    """Paths of enums in a strict tool schema that allow null or whose type does not admit every value. Anthropic answers 400 to these."""
    bad = []
    if isinstance(node, dict):
        if "enum" in node:
            t = node.get("type")
            types = set(t) if isinstance(t, list) else {t} if t else set()
            kinds = {str: "string", int: "integer", float: "number", bool: "boolean"}
            if None in node["enum"] or "null" in types or (types and any(kinds.get(type(v)) not in types for v in node["enum"])):
                bad.append(path)
        for k, v in node.items():
            bad += nullable_enums(v, f"{path}/{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            bad += nullable_enums(v, f"{path}/{i}")
    return bad


def assert_strict_schemas(tools: list) -> None:
    """A tool whose strict schema carries a nullable enum (a parameter with a default) fails every model call: refuse it at registration."""
    bad = {s["name"]: p for s in llm.ToolContext(tools).parse_function_tools("anthropic", strict=True) if (p := nullable_enums(s))}
    if bad:
        raise ValueError(f"tool schema is invalid for strict mode (a default on an enum parameter?): {bad}")


class SynapseAgent(Agent):
    label: ClassVar[str] = specialists.FRONT_DOOR  # the registry name; subclasses set their own
    closes_calls: ClassVar[bool] = True  # holds end_call (closing.py); an agent whose caller turns code answers first sets False

    def __init__(self, *, chat_ctx: llm.ChatContext | None = None, by_handoff: bool = False,
                 instructions: str | None = None, previous: tuple[str, llm.ChatContext] | None = None,
                 rejoin: bool = False, tier: str | None = None, resumed: bool = False, step: AgentStep | None = None,
                 humans: bool = False):
        """by_handoff: entered by a transfer, so on_enter commits it; `previous` (label, context) is where the session
        returns if that cannot be committed. rejoin: that return; call-state still holds this agent, so no join.
        tier: the caller's verification tier in call-state's record at the handoff.
        resumed: a replacement agent for a call whose agent was lost; chat_ctx holds the note built from the record.
        step: the flow step this agent serves; its tools are the step's list (plus `transfer` for a handoff edge).
        humans: add the request_human tool (a caller can ask for a person); off by default."""
        # instructions= lets a marked test grade a candidate version without activating it
        # id= is the label, so the handoff item names the agent the registry and call-state know
        humans = humans or (step is not None and "handoff_human" in step.on)  # a person edge needs the tool even with the flag off: its failure says "unavailable"
        self._base_instructions = (system_prompt(self.label).text if instructions is None else instructions) + studio_teams(step)
        self._closes = self.closes_calls and closing_enabled()  # off: the tool list is exactly as before
        super().__init__(instructions=self._base_instructions, chat_ctx=chat_ctx, id=self.label,
                         tools=[*([make_request_human_tool()] if humans else []), *([make_end_call_tool()] if self._closes else [])])
        self._by_handoff, self._previous, self._rejoin, self._tier = by_handoff, previous, rejoin, tier
        self._cold_prompt = True  # its first model call has the longer deadline: a new agent has no cached prompt yet
        self._humans = humans
        self._resumed = resumed
        self._claim: str | None = None  # "transfer" or "action": what this turn has started
        self._verify_told: set[str] = set()  # teams a transfer was answered "verify first" for without asking call-state
        self._step, self._all_tools = step, list(self._tools)
        self._connectors, self._connector_tools = None, []  # the registry's connector tools, resolved again each turn (on_enter)
        assert_strict_schemas(self._all_tools)
        if step is not None:  # the same as update_tools before the agent runs (it is not awaitable here)
            self._tools = self._step_tools(step)
            self._chat_ctx = self._chat_ctx.copy(tools=self._tools)

    def _step_tools(self, step: AgentStep) -> list:
        keep = set(step.tools) | ({"transfer"} if any(e.startswith("handoff_") and e != "handoff_human" for e in step.on) else set()) | ({"request_human"} if self._humans else set()) | ({"end_call"} if self._closes else set())
        # a registry tool needs both gates: the step lists it, and its state and the call's allow-list offer it (connector_tools)
        return [t for t in self._all_tools if t.id in keep] + [t for t in self._connector_tools if t.id in step.tools] + [step_refused]

    async def _offer_connector_tools(self, call_id: str, turn_ctx: llm.ChatContext | None = None) -> None:
        """Offer the connector tools the registry allows this call now: one promoted or allow-listed after the call opened
        appears on the next turn, a revoked one or an unreadable registry removes it (it is refused at call time either way).
        The tool list is in the model's cached prefix, so the tools change only when the offered names do."""
        from synapse.workers import connector_tools  # lazy: it imports workers.common
        now = connector_tools.offered(self._connectors, call_id)
        if [t.id for t in now] == [t.id for t in self._connector_tools]:
            return
        self._connector_tools = now
        want = self._step_tools(self._step) if self._step is not None else self._all_tools  # no step lists it: no connector tool
        if [t.id for t in want] == [t.id for t in self.tools]:  # a step that lists none of them
            return
        await self.update_tools(want)  # also drops a removed tool's calls from the agent's context
        if turn_ctx is not None:  # this turn's request is built from a copy made before the hook: the same filter
            turn_ctx.items[:] = turn_ctx.copy(tools=self.tools).items

    async def use_step(self, step: AgentStep) -> None:
        """The live agent follows the position to another step it serves: that step's tools from now on."""
        self._step = step
        await self.update_tools(self._step_tools(step))
        self._goal_note()

    def _goal_note(self) -> None:
        """The step's goal, as one system note in the agent's context at step entry (not in the instructions). Any earlier
        goal note (an earlier step, or another agent's copied context) is removed first: one goal, or none, is in effect."""
        self._chat_ctx.items[:] = [i for i in self._chat_ctx.items if not (i.type == "message" and i.extra.get("step_goal"))]
        if self._step is not None and self._step.goal:
            self._chat_ctx.items.append(llm.ChatMessage(role="system", content=[lines.step_goal_note(self._step.goal)],
                                                        extra={"step_goal": True}))

    def make_checks(self) -> list[SentenceCheck]:
        """The checks on each sentence the model says, in order; new instances for every reply."""
        return [MaskCheck()]

    async def llm_node(self, chat_ctx, tools, model_settings):
        stream = self._model_stream(chat_ctx, tools, model_settings, self.make_checks())
        try:
            async for chunk in stream:
                yield chunk
        finally:
            await stream.aclose()

    async def _sampled_node(self, chat_ctx, tools, model_settings, sampling: dict):
        """Agent.default.llm_node with temperature or top_p added to the request (the default node has no way to pass them)."""
        activity = self._get_activity_or_raise()
        tool_choice = model_settings.tool_choice if model_settings else NOT_GIVEN
        async with activity.llm.chat(chat_ctx=chat_ctx, tools=tools, tool_choice=tool_choice, extra_kwargs={"extra_body": dict(sampling)},
                                     conn_options=activity.session.conn_options.llm_conn_options) as stream:
            async for chunk in stream:
                yield chunk

    async def _model_stream(self, chat_ctx, tools, model_settings, checks: list[SentenceCheck], sampling: dict | None = None,
                            retry: bool = True):
        """The model call, with two fixed lines of ours in the same reply. No first token within the deadline: the
        caller hears MODEL_TROUBLE once and the model's answer follows if it arrives. The call fails before any token:
        the same line (unless already said) and the reply ends. This many failures in a row (the library's own limit,
        `max_unrecoverable_errors`, which it applies by closing the session without a word) and the caller hears
        FAULT_HANDOFF and the call goes to a person (human.start_fault_handoff); it is never ended for it. Any spoken line
        resets the library's own count, so this streak is what applies the limit. A long call's request refused for its size
        (compaction.py) is compacted and sent once more instead; refused again, the caller goes to a person the same way.
        After a fault handoff the model is never asked again: every reply is empty."""
        deps = self.session.userdata
        if getattr(deps, "fault", None) is not None:
            return
        failures: LlmFailures = deps.failures
        system = chat_ctx.get_by_id(INSTRUCTIONS_ID)
        log.info("call %s: model request, verification in the system text: %s", self.session.userdata.call_id,
                 system is not None and "Call system update" in (system.text_content or ""))  # a boolean, never text
        # the model's text goes through the output check; the fixed lines yielded below do not (code built them)
        node = self._sampled_node(chat_ctx, tools, model_settings, sampling) if sampling else Agent.default.llm_node(self, chat_ctx, tools, model_settings)
        it = checked_text(node, checks, failures.filtered_reply).__aiter__()
        first = asyncio.ensure_future(it.__anext__())
        told = False
        try:
            deadline = HANDOFF_FIRST_TOKEN_DEADLINE if self._cold_prompt else FIRST_TOKEN_DEADLINE
            self._cold_prompt = False
            await asyncio.wait({first}, timeout=deadline)
            if not first.done():
                told = True
                failures.deadlines += 1
                yield deps.lines.MODEL_TROUBLE + " "  # the model's answer, if it comes, follows in the same reply
            try:
                chunk = await first
            except StopAsyncIteration:
                return
            except Exception as e:  # the type only
                failures.streak += 1
                # status and the allow-list from the provider's error (type, request id, model), read before its body was blanked; never its text
                facts = getattr(e, "facts", None) or {}
                log.warning("call %s: model call failed before any token (%d in a row): %s status=%s type=%s req_id=%s model=%s",
                            self.session.userdata.call_id, failures.streak, type(e).__name__, getattr(e, "status_code", None),
                            facts.get("type"), facts.get("req_id"), facts.get("model"))
                if (compactor := getattr(deps, "compactor", None)) is not None and compactor.overflowed(e):
                    if retry and (ctx := await compactor.rescue(self, chat_ctx)) is not None:
                        failures.streak -= 1  # the same turn, asked again: only its outcome counts
                        async for chunk in self._model_stream(ctx, tools, model_settings, checks, sampling, retry=False):
                            yield chunk
                    elif not await compactor.give_up():
                        keep_reply(self.session)
                        now = not getattr(deps, "fault_hold", False)  # the job is starting: release_faults says the line that matches
                        start_fault_handoff(deps, self.session, said=now)  # never an end: the call goes to a person
                        if now:
                            yield fault_line(deps)
                    return
                if failures.streak >= self.session.conn_options.max_unrecoverable_errors:
                    keep_reply(self.session)  # the reply that carries the handoff line plays in full
                    now = not getattr(deps, "fault_hold", False)  # the job is starting: release_faults says the line that matches
                    start_fault_handoff(deps, self.session, said=now)  # first: a reply closed after the line still hands over
                    if now:
                        yield fault_line(deps)
                elif not told:
                    yield deps.lines.MODEL_TROUBLE
                return
            failures.streak = 0
            yield chunk
            async for chunk in it:
                yield chunk
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
            await it.aclose()

    def stt_node(self, audio, model_settings):
        """A backchannel over the agent's interruptible speech is emptied here, before the library turns it into an
        interruption (synapse/workers/backchannel.py). Read-backs are uninterruptible, so a "yeah" over one still passes."""
        def talking() -> bool:
            sp = self.session.current_speech
            return sp is not None and sp.allow_interruptions and not sp.interrupted and not sp.done()

        def held() -> None:
            try:
                call_id = self.session.userdata.call_id
            except (RuntimeError, ValueError):  # no session data (a node run alone): an exception here would end the STT stream
                call_id = ""
            emit_span("turn.backchannel", {}, call_id)

        return hold_backchannels(Agent.default.stt_node(self, audio, model_settings), talking, held)

    async def on_user_turn_completed(self, turn_ctx, new_message):
        self._claim = None
        taken = answering = False
        try:
            self.session.userdata.evidence.turn_ended(new_message)  # the first audio of the answer is timed from here
            if (engine := getattr(self.session.userdata, "engine", None)) is not None:
                # counted in call-state in the background, never awaited here; a waiting collect step may take the words
                taken = engine.turn_completed(new_message.text_content)
            if getattr(self.session.userdata, "closing", "") == "asked":  # the caller spoke after the feedback question (closing.py)
                answering = True
                self.session.userdata.closing = "answered"  # so a silence now is the usual idle path, not the goodbye
        except Exception:  # no session (a hook run alone): nothing to time
            pass
        if taken:  # the answer was for a flow step, not for the model; the screen still reads it, so an injection locks the call
            raw = new_message.text_content or ""
            if screen(raw).flagged:
                await self.session.userdata.client.guard_flag(guard_kind(raw), guard_rules(raw))
            self._record_held(new_message)
            raise StopResponse()
        raw = new_message.text_content or ""
        try:
            call_id = getattr(self.session.userdata, "call_id", None)
        except RuntimeError:  # no session (a hook run alone): no cue state, plain masking as before
            call_id = None
        flagged = guard_turn(new_message, call_id)
        try:
            deps = self.session.userdata
        except RuntimeError:  # no session (a hook run alone): no mode to gate on
            await self._tell_verification(turn_ctx)
            return
        if flagged:  # the lock lands in call-state before the model can call a tool
            await deps.client.guard_flag(guard_kind(raw), guard_rules(raw))
        await memory_offer.answer_offer(deps, new_message.text_content or "", turn_ctx, self._chat_ctx)
        await self._offer_connector_tools(deps.call_id, turn_ctx)
        await self._tell_verification(turn_ctx)
        if deps.digit_pace is not None:  # only a bool leaves here: masked digits, and not an injection
            deps.digit_pace.turn(not flagged and (new_message.text_content or "") != raw)
        try:
            await gate(deps, new_message.text_content or "", lambda: self.session.say(deps.lines.WAITING_NOTICE),  # last: the turn is observed first
                       lambda: fault_turn(deps, self.session))
        except StopResponse:  # a cancel phrase passes the gate and is recorded by the framework; a dropped turn is recorded here
            self._record_held(new_message)
            raise
        if answering and is_feedback(raw) and can_close(deps, self.session):  # the model is not asked: it once searched and replayed an answer
            say_goodbye(self.session, deps)
            self._record_held(new_message)
            raise StopResponse()

    def _record_held(self, new_message) -> None:
        """While the queue or a person holds the call this turn is dropped (StopResponse) and the framework then records
        nothing, so the call record, the observer and the call-end summary would miss it: record it here, as ConfirmedAction does.
        A collect step's answer in an active call goes to the transcript only (record_dropped), as it never reached a model."""
        try:
            deps = self.session.userdata
        except RuntimeError:
            return
        new_message.content = [mask_display(new_message.text_content or "", deps.call_id)]
        if deps.mode in ("waiting", "passive"):
            self._chat_ctx.items.append(new_message)
            self.session._conversation_item_added(new_message)
        else:
            record_dropped(self.session, new_message)

    def _handback_note(self, turn_ctx, handback) -> bool:
        """A person handed the call back with a closed summary: its fixed note goes into this turn's request and stays in the
        agent's context (marked by the hand-back's id in `extra`), so later turns do not re-ask either. Once per hand-back;
        anything off the closed lists is ignored. A resumed agent's empty context gets it again from the record."""
        if not isinstance(handback, dict) or not isinstance(hid := handback.get("id"), str) or (note := handback_note(handback)) is None:
            return False
        if any(i.type == "message" and i.extra.get("handback") == hid for i in self._chat_ctx.items):
            return False
        msg = llm.ChatMessage(role="system", content=[note], extra={"handback": hid})
        turn_ctx.items.append(msg)
        self._chat_ctx.items.append(msg)
        log.info("handback note added")  # the codes are in the call record; nothing else is logged
        return True

    async def _tell_verification(self, turn_ctx) -> None:
        """The model cannot see the keypad: when call-state's tier differs from what this context was last told (a note
        carries it in `extra`), add one system note saying what is true now, to this turn's request and to the agent's
        context. Built from the tier alone; a failed read is logged and the turn goes on."""
        deps = None
        try:
            deps = self.session.userdata
            record = await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT)
            tier = record["tier"]
        except Exception as e:  # anything: this hook never stops the turn. The type only, never the text
            log.warning("call %s: could not read the call record: %s", getattr(deps, "call_id", "?"), type(e).__name__)
            return
        start_recall(deps, record)
        coach_note(deps, turn_ctx, record.get("coach"))
        self._handback_note(turn_ctx, record.get("handback"))
        told = next((i.extra["tier"] for i in reversed(self._chat_ctx.items) if i.type == "message" and "tier" in i.extra),
                    "unverified")
        if tier != told:  # the note in the conversation says what changed, right before the caller's question
            note = llm.ChatMessage(role="system", content=[deps.lines.verification_note(tier), lines.SYSTEM_LINES_NOTE],
                                   extra={"tier": tier})
            turn_ctx.items.append(note)
            self._chat_ctx.items.append(note)
        # the same fact in the agent's instructions, which is the system text of EVERY request of the turn. The note above
        # is only a user-turn <instructions> block, and the library rebuilds the system text from `instructions` before the
        # model sees a tool's result: the request that makes the spoken answer after a tool call carries nothing else.
        if tier == "unverified" and self.instructions == self._base_instructions:
            return
        facts = await self._facts(tier)
        recall = recall_note(record) if record.get("recall") else ""  # the one place recall reaches the model, for every agent
        # caller data goes after CALLER_SECTION: the cached text before it is shared by every call (with "history" caching
        # the section enters this call's own cache entry too, so it must stay the same from request to request)
        text = self._base_instructions + CALLER_SECTION + "\n\n".join(filter(None, (deps.lines.verification_note(tier), facts, recall)))
        if self.instructions != text:
            await self.update_instructions(text)  # the agent's context and `instructions`, for later requests
            idx = turn_ctx.index_by_id(INSTRUCTIONS_ID)
            if idx is not None:  # this turn's own copy, made before the hook ran
                turn_ctx.items[idx] = self._chat_ctx.get_by_id(INSTRUCTIONS_ID)

    async def _facts(self, tier: str) -> str:
        """More text for the instructions after the verification note, built by code from the services' answers. None
        here: an agent that has bank data to tell the model overrides this."""
        return ""

    @staticmethod
    def checking(context: RunContext, source=None):
        """Wrap a slow bank or memory call: if the session stays idle that long, code speaks a fixed filler line (never
        model text, never a promise). The scheduler waits for the session to be idle, so it never talks over a fixed
        line or the confirmation's read-back, and it stops when the call returns or the turn is interrupted. `source`
        replaces the default line sequence (a knowledge agent's per-turn one)."""
        deps = context.session.userdata
        if deps.lines is lines.CHAT:  # a typed turn: nothing is spoken, and "one moment" is not chat wording
            return contextlib.nullcontext()
        s = pace.settings()
        return context.with_filler(source or lines.filler_source(deps, s.filler_variants, s.filler_delay), delay=s.filler_delay,
                                   interval=lines.FILLER_INTERVAL, max_steps=len(lines.FILLER))

    def _claim_turn(self, kind: str) -> bool:
        """False when the other kind holds this turn. Synchronous, so tools running at once cannot both win."""
        if self._claim not in (None, kind):
            return False
        self._claim = kind
        return True

    async def _join(self, deps: CallDeps) -> bool:
        """Commit the handoff in call-state. A refusal (the pending request lapsed) gets one fresh request and one more try;
        "already active" there means an earlier try did commit, so the join is done."""
        for attempt in range(2):
            try:
                if attempt:
                    refused = (await deps.client.request_handoff(self.label)).get("refused")
                    if refused == "already active":  # the first join committed and only its answer was lost
                        return True
                    if refused:
                        return False
                if deps.engine is None:
                    await deps.client.mark_joined(self.label)
                else:  # the answer carries the new position: the engine takes it
                    joined = await deps.client.mark_joined(self.label, flow=True)
                    if joined.get("flow"):
                        try:
                            await deps.engine.observed(joined["flow"])
                        except Exception as e:  # the join is committed: a fault here must not make it look failed
                            log.warning("call %s: flow position not taken after join: %s", deps.call_id, type(e).__name__)
                return True
            except Exception as e:  # the type only, never the text
                log.warning("call %s: join as %s failed (try %d): %s", deps.call_id, self.label, attempt + 1, type(e).__name__)
        return False

    async def _after_join(self, deps: CallDeps) -> None:
        # the line is spoken here, not by the old agent's tool: the old agent's speech must finish before this agent
        # starts (the library drains it), so a line spoken there delayed this agent's first model request by the
        # length of the line. Here the request starts while the line plays; the reply is queued behind it. The line
        # is also never spoken for a move that did not happen (the join comes first).
        pending = self._turn_unanswered()  # read before the transfer line joins the history
        line = self.session.say(lines.transfer_line(self.label))
        if self.label == specialists.FRONT_DOOR:  # a hand-back
            if pending:  # the specialist handed the caller's question back: answer it, as after a forward handoff
                await self._tell_verification(llm.ChatContext.empty())
                self.session.generate_reply(instructions=lines.CONTINUE)
            else:  # nothing pending: code asks what else is needed and the model answers the next turn only
                self.session.say(lines.BACK_AT_MENU)
            return
        if self._tier is not None and not specialists.tier_ok(self._tier, "handoff", specialists.entry_tier(self.label)):
            # the tier was read before the old agent's speech drained and before this line plays (seconds): the caller
            # may have verified since. Say the line out first, then read the record again, so the keypad line is never
            # said to a caller who has just entered their details
            await line
            self._tier = await self._tier_now(deps)
            if specialists.tier_ok(self._tier, "handoff", specialists.entry_tier(self.label)):
                # the handoff note and instructions still say "not verified": say what is true before the model replies
                await self._tell_verification(llm.ChatContext.empty())
        if self._tier is not None and not specialists.tier_ok(self._tier, "handoff", specialists.entry_tier(self.label)):
            # the model could only call a tool that call-state refuses and then tell the caller to use the keypad:
            # two model rounds for a fixed answer. Code says it, and the model answers the caller's next turn
            self.session.say(deps.lines.KEYPAD_ENTRY)
        else:
            # the model's first reply here is the one that acts: it must carry what the services know (the cards) too
            await self._tell_verification(llm.ChatContext.empty())
            self.session.generate_reply(instructions=lines.CONTINUE)

    def _turn_unanswered(self) -> bool:
        """The handoff context ends with a caller line nobody answered: the old agent transferred without a word."""
        spoken = [i for i in self.chat_ctx.items if i.type == "message" and i.role in ("user", "assistant")]
        return bool(spoken) and spoken[-1].role == "user"

    async def _tier_now(self, deps: CallDeps) -> str | None:
        """The tier in call-state's record now: one bounded call on loopback; the earlier value when it cannot be read."""
        try:
            return (await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT))["tier"]
        except Exception as e:  # the type only
            log.warning("call %s: could not re-read the tier: %s", deps.call_id, type(e).__name__)
            return self._tier

    async def on_enter(self) -> None:
        deps: CallDeps = self.session.userdata
        from synapse.workers import connector_tools  # lazy: it imports workers.common
        self._connectors = connector_tools.runtime(deps.call_id, deps.client)  # None when unconfigured: no connector tools
        await self._offer_connector_tools(deps.call_id)
        if not self._rejoin:  # a rejoin never left the step: its context has the note already
            self._goal_note()
        if deps.channel == "chat" and lines.CHAT.PROMPT_NOTE not in self._base_instructions:  # code adds it; the registry prompt is unchanged
            self._base_instructions += "\n\n" + lines.CHAT.PROMPT_NOTE
            await self.update_instructions(self._base_instructions)
        for c in (deps.client, deps.memory, deps.knowledge):  # later requests carry this agent's name
            if c is not None:
                c.set_agent(self.label)
        if (tts := getattr(self.session, "tts", None)) is not None and os.environ.get("TTS_URL"):
            retarget_tts(tts, os.environ["TTS_URL"], self.label)  # the speech client's certificate follows the active agent
        if job := get_job_context(required=False):
            # one job per call and one process per job (the SDK default), so this value belongs to this call
            job.proc.userdata["synapse_agent"] = self.label
        if self._resumed:  # no greeting, no join, no hop: call-state already holds this agent as the active one
            try:
                self.session.say(lines.RESUME_LINE)
                await self._tell_verification(llm.ChatContext.empty())  # the model learns the tier and the cards first
                self.session.generate_reply(instructions=lines.RESUME_CONTINUE)
            except Exception as e:  # the caller must not be left in silence
                log.warning("call %s: resume of %s failed: %s", deps.call_id, self.label, type(e).__name__)
                self.session.say(lines.ENTRY_FAILED)
            return
        if self._rejoin:  # call-state never moved: this agent is still the active one
            self.session.say(lines.TRANSFER_DID_NOT_HAPPEN)
            return
        if not self._by_handoff:
            if self._step is not None and deps.engine is not None:
                await deps.engine.agent_entered(self)  # its entry line, when the position says it is due
            else:
                self.session.say(lines.GREETING)  # fixed line, no model call; the session starts only once the caller is in
            return
        if await self._join(deps):
            try:
                await self._after_join(deps)
            except Exception as e:  # the transfer happened: the caller is with this agent and must not be left in silence
                log.warning("call %s: entry of %s failed: %s", deps.call_id, self.label, type(e).__name__)
                try:
                    self.session.say(lines.ENTRY_FAILED)
                except Exception as e2:  # nothing more can be done from here
                    log.warning("call %s: entry fallback line failed: %s", deps.call_id, type(e2).__name__)
            return
        label, ctx = self._previous  # the move did not happen: back to the agent call-state still holds
        step = deps.engine.agent_step() if deps.engine is not None else None  # the position did not move
        self.session.update_agent(resolve(label)(chat_ctx=ctx, rejoin=True, humans=self._humans, **({"step": step} if step else {})))

    async def _no_edge(self, deps: CallDeps, target: str) -> list[str] | None:
        """With no local step (no flow engine) call-state's own position says whether the step has a handoff edge to `target`.
        Only an agent step that lacks it answers, with the step's handoff names; anything else (a confirmation, no flow, an unreadable
        position) is None, call-state's decision as before. The check is advisory, never a gate: call-state refuses every handoff its
        own step does not list."""
        try:
            pos = await deps.client.get_flow()
        except Exception:  # unreadable: call-state decides on the handoff itself
            return None
        handoffs = (pos.get("body") or {}).get("handoffs", (target,))
        return list(handoffs) if pos.get("type") == "agent" and target not in handoffs else None

    def _verify_hint(self, target: str) -> str:
        """The tool text for a transfer the caller's tier does not allow yet: the way to verify this agent has."""
        if "verify_caller" in {t.id for t in self.tools}:
            return lines.verify_first(target)
        if self._step is None or "handoff_front_door" in self._step.on:  # a specialist cannot verify: the front door can
            return lines.verify_via_front_door()
        return lines.verify_unavailable()

    async def _verify_before(self, deps: CallDeps, target: str) -> bool:
        """True for the first transfer to a built-in team the caller's tier does not reach yet: the model is told how to
        verify and call-state's hand-off is not asked; the worker reports the refusal, so Refused attempts shows it. A repeat to the
        same team (told to verify, did not) and an unreadable record go to call-state, which refuses and records it.
        Built-in teams only: their entry tier here is the one call-state checks (AgentView.entry_tier); studio agents go there."""
        if target not in specialists.names() or target in self._verify_told:
            return False
        try:
            tier = (await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT))["tier"]
        except Exception as e:  # the type only: call-state decides
            log.warning("call %s: could not read the tier before a transfer: %s", deps.call_id, type(e).__name__)
            return False
        if specialists.tier_ok(tier, "handoff", specialists.entry_tier(target)):
            return False
        self._verify_told.add(target)
        deps.client.refused_soon("verify_first")  # in the background: the transfer turn never waits on the report
        log.info("call %s: transfer to %s needs verification first; told the model, call-state not asked", deps.call_id, target)
        return True

    @function_tool
    @timed_tool
    async def transfer(self, context: RunContext[CallDeps], target: str) -> str | Agent:
        """Hand the caller to another team: a team name from your Tools section, or front_door for the main menu.

        Args:
            target: the team name, for example lost_card
        """
        if target == self.label or not (target in specialists.names() | {specialists.FRONT_DOOR} or _studio_known(target)) \
                or (self._step is not None and f"handoff_{target}" not in self._step.on):
            # no service call for a name the model made up, or one the step has no edge to
            return NO_SUCH_AGENT if self._step is None else no_such_agent(e.removeprefix("handoff_") for e in self._step.on if e.startswith("handoff_"))
        if self._claim == "transfer":  # a second transfer in one turn: the first is the only one, and says its own line
            raise StopResponse()
        if not self._claim_turn("transfer"):  # a bank request already started this turn
            context.session.say(lines.FINISH_FIRST)
            raise StopResponse()
        if not provider_ok(context.userdata.provider_report, target):  # that agent's model was refused at start-up
            context.session.say(lines.TRANSFER_NOT_POSSIBLE)
            raise StopResponse()
        client, line = context.userdata.client, lines.TRANSFER_DID_NOT_HAPPEN
        if self._step is None and (here := await self._no_edge(context.userdata, target)) is not None:  # after the claim: the await must not let a bank request in first
            self._claim = None
            return no_such_agent(here)
        if await self._verify_before(context.userdata, target):
            self._claim = None
            return self._verify_hint(target)
        try:
            r = await client.request_handoff(target)
            if "refused" in r:
                if r["refused"].startswith("tier too low"):  # the model can fix this one: verify, then ask again
                    self._claim = None
                    return self._verify_hint(target)
                line = lines.refusal_line(r["refused"])
            else:
                # a read refused for a stale sid answers the tier only (the same for any account): the rest is an empty note
                record = {**CallMemory().model_dump(), **await client.get_record()}
                if not context.speech_handle.interrupted:  # the framework discards an interrupted handoff
                    ctx = handoff_context(context.session.history, record, handoff_reason(self.label, target), target, notes=context.userdata.lines)
                    engine = getattr(context.userdata, "engine", None)
                    step = engine.agent_step(self._step.on[f"handoff_{target}"]) if engine and self._step else None
                    return resolve(target)(chat_ctx=ctx, by_handoff=True, previous=(self.label, self.chat_ctx.copy()),
                                                 tier=record["tier"], humans=self._humans, **({"step": step} if step else {}))
        except Exception as e:  # any step: the caller hears one fixed line and the model says nothing more
            log.warning("call %s: handoff to %s failed: %s", context.userdata.call_id, target, type(e).__name__)
        context.session.say(line)
        raise StopResponse()

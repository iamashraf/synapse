"""The base agent: one voice session, agents that hand off to each other inside it.

The model chooses to call `transfer`; call-state decides (hop limit, pending handoff, known target); the next agent's
on_enter commits the move, and when it cannot, the session goes back to the previous agent. What the caller hears about
a transfer, including every refusal and failure, is a fixed line from lines.py spoken by code; the model's response for
that turn then stops. One thing changes state per turn: a transfer or a bank action, never both."""
import asyncio
import contextlib
import functools
import json
import logging
import os
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar

from livekit.agents import NOT_GIVEN, Agent, RunContext, StopResponse, function_tool, get_job_context, llm, stt
from livekit.agents.telemetry import tracer
from livekit.agents.utils import is_given

from synapse import tiers
from synapse.envcfg import env_setting
from synapse.errlog import task_failed, warn_limited
from synapse.callmemory import CallMemory
from synapse.flow.model import AgentStep
from synapse.providers.factory import CALLER_SECTION, voice_prefix_sha
from synapse.guard.levels import screen_at
from synapse.guard import mask_display
from synapse.interventions import COACH_NOTES, handback_note
from synapse.tools.spec import builtin_specs
from synapse.tracing import emit_span
from synapse.workers import ability, lines, pace
from synapse.workers.backchannel import hold_backchannels
from synapse.workers.closing import can_close, enabled as closing_enabled, end as end_assistant, is_feedback, keep_reply, make_end_call_tool, person_has_call, say_goodbye, spoken_rating
from synapse.workers.common import (CallStateClient, LlmFailures, MemoryClient, TurnEvidence, agent_line_before, audit_rows, guard_turn,
                                    keep_held_turn, load_recall, recall_query, record_dropped, relabel_calls, remember_policy, call_vocab, scrub_ctx, slot_request_ctx, speakable_ids)
from synapse.workers.caller_data import caller_data_text, with_caller_data
from synapse.workers.handoff import handoff_context, handoff_gaps, handoff_reason, recall_note
from synapse.workers.knowledge_offer import _reply_speech
from synapse.workers.human import fault_line, fault_turn, hand_to_person, make_request_human_tool, start_fault_handoff, turn_hook
from synapse.workers.pinned import live_view
from synapse.workers.output import CodeSaysOffer, FirstClause, MaskCheck, NoProductClaims, SentenceCheck, TeamNames, checked_text
from synapse.workers.providers_wiring import provider_ok
from synapse.workers.waiting import gate

if TYPE_CHECKING:
    from synapse.voiceprint.embedder import Embedder
    from synapse.workers.knowledge_client import KnowledgeClient

log = logging.getLogger(__name__)
NO_SUCH_AGENT_HEAD = "No such agent"  # every refusal of a transfer target starts with this
NO_SUCH_AGENT = f"{NO_SUCH_AGENT_HEAD}. Use a name from your Tools section."


def no_such_agent(targets) -> str:
    """The refusal for a target this step has no edge to, naming the step's own targets so the model can transfer again."""
    targets = [t for t in targets if t != "human"]
    return f"{NO_SUCH_AGENT_HEAD} at this step. The teams you can transfer to here: {', '.join(targets)}." if targets else NO_SUCH_AGENT
STEP_REFUSED = "That is not available at this step. Nothing was done. Do not tell the caller it was done."
STEP_REFUSED_TOOL = "step_refused"
WAY_OUT = ("request_human", "end_call")  # the tools a locked or capped call keeps: the way to a person and the way out
# Seconds before the caller hears the fixed trouble line; under agent.LLM_CONN's attempt timeout (agent.py refuses a start where it is not).
FIRST_TOKEN_DEADLINE = env_setting("FIRST_TOKEN_DEADLINE", "4.5", float, 0.5, 60)  # raise with LLM_ATTEMPT_TIMEOUT for a slow local model
# An agent's first model call has no cached prompt: it gets this longer deadline.
HANDOFF_FIRST_TOKEN_DEADLINE = env_setting("HANDOFF_FIRST_TOKEN_DEADLINE", "6.0", float, 0.5, 60)
INSTRUCTIONS_ID = "lk.agent_task.instructions"  # the library's id for the instructions message; its value must not change
PLAYOUT_WAIT = 30.0  # seconds a transfer waits for the old agent's own speech before it asks for the handoff anyway
RECORD_WAIT = 1.5  # seconds a caller turn waits for the call record before it goes on without the verification check


ROUTING_TOOLS = frozenset({"transfer", "end_call", "check_verification", "verify_caller", "forget_me"})  # the tools whose results hold no figure: any other tool may return a rate or a fee


@dataclass
class CallDeps:
    """The session's userdata: what every agent of one call shares."""

    call_id: str
    client: CallStateClient
    memory: MemoryClient | None
    freeze_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    failures: LlmFailures = field(default_factory=LlmFailures)
    evidence: TurnEvidence = field(default_factory=TurnEvidence)
    mode: str = "active"  # call-state's escalation mode for this call: active, waiting or passive
    waiting_told: bool = False
    screen_policy: tuple | None = None  # (level, slots, vocab, version) the owning agent last screened under (common.remember_policy)
    pump: object | None = None
    presearch: Any = None  # the knowledge search of a hand-off in progress (workers.handoff_presearch)
    knowledge: "KnowledgeClient | None" = None  # None: a knowledge agent refuses
    engine: object | None = None  # the flow engine, when call-state holds a flow for this call
    provider_report: object = None
    sampling: bool = False  # the call's model accepts temperature and top_p; False: neither is ever sent
    forgotten: bool = False  # the caller's data was deleted on this call: nothing of it is saved at hang-up
    embedder: "Embedder | None" = None  # None: voice verification is unavailable
    enrol_offered: bool = False  # once only
    grounding: dict | None = None  # the last knowledge reply's grounding, until the agent line it belongs to is posted
    published: tuple[str, ...] = ()  # the bank's published numbers this call's replies were shown (guard.public_numbers): an agent line may keep them
    issued: tuple[str, ...] = ()  # digits of ids the system gave the model on this call, under a label the policy opts in (common.note_issued); speech only
    caller_runs: set[str] = field(default_factory=set)  # digits the caller said or typed on this call (common.note_caller): never spoken as issued
    caller_tail: str = ""  # the last digits the caller said, across turns: a number split over two turns is still theirs
    issued_off: bool = False  # no issued id is spoken: a resumed call (what the caller said before is unknown), or a number said in a form that is not digits
    channel: str = "voice"  # "voice", "chat" or "chat+voice": from the dispatch metadata, never from the client
    digit_pace: Any = None
    filler_fired: int = 0  # a count, never text
    chat_gate: Any = None
    expecting: str = ""  # the input kind the page was told to open: "pin" or ""
    expect_need: str = ""  # the tier the pad was asked for: the pad closes once call-state holds it
    pad_watch: Any = None  # one per call
    publish_expect: Any = None  # async callable(str); None: nothing to publish
    ended: asyncio.Event = field(default_factory=asyncio.Event)  # set when the job shuts down or the room disconnects
    recall_task: Any = None
    coach_seq: int = 0  # the newest coach note already added to a turn
    compactor: Any = None
    closing: str = ""  # end_call: "" not asked, "asked" waiting for the caller, "answered", "done" the goodbye is said
    end_reason: str = ""  # why the call ended (store.END_REASONS), the first set wins
    end_hint: str = ""  # why the coming end step ends the call; closing.end takes it
    staff: Any = None
    fault: Any = None  # human.FaultHandoff once a fault handed the call to a person: the assistant acts no more on this call
    fault_tries: int = 0  # a hand-back clears `fault`, not this
    fault_hold: bool = False  # the job is starting: a fault's handoff waits for staff and the pump
    unstaffed: bool = False  # an escalation found nobody free: no code offers a person again on this call
    offer_due: bool = False  # a tool result over its limit: the reply after it ends with HUMAN_OFFER, said by code, never capped
    offer_said: bool = False  # code said HUMAN_OFFER: the flow is told the caller was offered a person once it has played
    gave_up: Any = None
    lost_chat_line: Any = None
    lines: Any = field(init=False)

    def __post_init__(self):
        self.lines = lines.for_channel(self.channel)


def start_recall(deps: CallDeps, record: dict) -> None:
    """Once per call, the first time the record shows the recall tier: fetch memory of earlier calls in the background.
    Not after a forget, not when the record has it already."""
    if (deps.recall_task is not None or deps.memory is None or deps.forgotten or record.get("recall")
            or not tiers.tier_ok(record.get("tier", "unverified"), "memory.recall")):
        return
    deps.recall_task = asyncio.create_task(load_recall(deps.memory, deps.client, recall_query(record)))
def coach_note(deps: CallDeps, turn_ctx, coach) -> bool:
    """A coach code from the call record: its fixed note goes into this turn's request only, once per code, never spoken and
    never into the saved context. A code outside the fixed list is ignored."""
    if not isinstance(coach, dict) or coach.get("code") not in COACH_NOTES or not isinstance(coach.get("seq"), int) \
            or coach["seq"] <= deps.coach_seq:
        return False
    deps.coach_seq = coach["seq"]
    turn_ctx.items.append(llm.ChatMessage(role="system", content=[COACH_NOTES[coach["code"]]], extra={"coach": coach["seq"]}))
    log.info("call %s: coach note added: %s", deps.call_id, coach["code"])
    return True


EXPECT_KINDS = ("pin", "")  # the only values synapse.expect ever carries: never text or digits


async def expect_input(deps: CallDeps, kind: str) -> None:
    """Tell the page which input the agent waits for; anything but "pin" clears it."""
    kind = kind if kind in EXPECT_KINDS else ""
    if deps.publish_expect is None or deps.expecting == kind:
        return
    try:
        await deps.publish_expect(kind)
        deps.expecting = kind
    except Exception as e:
        log.warning("could not publish the expected input: %s", type(e).__name__)


async def settle_expect(deps: CallDeps) -> None:
    """Once call-state holds the tier the pad was asked for, clear the ask."""
    if not deps.expecting:
        return
    try:
        have = (await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT))["tier"]
    except Exception as e:
        log.warning("could not read the call record: %s", type(e).__name__)
        return
    if tiers.tier_ok(have, "verify", deps.expect_need):
        await expect_input(deps, "")


ROUTE_REASONS = ("caller_asked", "caller_need", "out_of_scope", "task_done")  # transfer's reason; anything else is audited as other
TURN_WALL_S = env_setting("TURN_WALL_S", "60", float, 10, 300)  # total seconds one model reply may take, first token to last
TOOL_MAX_CALLS = env_setting("TOOL_MAX_CALLS", "40", int, 5, 500)  # tool calls one call may make, all tools together
REPEAT_LIMIT = 4  # above call-state's MAX_VOICE_ATTEMPTS (3), so a caller's verify retries never trip it


def _same_args(raw: str) -> str:
    try:
        return json.dumps(json.loads(raw), sort_keys=True)
    except ValueError:
        return raw


def repeated_tool(items, limit: int = REPEAT_LIMIT) -> str | None:
    """The tool's name when the last `limit` tool calls in the context are one tool with the same arguments, whatever was
    said between them; otherwise None."""
    calls = [i for i in items if i.type == "function_call"][-limit:]
    if len(calls) < limit or len({(c.name, _same_args(c.arguments)) for c in calls}) > 1:
        return None
    return calls[0].name


def demo_fault(deps) -> bool:
    """Stage switch for "the assistant fails and a person picks up", off by default: true once per call when SYNAPSE_DEMO_SEED=1
    and the call's flow is named in DEMO_FAULT_FLOWS (comma list). The caller is then handed to a person as a failed model is."""
    flows = os.environ.get("DEMO_FAULT_FLOWS", "")
    view = getattr(getattr(deps, "engine", None), "view", None)
    if not flows or os.environ.get("SYNAPSE_DEMO_SEED") != "1" or view is None or getattr(deps, "demo_faulted", False):
        return False
    if view.flow not in flows.split(","):
        return False
    deps.demo_faulted = True
    return True


PAD_POLL, PAD_WATCH = 2.0, 300.0  # seconds between reads of the tier while the pad is open, and the most it is watched


def watch_keypad(deps: CallDeps, agent: "SynapseAgent") -> None:
    """While the pad is open, read the tier; once call-state holds it, close the pad, say VOICE_OK and let the model carry on.
    Nothing is said when a caller turn settled it first, the agent changed, a person has or is waited for the call, or the
    call ended. One watcher per call."""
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
            if session.user_state == "speaking":
                continue
            try:
                tier = (await deps.client.get_record())["tier"]
            except Exception as e:
                log.warning("call %s: could not read the call record: %s", deps.call_id, type(e).__name__)
                continue
            if not tiers.tier_ok(tier, "verify", deps.expect_need) or deps.expecting != "pin":
                continue
            await expect_input(deps, "")
            session.say(lines.VOICE_OK)
            await agent._tell_verification(llm.ChatContext.empty())
            session.generate_reply(instructions=lines.CONTINUE)
            return
    deps.pad_watch = asyncio.create_task(run())  # held: the loop keeps only a weak reference
    deps.pad_watch.add_done_callback(task_failed("keypad watch"))


async def _transcribed(events, hooks, closed=()):
    """Each final transcript the turn will hold goes to the transcribed hooks before the turn commits (a held backchannel
    arrives empty and is not one); the stt_closed hooks run once when the stream ends (a pause for a task closes it, and
    on_exit does not run then)."""
    try:
        async for ev in events:
            if ev.type == stt.SpeechEventType.FINAL_TRANSCRIPT and ev.alternatives and ev.alternatives[0].text:
                for hook in hooks:
                    try:
                        hook(ev.alternatives[0].text)
                    except Exception as e:  # noqa: BLE001 any hook fault: raised here it would end the STT stream
                        warn_limited("transcribed hook", e)
            yield ev
    finally:
        for hook in closed:
            try:
                hook()
            except Exception as e:  # noqa: BLE001 a hook fault must not mask the stream's own end
                warn_limited("stt_closed hook", e)


async def _first_seen(upstream, seen):
    """The model's chunks unchanged; `seen()` is called once, on the first."""
    it = upstream.__aiter__()
    try:
        async for item in it:
            if seen is not None:
                seen()
                seen = None
            yield item
    finally:
        if hasattr(it, "aclose"):
            await it.aclose()


def _turns(deps):
    """The call's TurnTrace, or None for deps without turn evidence (a test's stand-in)."""
    return getattr(getattr(deps, "evidence", None), "turns", None)


def timed_tool(fn):
    """Put under @function_tool: the tool body's time goes into the turn's evidence under the tool's name, whatever way it
    ends, and into a tool.call span. The signature is kept, as the library reads it. Neither changes what a tool returns."""
    @functools.wraps(fn)
    async def run(self, *args, **kw):
        started, out, outcome = time.perf_counter(), None, "ok"
        try:
            out = await fn(self, *args, **kw)
            return out
        except StopResponse:
            raise
        except BaseException:
            outcome = "error"
            raise
        finally:
            seconds = time.perf_counter() - started
            try:
                deps = args[0].userdata if args and hasattr(args[0], "userdata") else self.session.userdata
                # a transfer's words are withheld; its outcome is not: "withheld" read as a failure to the quality check
                result = ("done" if isinstance(out, Agent) else "failed") if fn.__name__ == "transfer" else out
                deps.evidence.tool(fn.__name__, seconds, args=kw, result=result)
                spec = builtin_specs().get(fn.__name__)
                emit_span("tool.call", {"synapse.tool.name": fn.__name__, "synapse.tool.outcome": outcome,
                                        "synapse.tool.latency_s": round(seconds, 3),
                                        **({"synapse.tool.kind": spec.kind} if spec else {})}, getattr(deps, "call_id", ""))
            except Exception as e:
                log.debug("tool %s: evidence not recorded: %s", fn.__name__, type(e).__name__)
    return run


@function_tool(name=STEP_REFUSED_TOOL, description="Not offered to the model: the answer to a tool call the step does not allow.")
async def step_refused(context: RunContext["CallDeps"]) -> str:
    context.userdata.client.refused_soon("step_refused")
    return STEP_REFUSED


def resolve(name: str) -> Callable[..., "SynapseAgent"]:
    """The constructor of the agent pinned as `name`. KeyError for a name that is not pinned; defined_agent.Refused for a
    pinned one that failed its checks."""
    from synapse.workers import defined_agent
    if (make := defined_agent.maker(name)) is None:
        raise KeyError(name)
    return make


def studio_teams(step: AgentStep | None) -> str:
    """For a step whose handoff edges name pinned teams: the Teams lines their verified records give. The main menu is no team."""
    if step is None:
        return ""
    from synapse.workers import defined_agent
    names = [e.removeprefix("handoff_") for e in step.on if e.startswith("handoff_")]
    menu = lines.teams_menu({n: defined_agent.menu(n) for n in names if defined_agent.known(n)})
    return "\n\n" + menu if menu else ""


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
    """A tool whose strict schema carries a nullable enum fails every model call: refuse it at registration."""
    bad = {s["name"]: p for s in llm.ToolContext(tools).parse_function_tools("anthropic", strict=True) if (p := nullable_enums(s))}
    if bad:
        raise ValueError(f"tool schema is invalid for strict mode (a default on an enum parameter?): {bad}")


def gated_tools(tools: list, gate: str, locked: bool) -> list:
    """A guardrail above `state_changing` leaves a locked call only the way to a person and the way out."""
    if gate == "state_changing" or not locked:
        return tools
    return [t for t in tools if getattr(t, "id", None) in WAY_OUT]


async def unsaid_greeting(agent) -> None:
    """A chat opens with the caller's message, so a shown greeting would land below it. The model still gets the turn:
    without it, it answers that first message by asking for what the caller just gave."""
    history = agent.chat_ctx.copy()
    history.add_message(role="assistant", content=lines.GREETING)
    await agent.update_chat_ctx(history)


class SynapseAgent(Agent):
    label: ClassVar[str] = ""
    screen_level: ClassVar[str] = "standard"  # the caller-turn screen; a studio guardrail may raise it to strict
    verdict_gate: ClassVar[str] = "state_changing"
    slots: tuple = ()  # identifier classes this agent's tools declare under the pinned sensitivity policy (guard.slots)
    vocab = None  # that policy's word lists; None: the code default
    policy_version: str = ""
    pinned = None  # the Pinned this agent was built from; its policy is re-read against call-state's live view each turn
    _agent_span = None  # this agent's stay on the call: on_enter to on_exit
    closes_calls: ClassVar[bool] = True  # holds end_call; an agent whose caller turns code answers first sets False
    GRANTED: ClassVar[tuple[str, ...]] = ()  # catalogue impl ids
    min_delay_s: float | None = None  # endpointing; None: the worker's setting
    max_tool_steps: int = 3
    sampling: bool | None = None  # an agent with its own model: whether that one takes temperature; None: the call's
    _hooks: Mapping[str, list] = MappingProxyType({})  # hook name -> the granted abilities' callables, in grant order

    def __init__(self, *, chat_ctx: llm.ChatContext | None = None, by_handoff: bool = False,
                 instructions: str = "", previous: tuple[str, llm.ChatContext] | None = None,
                 rejoin: bool = False, tier: str | None = None, resumed: bool = False, step: AgentStep | None = None,
                 humans: bool = False, edge_line: str | None = None, **model_kw):
        """by_handoff: entered by a transfer, so on_enter commits it; `previous` (label, context) is where the session
        returns if that cannot be committed. rejoin: that return; call-state still holds this agent, so no join.
        tier: the caller's verification tier in call-state's record at the handoff.
        resumed: a replacement agent for a call whose agent was lost; chat_ctx holds the note built from the record.
        step: the flow step this agent serves; its tools are the step's list (plus `transfer` for a handoff edge).
        humans: add the request_human tool (a caller can ask for a person); off by default.
        model_kw: this agent's own llm, tts or turn_handling, passed to the library.
        edge_line: the line id the flow puts on the handoff edge this agent was entered by (BACK_AT_MENU)."""
        # a person edge needs the tool even with the flag off: over_limit is taken on the caller's yes, which is request_human
        humans = humans or (step is not None and ("handoff_human" in step.on or "over_limit" in step.on))
        self._base_instructions = instructions + studio_teams(step)
        self._closes = self.closes_calls and closing_enabled()
        made = [ability.factory(i)(self) for i in self.granted()]
        self._hooks = {}
        for m in made:
            for name, hook in m.hooks.items():
                self._hooks.setdefault(name, []).append(hook)
        if len(self._hooks.get("llm_node", ())) > 1:
            raise ValueError("two abilities give llm_node")
        fixed = [*([make_request_human_tool()] if humans else []), *([make_end_call_tool()] if self._closes else [])]
        super().__init__(instructions=self._base_instructions, chat_ctx=chat_ctx, id=self.label,
                         tools=[*fixed, *(m.tool for m in made), *self.http_tools()], **model_kw)
        # by name, whether granted or a class method: the tool list is in the model's cached prefix
        self._tools[len(fixed):] = sorted(self._tools[len(fixed):], key=lambda t: t.id)
        self._by_handoff, self._previous, self._rejoin, self._tier = by_handoff, previous, rejoin, tier
        self._edge_line = edge_line
        self._cold_prompt = True
        self._caller_parts: list[str] = []  # facts and recall: sent as the caller-data block, never in the instructions
        self._humans = humans
        self._resumed = resumed
        self._claim: str | None = None  # "transfer", "action", "human" or "end": what this turn has started
        self._early: list[asyncio.Task] = []  # this turn's screened hook tasks (the knowledge search beside the record read)
        self._verify_told: set[str] = set()
        self._step, self._all_tools = step, list(self._tools)
        self._connectors, self._connector_tools = None, []
        assert_strict_schemas(self._all_tools)
        if step is not None:
            self._tools = self._step_tools(step)
            self._chat_ctx = self._chat_ctx.copy(tools=self._tools)

    def granted(self) -> tuple[str, ...]:
        return self.GRANTED

    def has_data_tool(self) -> bool:
        return bool(set(self.granted()) - ROUTING_TOOLS)

    def http_tools(self) -> list:
        """The pinned http tools, run through the MCP server; only an agent defined as data has any."""
        return []

    def model(self):
        """The model that answers for this agent: its own, else the session's."""
        return self.llm if is_given(self.llm) else self.session.llm

    def _pace_session(self, session) -> None:
        """The session's tool cap and endpointing become this agent's. The library reads the cap from the session's options."""
        session.options.max_tool_steps = self.max_tool_steps
        digits = getattr(session.userdata, "digit_pace", None)
        if digits is None or not digits.armed:  # armed: release() applies this agent's delay
            s = pace.settings()
            session.update_options(endpointing_opts={"min_delay": self.min_delay_s or s.endpoint_min, "max_delay": s.endpoint_max})

    def connector_grants(self) -> tuple[str, ...] | None:
        """The connector tools this agent may be offered; None is any the step lists."""
        return None

    def _step_tools(self, step: AgentStep) -> list:
        keep = set(step.tools) | ({"transfer"} if any(e.startswith("handoff_") and e != "handoff_human" for e in step.on) else set()) | ({"request_human"} if self._humans else set()) | ({"end_call"} if self._closes else set())
        return [t for t in self._all_tools if t.id in keep] + [t for t in self._connector_tools if t.id in step.tools] + [step_refused]

    async def _offer_connector_tools(self, call_id: str, turn_ctx: llm.ChatContext | None = None) -> None:
        """Offer the connector tools the registry allows this call now, each turn. The tool list is in the model's cached
        prefix, so the tools change only when the offered names do."""
        may = self.connector_grants()
        if may == ():
            return
        from synapse.workers import connector_tools
        # the export read and a stale-export audit row (fsync) run on the audit thread, never the event loop; rows keep their order
        offered = await asyncio.get_running_loop().run_in_executor(connector_tools.audit_pool(), connector_tools.offered, self._connectors, call_id)
        now = [t for t in offered if may is None or t.id in may]
        if [t.id for t in now] == [t.id for t in self._connector_tools]:
            return
        self._connector_tools = now
        want = self._step_tools(self._step) if self._step is not None else self._all_tools
        if [t.id for t in want] == [t.id for t in self.tools]:
            return
        await self.update_tools(want)
        self.session.userdata.evidence.prefix_sha = voice_prefix_sha(self._base_instructions, [t.id for t in self.tools])
        if turn_ctx is not None:
            turn_ctx.items[:] = turn_ctx.copy(tools=self.tools).items

    async def use_step(self, step: AgentStep) -> None:
        """The live agent follows the position to another step it serves: that step's tools from now on."""
        self._step = step
        await self.update_tools(self._step_tools(step))
        self.session.userdata.evidence.prefix_sha = voice_prefix_sha(self._base_instructions, [t.id for t in self.tools])
        self._goal_note()

    def _goal_note(self) -> None:
        """The step's goal, as one system note in the agent's context at step entry. Any earlier goal note is removed first."""
        self._chat_ctx.items[:] = [i for i in self._chat_ctx.items if not (i.type == "message" and i.extra.get("step_goal"))]
        if self._step is not None and self._step.goal:
            self._chat_ctx.items.append(llm.ChatMessage(role="system", content=[lines.step_goal_note(self._step.goal)],
                                                        extra={"step_goal": True}))

    def make_checks(self) -> list[SentenceCheck]:
        """The checks on each sentence the model says, in order; new instances for every reply."""
        from synapse.workers import pinned
        titles = pinned.team_titles()
        g = getattr(self, "grounding", None)  # a knowledge agent's published numbers stay readable
        due = CodeSaysOffer(lambda: getattr(self.session.userdata, "offer_due", False))  # before the guard's sentence cap: it never counts a dropped offer
        first = FirstClause(lambda: (o := self.session.output).audio is not None and o.audio_enabled)
        # an agent with a data tool speaks figures from its results; every other agent says nothing of the product
        bare = [] if g or self.has_data_tool() else [NoProductClaims()]
        return [due, MaskCheck(g.published_numbers if g else None, vocab=lambda: call_vocab(self.session.userdata),
                                issued=lambda: speakable_ids(self.session.userdata)), *([TeamNames(titles)] if titles else ()), *bare, first]

    def reply_checks(self) -> list[SentenceCheck]:
        """make_checks() once per reply. The answer after a tool call is a new llm_node call under the same speech handle
        (agent_activity.py:4197 passes it on, :987 sets it in the context), so the sentence cap and a topic refusal carry
        across tool rounds; a new reply gets new checks. No handle (a direct llm_node call): new checks each time."""
        if (speech := _reply_speech()) is None:
            return self.make_checks()
        made = self.__dict__.setdefault("_reply_checks", weakref.WeakKeyDictionary())
        if speech not in made:
            made[speech] = self.make_checks()
        return made[speech]

    def _cap_tools(self, chat_ctx, tools):
        """Past TOOL_MAX_CALLS tool calls on the call, the model is offered only the way to a person and the way out."""
        deps = self.session.userdata
        seen = deps.__dict__.setdefault("tool_seen", set())
        seen.update(i.call_id for i in chat_ctx.items if i.type == "function_call")  # shortcut: ids of a compacted call count once and stay
        if len(seen) < TOOL_MAX_CALLS:
            return tools
        if not getattr(deps, "tool_capped", False):
            deps.tool_capped = True
            log.warning("call %s: %d tool calls: no more tools are offered", deps.call_id, len(seen))
            audit_rows(deps.call_id, self.label, [("tool_refused", "refused", "tool call limit")])
        return [t for t in tools if getattr(t, "id", None) in WAY_OUT]

    async def llm_node(self, chat_ctx, tools, model_settings):
        # an identifier the agent just asked for reaches the model this turn only; a value passed earlier never does, slots or not
        chat_ctx = slot_request_ctx(chat_ctx, {s.cls for s in self.slots})
        tools = self._cap_tools(chat_ctx, tools)
        if self.verdict_gate != "state_changing":
            tools = gated_tools(tools, self.verdict_gate, getattr(self.session.userdata.client, "locked", False))
        if node := self._hooks.get("llm_node"):
            stream = node[0](chat_ctx, tools, model_settings)
        else:
            stream = self._model_stream(chat_ctx, tools, model_settings, self.reply_checks())
        called = False
        try:
            async for chunk in stream:
                called = called or bool(isinstance(chunk, llm.ChatChunk) and chunk.delta and chunk.delta.tool_calls)
                yield chunk
        finally:
            await stream.aclose()
        deps = self.session.userdata
        if getattr(deps, "offer_due", False) and not called:  # a round that calls a tool leaves the offer to the next
            deps.offer_due = False
            if getattr(deps, "fault", None) is None and getattr(deps, "mode", "active") == "active":  # nobody queued yet
                deps.offer_said = True
                yield f" {deps.lines.HUMAN_OFFER}"  # after the checks: the reply sentence cap never drops it

    async def _sampled_node(self, chat_ctx, tools, model_settings, sampling: dict):
        """Agent.default.llm_node with temperature or top_p added to the request."""
        activity = self._get_activity_or_raise()
        tool_choice = model_settings.tool_choice if model_settings else NOT_GIVEN
        async with activity.llm.chat(chat_ctx=chat_ctx, tools=tools, tool_choice=tool_choice, extra_kwargs={"extra_body": dict(sampling)},
                                     conn_options=activity.session.conn_options.llm_conn_options) as stream:
            async for chunk in stream:
                yield chunk

    def _fault_line(self, deps) -> str:
        """The fixed line for a model fault that is not a handoff. A knowledge agent adds the person offer: no retry-only dead end."""
        g = getattr(self, "grounding", None)
        return deps.lines.MODEL_TROUBLE if g is None else g.model_fault()

    def _slow_line(self, deps) -> tuple[str, bool]:
        """(the line for a first token past its deadline, whether it is the trouble line). A knowledge turn waits with a filler:
        the answer may still come."""
        g = getattr(self, "grounding", None)
        if g is None:
            return deps.lines.MODEL_TROUBLE + " ", True
        return (f"{line} " if (line := g.waiting_line()) else ""), False

    async def _turn_wall(self, deps, failures, told: bool):
        """The reply passed TURN_WALL_S: one model failure on the streak, so enough of them hand the call to a person."""
        failures.streak += 1
        log.warning("call %s: the model's reply passed %s s (%d in a row)", deps.call_id, TURN_WALL_S, failures.streak)
        audit_rows(deps.call_id, self.label, [("turn.model", "error", "turn_wall")])
        if failures.streak >= self.session.conn_options.max_unrecoverable_errors:
            keep_reply(self.session)
            now = not getattr(deps, "fault_hold", False)
            start_fault_handoff(deps, self.session, said=now)
            if now:
                yield fault_line(deps)
        elif not told:
            yield self._fault_line(deps)

    async def _model_stream(self, chat_ctx, tools, model_settings, checks: list[SentenceCheck], sampling: dict | None = None,
                            retry: bool = True, on_first_token=None):
        """The model call, with two fixed lines of ours in the same reply. No first token within the deadline: the caller hears
        MODEL_TROUBLE once (a knowledge turn: a waiting line) and the model's answer follows if it arrives. The call fails before any token: the same line
        (unless already said) and the reply ends. The library's own limit of failures in a row would close the session without
        a word, so this streak applies it: the caller hears FAULT_HANDOFF and the call goes to a person; it is never ended for
        it. A request refused for its size is compacted and sent once more; refused again, the caller goes to a person the same
        way. After a fault handoff the model is never asked again: every reply is empty."""
        deps = self.session.userdata
        if getattr(deps, "fault", None) is not None:
            return
        view = getattr(getattr(deps, "engine", None), "view", None)
        if view is not None and view.type == "escalate" and not view.effects_done:
            return  # the step is being entered: its realiser queues the caller and speaks call-state's lines; the model adds nothing
        if getattr(deps, "repeat_handed", "") != "person" and repeated_tool(chat_ctx.items) is not None:
            log.warning("call %s: one tool called %d times in a row with the same arguments", deps.call_id, REPEAT_LIMIT)
            if getattr(deps, "repeat_handed", "") == "nobody":  # asked once already and nobody came: end it
                audit_rows(deps.call_id, self.label, [("turn.loop", "error", "loop")])
                end_assistant(self.session, "no_colleague", deps.lines.LOOP_END)
                return
            audit_rows(deps.call_id, self.label, [("turn.loop", "error", "repeat_limit")])
            if await hand_to_person(deps, self.session, "cannot_help", trigger="ai_flag"):
                deps.repeat_handed = "person"  # a person is coming: the model goes on as before
                return
            deps.repeat_handed = "nobody"
            yield deps.lines.LOOP_STUCK  # the model is not asked this turn
            return
        if demo_fault(deps):
            log.warning("call %s: demo fault injected: the model is not asked", deps.call_id)
            audit_rows(deps.call_id, self.label, [("turn.model", "error", "model_failed")])
            if await hand_to_person(deps, self.session, "cannot_help", trigger="ai_flag"):
                return
        failures: LlmFailures = deps.failures
        system = chat_ctx.get_by_id(INSTRUCTIONS_ID)
        log.info("call %s: model request, verification in the system text: %s", self.session.userdata.call_id,
                 system is not None and "Call system update" in (system.text_content or ""))  # a boolean, never text
        # the model's text goes through the output check; the fixed lines yielded below do not
        sent = with_caller_data(chat_ctx, self._caller_data_now(chat_ctx))  # innermost: no reader above ever sees it; compaction keeps chat_ctx
        node = self._sampled_node(sent, tools, model_settings, sampling) if sampling else Agent.default.llm_node(self, sent, tools, model_settings)
        if on_first_token is not None:
            node = _first_seen(node, on_first_token)
        it = checked_text(node, checks, failures.filtered_reply, lambda: self._fault_line(deps),
                          getattr(_turns(deps), "output", None)).__aiter__()
        first = asyncio.ensure_future(it.__anext__())
        told = False
        loop = asyncio.get_running_loop()
        wall = loop.time() + TURN_WALL_S  # the whole reply, however slowly the provider drips it
        try:
            deadline = HANDOFF_FIRST_TOKEN_DEADLINE if self._cold_prompt else FIRST_TOKEN_DEADLINE
            self._cold_prompt = False
            await asyncio.wait({first}, timeout=min(deadline, TURN_WALL_S))
            if not first.done():
                failures.deadlines += 1
                slow, told = self._slow_line(deps)
                if slow:
                    yield slow
            if not first.done():
                await asyncio.wait({first}, timeout=max(wall - loop.time(), 0))
            if not first.done():
                async for line in self._turn_wall(deps, failures, told):
                    yield line
                return
            try:
                chunk = await first
            except StopAsyncIteration:
                return
            except Exception as e:
                failures.streak += 1
                # status and the allow-listed facts from the provider's error; never its text
                facts = getattr(e, "facts", None) or {}
                log.warning("call %s: model call failed before any token (%d in a row): %s status=%s type=%s req_id=%s model=%s",
                            self.session.userdata.call_id, failures.streak, type(e).__name__, getattr(e, "status_code", None),
                            facts.get("type"), facts.get("req_id"), facts.get("model"))
                if (compactor := getattr(deps, "compactor", None)) is not None and compactor.overflowed(e):
                    if retry and (ctx := await compactor.rescue(self, chat_ctx)) is not None:
                        failures.streak -= 1
                        async for chunk in self._model_stream(ctx, tools, model_settings, checks, sampling, retry=False, on_first_token=on_first_token):
                            yield chunk
                    elif not await compactor.give_up():
                        keep_reply(self.session)
                        now = not getattr(deps, "fault_hold", False)
                        start_fault_handoff(deps, self.session, said=now)
                        if now:
                            yield fault_line(deps)
                    return
                if failures.streak >= self.session.conn_options.max_unrecoverable_errors:
                    keep_reply(self.session)
                    now = not getattr(deps, "fault_hold", False)
                    start_fault_handoff(deps, self.session, said=now)  # first: a reply closed after the line still hands over
                    if now:
                        yield fault_line(deps)
                elif not told:
                    yield self._fault_line(deps)
                return
            failures.streak = 0
            yield chunk
            while True:
                try:
                    chunk = await asyncio.wait_for(it.__anext__(), max(wall - loop.time(), 0))
                except StopAsyncIteration:
                    break
                except TimeoutError:
                    async for line in self._turn_wall(deps, failures, True):
                        yield line
                    return
                yield chunk
        finally:
            if not first.done():
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)  # noqa: BLE001 not done, so cancelled here: the cancel is its only outcome
            await it.aclose()

    def stt_node(self, audio, model_settings):
        """A backchannel over the agent's interruptible speech is emptied here, before the library turns it into an interruption."""
        def talking() -> bool:
            sp = self.session.current_speech
            return sp is not None and sp.allow_interruptions and not sp.interrupted and not sp.done()

        def held() -> None:
            try:
                call_id = self.session.userdata.call_id
            except (RuntimeError, ValueError):  # an exception here would end the STT stream
                call_id = ""
            emit_span("turn.backchannel", {}, call_id)

        events = hold_backchannels(Agent.default.stt_node(self, audio, model_settings), talking, held)
        own = getattr(self, "_hooks", {})  # a plain Agent borrowing this node has none
        hooks, closed = own.get("transcribed", ()), own.get("stt_closed", ())
        return _transcribed(events, hooks, closed) if hooks or closed else events

    @turn_hook
    async def on_user_turn_completed(self, turn_ctx, new_message):
        begun = [t for hook in self._hooks.get("turn_start", ()) if (t := hook(new_message)) is not None]
        try:
            await self._screen_turn(turn_ctx, new_message)  # StopResponse: the turn is dropped, no before_turn
            for hook in self._hooks.get("before_turn", ()):
                await hook(turn_ctx, new_message)
        finally:
            for task in (*begun, *self._early):  # done once a hook used it; a dropped turn's search is stopped here
                task.cancel()

    async def _sync_policy(self) -> dict | Exception | None:
        """Before each guard decision: the pinned caller-data policy, as call-state says it stands now. A disable or tightening
        applies to this call at once, a loosening to new calls only, an unreadable record passes nothing (pinned.live_view).
        Returns the record it read for the same turn's verification note, or the read's error so the turn does not wait on
        a second read."""
        if self.pinned is None or self.pinned.policy is None:
            return None
        record = live = None
        try:
            record = await asyncio.wait_for(self.session.userdata.client.get_record(), RECORD_WAIT)
            live = record.get("sensitivity_live", {})
        except Exception as e:
            log.warning("call %s: could not read the live policy: %s", getattr(self.session.userdata, "call_id", "?"), type(e).__name__)
            record = e
        self.slots, self.vocab, self.policy_version = live_view(self.pinned, live)
        return record

    async def _screen_turn(self, turn_ctx, new_message) -> None:
        self._claim, self._early = None, []
        taken = answering = False
        try:  # timings only: a fault here must not stop the flow taking the turn
            self.session.userdata.evidence.turn_ended(new_message, self.id)
        except Exception as e:
            warn_limited("turn hook", e)
        try:
            if (engine := getattr(self.session.userdata, "engine", None)) is not None:
                taken = engine.turn_completed(new_message.text_content)
            if getattr(self.session.userdata, "closing", "") == "asked":
                answering = True
                self.session.userdata.closing = "answered"
                self.session.userdata.client.rating_soon(spoken_rating(new_message.text_content or ""))
        except Exception as e:  # any fault here must not cost the turn
            warn_limited("turn hook", e)
        if taken:  # the screen still reads it, so an injection locks the call
            raw = new_message.text_content or ""
            if (found := screen_at(raw, self.screen_level)).flagged:
                await self.session.userdata.client.guard_flag(found.kind, found.reasons)
            self._record_held(new_message)
            raise StopResponse()
        raw = new_message.text_content or ""
        try:
            call_id = getattr(self.session.userdata, "call_id", None)
        except RuntimeError:
            call_id = None
        noted = self._told_tier()
        self._start_early(raw, new_message)
        record = await self._sync_policy()
        try:
            remember_policy(self.session.userdata, self.screen_level, self.slots, self.vocab, self.policy_version)
        except RuntimeError:  # not running
            pass
        try:
            history = getattr(self.session, "history", None)
        except RuntimeError:  # not running: no session history
            history = None
        relabel_calls(history)  # the last turn's tool calls and read-back no longer carry its identifier, whatever the slots
        relabel_calls(self._chat_ctx)
        screened = time.time()
        flagged = guard_turn(new_message, call_id, self.screen_level, slots=self.slots, vocab=self.vocab,
                             agent_line=agent_line_before(turn_ctx.items, new_message) if self.slots else "", policy_version=self.policy_version)
        try:
            deps = self.session.userdata
        except RuntimeError:
            await self._tell_verification(turn_ctx)
            return
        if (turns := _turns(deps)) is not None:
            turns.stage("guard", screened, time.time(), {"synapse.turn.flagged": flagged})
        if flagged:  # the lock lands in call-state before the model can call a tool
            for task in self._early:
                task.cancel()
            found = screen_at(raw, self.screen_level)
            await deps.client.guard_flag(found.kind, found.reasons)
        await self._offer_connector_tools(deps.call_id, turn_ctx)
        # read again when the shared record may be older than the tier: our own flag, a tier the keypad watcher noted
        # meanwhile, or the connector offer, which yields to the loop
        stale = flagged or self.connector_grants() != () or self._told_tier() != noted
        if not isinstance(record, Exception):  # after a failed read a second one only adds its wait: the turn goes on without the note
            await self._tell_verification(turn_ctx, None if stale else record, in_turn=True)
        if deps.digit_pace is not None:
            deps.digit_pace.turn(not flagged and (new_message.text_content or "") != raw)
        try:
            await gate(deps, new_message.text_content or "", lambda: self.session.say(deps.lines.WAITING_NOTICE),
                       lambda: fault_turn(deps, self.session))
        except StopResponse:
            self._record_held(new_message)
            raise
        if answering and is_feedback(raw) and can_close(deps, self.session):
            say_goodbye(self.session, deps)
            self._record_held(new_message)
            raise StopResponse()

    def _start_early(self, raw: str, new_message) -> None:
        """The screened hooks' work (the knowledge search) starts beside the record read, only on a turn the screen passes
        (in process, before anything leaves) and the gate will not drop; a flag or a dropped turn cancels it."""
        try:
            deps = self.session.userdata
        except RuntimeError:  # not running
            return
        if not self.may_search_early(raw, deps):
            return
        self._early = [t for hook in self._hooks.get("screened", ()) if (t := hook(new_message)) is not None]

    def may_search_early(self, raw: str, deps) -> bool:
        """An active call with no fault, and words the in-process screen passes: work on them may start before the guard."""
        return getattr(deps, "mode", "active") == "active" and getattr(deps, "fault", None) is None and not screen_at(raw, self.screen_level).flagged

    def _record_held(self, new_message) -> None:
        """A dropped turn (StopResponse) is not recorded by the framework: record it here. A collect step's answer in an active
        call goes to the transcript only (record_dropped), as it never reached a model."""
        try:
            deps = self.session.userdata
        except RuntimeError:
            return
        new_message.content = [mask_display(new_message.text_content or "", deps.call_id, vocab=call_vocab(deps))]
        if deps.mode in ("waiting", "passive"):
            keep_held_turn(self, new_message)
        else:
            record_dropped(self.session, new_message)

    def _handback_note(self, turn_ctx, handback) -> bool:
        """A person handed the call back with a closed summary: its fixed note goes into this turn's request and stays in the
        agent's context, once per hand-back; anything off the closed lists is ignored."""
        if not isinstance(handback, dict) or not isinstance(hid := handback.get("id"), str) or (note := handback_note(handback)) is None:
            return False
        if any(i.type == "message" and i.extra.get("handback") == hid for i in self._chat_ctx.items):
            return False
        msg = llm.ChatMessage(role="system", content=[note], extra={"handback": hid})
        turn_ctx.items.append(msg)
        self._chat_ctx.items.append(msg)
        log.info("handback note added")
        return True

    def _told_tier(self) -> str:
        return next((i.extra["tier"] for i in reversed(self._chat_ctx.items) if i.type == "message" and "tier" in i.extra),
                    "unverified")

    async def _tell_verification(self, turn_ctx, record: dict | None = None, in_turn: bool = False) -> str | None:
        """The model cannot see the keypad: when call-state's tier differs from what this context was last told, add one system
        note saying what is true now, to this turn's request and to the agent's context. A failed read is logged and the turn goes on.
        In a caller turn the facts lookups are not waited for: what they bring is in the next turn's request. Returns the tier
        read, None when the read failed."""
        deps = None
        try:
            deps = self.session.userdata
            record = record or await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT)
            tier = record["tier"]
        except Exception as e:  # this hook never stops the turn
            log.warning("call %s: could not read the call record: %s", getattr(deps, "call_id", "?"), type(e).__name__)
            return None
        start_recall(deps, record)
        coach_note(deps, turn_ctx, record.get("coach"))
        self._handback_note(turn_ctx, record.get("handback"))
        if tier != self._told_tier():
            note = llm.ChatMessage(role="system", content=[deps.lines.verification_note(tier), lines.SYSTEM_LINES_NOTE],
                                   extra={"tier": tier})
            turn_ctx.items.append(note)
            self._chat_ctx.items.append(note)
        # the verification note goes into the instructions too; the caller data is added per request in _model_stream, and the
        # tool-reply request in livekit 1.8.11 runs llm_node as well, so it gets the data. The code-only facts stay in the instructions.
        if tier == "unverified" and self.instructions == self._base_instructions:
            return tier
        facts = await self._facts(tier, wait=not in_turn)
        recall = recall_note(record) if record.get("recall") else ""  # the one place recall reaches the model
        self._caller_parts = [facts, recall]
        # code text only goes after CALLER_SECTION: the cached text before it is shared by every call
        text = self._base_instructions + CALLER_SECTION + "\n\n".join(filter(None, (deps.lines.verification_note(tier), self._rules(tier))))
        if self.instructions != text:
            await self.update_instructions(text)
            idx = turn_ctx.index_by_id(INSTRUCTIONS_ID)
            if idx is not None:
                turn_ctx.items[idx] = self._chat_ctx.get_by_id(INSTRUCTIONS_ID)
        return tier

    def _caller_data_now(self, chat_ctx) -> str:
        handoff = next((i.extra["caller_data"] for i in reversed(chat_ctx.items) if i.type == "message" and i.extra.get("caller_data")), "")
        return caller_data_text([handoff, *self._caller_parts])

    def _rules(self, tier: str) -> str:
        """Code constants for the instructions, from the abilities' rules hooks (run after the facts they depend on)."""
        return "\n\n".join(filter(None, [hook(tier) for hook in self._hooks.get("rules", ())]))

    async def _facts(self, tier: str, wait: bool = True) -> str:
        """Data from the services' answers for the caller-data block: untrusted, never put in the instructions."""
        return "\n\n".join(filter(None, [await hook(tier, wait) for hook in self._hooks.get("facts", ())]))

    @staticmethod
    def checking(context: RunContext, source=None, delay: float | None = None):
        """Wrap a slow bank or memory call: if the session stays idle that long, code speaks a fixed filler line (never model
        text, never a promise). `source` replaces the default line sequence; `delay` the idle time before it."""
        deps = context.session.userdata
        if deps.lines is lines.CHAT:
            return contextlib.nullcontext()
        s = pace.settings()
        return context.with_filler(source or lines.filler_source(deps, s.filler_variants, s.filler_delay), delay=s.filler_delay if delay is None else delay,
                                   interval=lines.FILLER_INTERVAL, max_steps=len(lines.FILLER))

    def _claim_turn(self, kind: str) -> bool:
        """False when the other kind holds this turn. Synchronous, so tools running at once cannot both win."""
        if self._claim not in (None, kind):
            return False
        self._claim = kind
        return True

    async def _join(self, deps: CallDeps) -> bool:
        """Commit the handoff in call-state. A refusal gets one fresh request and one more try; "already active" means an earlier try committed."""
        for attempt in range(2):
            try:
                if attempt:
                    # call.handoff is the previous agent's act (policy/agent_identity.py): claim it for this request, then restore
                    refused = (await deps.client.request_handoff(self.label, as_agent=self._previous[0] if self._previous else self.label)).get("refused")
                    if refused == "already active":
                        return True
                    if refused:
                        return False
                if deps.engine is None:
                    await deps.client.mark_joined(self.label)
                else:
                    joined = await deps.client.mark_joined(self.label, flow=True)
                    if joined.get("flow"):
                        try:
                            await deps.engine.observed(joined["flow"])
                        except Exception as e:
                            log.warning("call %s: flow position not taken after join: %s", deps.call_id, type(e).__name__)
                return True
            except Exception as e:
                log.warning("call %s: join as %s failed (try %d): %s", deps.call_id, self.label, attempt + 1, type(e).__name__)
        return False

    async def _after_join(self, deps: CallDeps) -> None:
        if self._edge_line == "BACK_AT_MENU" and not self._turn_unanswered():
            self.session.say(lines.BACK_AT_MENU)  # the one line: it says where the caller is, so no transfer line before it
            return
        line = self.session.say(lines.transfer_line(self.label))
        from synapse.workers.defined_agent import entry_tier
        floor = entry_tier(self.label)
        if self._tier is not None and not tiers.tier_ok(self._tier, "handoff", floor):
            # the caller may have verified since the tier was read: say the line, then read the record again
            await line
            self._tier = await self._tier_now(deps)
            if tiers.tier_ok(self._tier, "handoff", floor):
                await self._tell_verification(llm.ChatContext.empty())
        if self._tier is not None and not tiers.tier_ok(self._tier, "handoff", floor):
            self.session.say(deps.lines.KEYPAD_ENTRY)
        else:
            now = await self._tell_verification(llm.ChatContext.empty())
            if now is not None and not tiers.tier_ok(now, "handoff", floor):
                self.session.say(deps.lines.KEYPAD_ENTRY)  # withdrawn since the allow's record: the read just made says so
            else:
                self.session.generate_reply(instructions=lines.CONTINUE)

    def _turn_unanswered(self) -> bool:
        """The handoff context ends with a caller line nobody answered."""
        spoken = [i for i in self.chat_ctx.items if i.type == "message" and i.role in ("user", "assistant")]
        return bool(spoken) and spoken[-1].role == "user"

    async def _tier_now(self, deps: CallDeps) -> str | None:
        """The tier in call-state's record now; the earlier value when it cannot be read."""
        try:
            return (await asyncio.wait_for(deps.client.get_record(), RECORD_WAIT))["tier"]
        except Exception as e:
            log.warning("call %s: could not re-read the tier: %s", deps.call_id, type(e).__name__)
            return self._tier

    def end_agent_span(self) -> None:
        span, self._agent_span = self._agent_span, None
        if span is not None:
            span.end()

    async def on_exit(self) -> None:
        for hook in self._hooks.get("on_exit", ()):
            await hook()
        self.end_agent_span()
        await super().on_exit()

    async def on_enter(self) -> None:
        for hook in self._hooks.get("on_enter", ()):
            await hook()
        # names only (allow-listed keys); no usage here: the model requests below are the priced generations
        self._agent_span = tracer.start_span(f"invoke_agent {self.label}", attributes={
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": self.label,
            **({"gen_ai.agent.version": self.pinned.version} if getattr(getattr(self, "pinned", None), "version", None) else {})})
        deps: CallDeps = self.session.userdata
        self._pace_session(self.session)
        from synapse.workers import connector_tools
        self._connectors = connector_tools.runtime(deps.call_id, deps.client)
        await self._offer_connector_tools(deps.call_id)
        if not self._rejoin:
            self._goal_note()
        if deps.channel == "chat" and lines.CHAT.PROMPT_NOTE not in self._base_instructions:
            self._base_instructions += "\n\n" + lines.CHAT.PROMPT_NOTE
            await self.update_instructions(self._base_instructions)
        deps.evidence.prefix_sha = voice_prefix_sha(self._base_instructions, [t.id for t in self.tools])
        for c in (deps.client, deps.memory, deps.knowledge):
            if c is not None:
                c.set_agent(self.label)
        if deps.client is not None and hasattr(deps.client, "set_model"):
            deps.client.set_model(getattr(self.model(), "model", None))
        if job := get_job_context(required=False):
            job.proc.userdata["synapse_agent"] = self.label
        if self._resumed:
            try:
                self.session.say(lines.RESUME_LINE)
                await self._tell_verification(llm.ChatContext.empty())
                self.session.generate_reply(instructions=lines.RESUME_CONTINUE)
            except Exception as e:
                log.warning("call %s: resume of %s failed: %s", deps.call_id, self.label, type(e).__name__)
                self.session.say(lines.ENTRY_FAILED)
            return
        if self._rejoin:
            self.session.say(lines.TRANSFER_DID_NOT_HAPPEN)
            return
        if not self._by_handoff:
            if self._step is not None and deps.engine is not None:
                await deps.engine.agent_entered(self)
            elif deps.channel != "chat":
                self.session.say(lines.GREETING)
            else:
                await unsaid_greeting(self)
            return
        if await self._join(deps):
            try:
                await self._after_join(deps)
            except Exception as e:
                log.warning("call %s: entry of %s failed: %s", deps.call_id, self.label, type(e).__name__)
                try:
                    self.session.say(lines.ENTRY_FAILED)
                except Exception as e2:
                    log.warning("call %s: entry fallback line failed: %s", deps.call_id, type(e2).__name__)
            return
        label, ctx = self._previous
        try:
            step = deps.engine.agent_step() if deps.engine is not None else None
            self.session.update_agent(resolve(label)(chat_ctx=ctx, rejoin=True, humans=self._humans, **({"step": step} if step else {})))
        except Exception as e:  # the previous agent was retired or failed its checks mid-call: a person takes over
            log.warning("call %s: rejoin of %s failed: %s", deps.call_id, label, type(e).__name__)
            start_fault_handoff(deps, self.session)

    async def _no_edge(self, deps: CallDeps, target: str) -> tuple[list[str] | None, str | None]:
        """With no flow engine, call-state's own position says whether the step has a handoff edge to `target`. Only an agent step
        that lacks it answers, with the step's handoff names; anything else is None. Advisory, never a gate: call-state refuses
        every handoff its own step does not list. Second: the line id the step puts on that edge, if any."""
        try:
            pos = await deps.client.get_flow()
        except Exception as e:
            log.warning("call %s: flow position unreadable before a handoff: %s", getattr(deps, "call_id", "?"), type(e).__name__)
            return None, None
        body = pos.get("body") or {}
        handoffs = body.get("handoffs", (target,))
        edge = (body.get("lines") or {}).get(f"handoff_{target}") if pos.get("type") == "agent" else None
        return (list(handoffs) if pos.get("type") == "agent" and target not in handoffs else None), edge

    def _verify_hint(self, target: str) -> str:
        """The tool text for a transfer the caller's tier does not allow yet: the way to verify this agent has."""
        if "verify_caller" in {t.id for t in self.tools}:
            return lines.verify_first(target)
        if self._step is None or "handoff_front_door" in self._step.on:
            return lines.verify_via_front_door()
        return lines.verify_unavailable()

    async def _verify_before(self, deps: CallDeps, target: str, record: asyncio.Future) -> bool:
        """True for the first transfer to a team the caller's tier does not reach yet: the model is told how to verify
        and call-state's hand-off is not asked. A repeat to the same team and an unreadable record go to call-state, which
        refuses and records it. The team's floor is the pin's. `record`: the transfer's own record read, shared."""
        from synapse.workers.defined_agent import entry_tier
        if target in self._verify_told:
            return False
        try:
            floor = entry_tier(target)
        except KeyError:  # not a team this call knows: call-state refuses it
            return False
        try:
            tier = (await asyncio.wait_for(asyncio.shield(record), RECORD_WAIT))["tier"]  # shield: a late read still serves the hand-off
        except Exception as e:
            log.warning("call %s: could not read the tier before a transfer: %s", deps.call_id, type(e).__name__)
            return False
        if tiers.tier_ok(tier, "handoff", floor):
            return False
        self._verify_told.add(target)
        deps.client.refused_soon("verify_first")
        log.info("call %s: transfer to %s needs verification first; told the model, call-state not asked", deps.call_id, target)
        return True

    @function_tool
    @timed_tool
    async def transfer(self, context: RunContext[CallDeps], target: str, reason: str = "") -> str | Agent:
        """Hand the caller to another team: a team name from your Tools section, or front_door for the main menu.

        A team name is internal: never say it to the caller. Do not say you will transfer them before this tool answers, as it
        can be refused. The system tells the caller when the transfer happens.

        Args:
            target: the team name, for example lost_card
            reason: one of caller_asked (the caller named the team), caller_need (their request is that team's job), out_of_scope (it is not your job), task_done (your task is finished)
        """
        # a plain string, closed here: an enum with a default is a nullable enum, which strict tool schemas refuse
        why = reason if reason in ROUTE_REASONS else "other" if reason else "none"
        from synapse.workers import defined_agent, handoff_presearch
        known = defined_agent.known(target)

        def route(outcome: str, code: str) -> None:
            """One worker audit row per decision; the target only when it is a known agent, never the model's text."""
            audit_rows(context.userdata.call_id, target if known else "", [(f"route.{why}", outcome, code)])
        if target == self.label or not known or (self._step is not None and f"handoff_{target}" not in self._step.on):
            route("refused", "route_not_in_step" if known else "route_unknown_target")
            return NO_SUCH_AGENT if self._step is None else no_such_agent(e.removeprefix("handoff_") for e in self._step.on if e.startswith("handoff_"))
        if self._claim == "transfer":
            route("refused", "route_busy")
            raise StopResponse()
        if not self._claim_turn("transfer"):
            route("refused", "route_finish_first")
            context.session.say(lines.FINISH_FIRST)
            raise StopResponse()
        if not provider_ok(context.userdata.provider_report, target):
            route("refused", "route_provider_down")
            context.session.say(lines.TRANSFER_NOT_POSSIBLE)
            raise StopResponse()
        client, line = context.userdata.client, lines.TRANSFER_DID_NOT_HAPPEN
        edge = self._step.lines.get(f"handoff_{target}") if self._step is not None else None
        if self._step is None:  # after the claim: the await must not let a bank request in first
            here, edge = await self._no_edge(context.userdata, target)
            if here is not None:
                self._claim = None
                route("refused", "route_no_edge")
                return no_such_agent(here)
        # the record first: a handoff it cannot carry is refused before call-state counts a hop or holds a pending handoff.
        # One read for the tier check and the fields, running while the speech plays; its fields are always present in
        # call-state's record (CallMemory)
        record = asyncio.create_task(client.get_record())
        try:
            if await self._verify_before(context.userdata, target, record):
                record.cancel()
                self._claim = None
                route("refused", "route_verify_first")
                return self._verify_hint(target)
            # the target joins only after this speech has played: call-state's join window starts at the request, so ask after it
            await asyncio.wait_for(context.wait_for_playout(), PLAYOUT_WAIT)
        except asyncio.CancelledError:
            record.cancel()
            raise
        except Exception as e:  # a failed or late wait never drops the transfer
            log.warning("call %s: wait for speech before handoff to %s: %s", context.userdata.call_id, target, type(e).__name__)
        try:
            gaps = handoff_gaps(await record)
            r = {} if gaps else await client.request_handoff(target, why if why != "none" else None)
            if not gaps and "refused" not in r:  # the record at the allow; a call-state from before it carried one is read again
                gaps = handoff_gaps(raw := r.get("record") or await client.get_record())
            if "refused" in r:
                if r["refused"].startswith("tier too low"):
                    self._claim = None
                    route("refused", "route_verify_first")
                    return self._verify_hint(target)
                if r["refused"] == "not in this step" and self._step is not None:
                    # this agent's step has the edge and call-state's position has not: the two disagree, so a person
                    route("error", "route_refused")
                    start_fault_handoff(context.userdata, context.session)
                    line = None
                else:
                    route("refused", "route_refused")
                    line = lines.refusal_line(r["refused"])
            elif gaps:  # a required field is never defaulted: a person instead
                log.warning("call %s: handoff to %s refused, the record lacks %s", context.userdata.call_id, target, ",".join(gaps))
                route("error", "route_record_invalid")
                if await hand_to_person(context.userdata, context.session, "cannot_help", trigger="ai_flag"):
                    line = None  # call-state's lines were said; nobody coming: the caller hears the transfer did not happen
            else:
                record = {**CallMemory().model_dump(), **raw}  # only the optional fields (summary, recall) take defaults
                if not context.speech_handle.interrupted:
                    ctx = handoff_context(scrub_ctx(context.session.history, False), record, handoff_reason(self.label, target), target, notes=context.userdata.lines)
                    engine = getattr(context.userdata, "engine", None)
                    step = engine.agent_step(self._step.on[f"handoff_{target}"]) if engine and self._step else None
                    route("success", "route_handed")
                    await handoff_presearch.begin(context.userdata, context.session, target)  # after the allow: the ground time overlaps the join
                    return resolve(target)(chat_ctx=ctx, by_handoff=True, previous=(self.label, self.chat_ctx.copy()),
                                           tier=record["tier"], humans=self._humans, edge_line=edge, **({"step": step} if step else {}))
                route("error", "route_interrupted")
        except Exception as e:
            log.warning("call %s: handoff to %s failed: %s", context.userdata.call_id, target, type(e).__name__)
            route("error", "route_failed")
        if line:
            context.session.say(line)
        raise StopResponse()

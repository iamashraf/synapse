"""The one agent worker: one voice session per call, in which the front door and the specialists hand off to each other."""
import asyncio
import functools
import logging
import os
import sys
import threading
import time
from collections.abc import Mapping
from contextlib import AsyncExitStack, suppress
from functools import partial
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

from livekit import rtc
from livekit.agents import (AgentServer, AgentSession, APIConnectOptions, CloseReason, JobContext, SessionConnectOptions,
                            TurnHandlingOptions, cli, inference, room_io)

from synapse.errlog import task_failed
from synapse import otel, usage
from synapse.entry_agent import FRONT_DOOR
from synapse.guard import cue_state, names_cue, unquote
from synapse.envcfg import env_setting
from synapse.callstate.store import END_REASONS
from synapse.providers.factory import make_livekit_llm, voice_prefix_sha
from synapse.providers.secrets import check_secret_env, secret_from_env
from synapse.usage import log_usage_summary
from synapse.tls.clients import openai_client
from synapse.tracing import emit_span, make_provider
from synapse.workers import defined_agent, fixed_audio, lines, pace
from synapse.workers.away import watch_away
from synapse.workers.base import FIRST_TOKEN_DEADLINE, HANDOFF_FIRST_TOKEN_DEADLINE, RECORD_WAIT, CallDeps, expect_input, resolve, settle_expect
from synapse.workers.chat_inbound import ChatReader
from synapse.workers.closing import person_has_call
from synapse.workers.chat_verify import chat_verify_gate
from synapse.workers.common import (CallStateClient, relabel_text, MemoryClient, TurnEvidence, adopt_call_trace, audit_rows, flush_job,
                                    channel_of, log_turn_metrics, once, parse_channel, parse_job_meta, prewarm, report_caller_joined,
                                    report_closed, retry_first_report, save_call_memory, turn_timings, vad_min_silence, watch_finals)
from synapse.workers.faults import (DependencyHealth, default_probes, install_fault_handlers, load_fixed_audio,
                                    tts_down_wav)
from synapse.workers.flow_engine import engine_name, make_engine
from synapse.workers.flow_steps import Holding, StepRealiser
from synapse.livekit_grants import AGENT_PREFIX, staff_id_of
from synapse.workers.human import (StaffOnCall, end_call_no_colleague, escalate_without_session, fault_again, hear_person, person_may_come,
                                   relay_staff_media, release_faults, staff_audio_identity, start_fault_handoff)
from synapse.workers.knowledge import KnowledgeClient
from synapse.workers.live_transcript import CallerInterim, PartialPoster, install as install_live
from synapse.workers.mcp_tools import close_call
from synapse.workers.providers_wiring import agent_models, check_providers, pinned_by, reachable, serve_agents
from synapse.workers.compaction import Compactor
from synapse.workers.handoff import RollingSummary
from synapse.workers.resume import Checkpointer, ResumeFailed, fetch_record, full_transcript, owns_call, resumed_agent
from synapse.workers.waiting import DirectivePump, on_pump_done, person_held, set_mode

log = logging.getLogger(__name__)

TRANSCRIPT_QUEUE = 100  # past this a line is dropped (logged), never waited for


class QueuedLine(NamedTuple):
    """One transcript line waiting to be posted, with what was fixed when it was queued."""
    who: str
    text: str
    origin: str
    grounding: dict | None = None
    timings: dict | None = None
    cut: bool = False  # the library's `interrupted`: the reply was cut off
    seg: str | None = None  # the live segment this line ends: call-state drops its partial in the same write
    cue: bool = False  # a cut reply whose generated text named a secret: call-state opens its cue window from this flag
    person: str | None = None  # a person line: the staff user whose voice it is, from their track's identity
TRANSCRIPT_CHARS = 2000  # call-state masks the whole line first, so a number is never split by a cut here

CALLER_JOIN_TIMEOUT = env_setting("CALLER_JOIN_TIMEOUT", "60", float, 10, 600)  # seconds a dispatched call waits for its caller
# The three budgets plus the 2 s trace flush must fit the SDK's 10 s job shutdown.
CLOSED_BUDGET = 2.0
DELETE_BUDGET = 1.0
SAVE_BUDGET = 5.0
ANSWER_BUDGET = 5.0  # the last answer record: two tries of 2 s
LINES_BUDGET = 1.0  # the transcript tail still queued when the call ends


# The framework owns retries (the vendor client's are off, so they do not multiply).
# A local model can need more: LLM_ATTEMPT_TIMEOUT (seconds), with base.FIRST_TOKEN_DEADLINE kept under it.
LLM_CONN = APIConnectOptions(max_retry=1, retry_interval=1.0, timeout=env_setting("LLM_ATTEMPT_TIMEOUT", "8", float, 1, 60))
if max(FIRST_TOKEN_DEADLINE, HANDOFF_FIRST_TOKEN_DEADLINE) >= LLM_CONN.timeout:  # else the attempt ends before the trouble line is due
    raise ValueError("FIRST_TOKEN_DEADLINE and HANDOFF_FIRST_TOKEN_DEADLINE must be below LLM_ATTEMPT_TIMEOUT")
# The SDK client does not retry, so these are the only retries.
SPEECH_CONN = APIConnectOptions(max_retry=1, retry_interval=1.0, timeout=3.0)

# record=False: a recording uploads audio, transcript and traces to LiveKit Cloud. session_host=False: otherwise any participant can drive the session.
SESSION_START = {"record": False, "session_host": False}


AEC_WARMUP = 0.5


def humans_enabled(env: Mapping[str, str]) -> bool:
    """Callers may ask for a person (the request_human tool and the directive pump). Off unless ESCALATION_HUMANS=1."""
    return env.get("ESCALATION_HUMANS") == "1"


TRANSFER_WAIT = 10.0


def fixed_line_say(session, staff=None, wait: float = TRANSFER_WAIT):
    """The pump's voice: session.say, awaited, so it queues behind a line in progress. A failed say is logged, never raised.
    With `staff` (a StaffOnCall), nothing is said while a staff voice is on the call. `wait_staff` (the transfer line) waits up
    to `wait` seconds for them to leave, then speaks anyway: the customer must hear it."""
    async def say(text: str, wait_staff: bool = False) -> None:
        if staff is not None and staff.live:
            if not wait_staff:
                return
            await staff.wait_left(wait)
        try:
            handle = session.say(text)
            if staff is not None:
                staff.track(handle)
            await handle
        except Exception as e:
            log.warning("could not speak a directive line: %s", type(e).__name__)
    return say


def turn_handling() -> TurnHandlingOptions:
    """SPEECH_ENDPOINT* change the delays and opt in to the library's dynamic mode; unset, the dict is exactly the fixed 0.3 / 2.5."""
    s = pace.settings()
    return TurnHandlingOptions(
        turn_detection=inference.TurnDetector(version="v1-mini"),
        endpointing={**({"mode": "dynamic"} if s.endpointing == "dynamic" else {}),
                     "min_delay": s.endpoint_min, "max_delay": s.endpoint_max},
        # off: an early reply sends the raw transcript to the model before guard_turn masks it
        preemptive_generation={"enabled": False},
        interruption={"enabled": True, "mode": "vad", "min_duration": 0.25},
    )


def room_options(call_id: str, channel: str = "voice") -> room_io.RoomOptions:
    """The only input is the audio of the caller whose token POST /calls made: no room text input (chat text arrives through
    the inbound-chat reader), no video, no other kind of participant, no pre-connect audio buffer. Chat calls get audio
    input and output too, but entrypoint starts them disabled. No room text output: the default streams raw, unmasked STT
    and agent text to every subscriber in the room. Only a voice-only call closes when its caller leaves the room: a caller
    with a chat goes on typing (call-state ends an abandoned chat)."""
    return room_io.RoomOptions(
        text_input=False, text_output=False,
        audio_input=room_io.AudioInputOptions(pre_connect_audio=False), video_input=False,
        participant_identity=f"caller-{call_id}", participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD],
        close_on_disconnect=channel == "voice")


def stay_when_caller_leaves(session) -> None:
    """A voice call that added a chat goes on when its caller leaves the room for the chat page."""
    # shortcut: RoomIO has no public setter and start() hands it a copy of the options, so this sets RoomIO's own copy, which
    # it reads on each disconnect; test_session_options checks it on the real SDK, re-check on an SDK upgrade
    session.room_io._options.close_on_disconnect = False


def switch_to_voice(session, deps: CallDeps, raw) -> None:
    """Room metadata set by call-state's voice leg (a client cannot write it): only chat -> chat+voice is honoured, once.
    A bank action still needs a fresh classified yes to its own read-back: nothing here touches that."""
    if deps.channel != "chat" or channel_of(raw) != "chat+voice":
        return
    deps.channel = "chat+voice"
    deps.lines = lines.for_channel(deps.channel)
    gate, deps.chat_gate = deps.chat_gate, None
    if gate is not None:
        gate.stop()
    agent = getattr(session, "current_agent", None)  # the written-chat note leaves its prompt at the next turn's rebuild
    if (base := getattr(agent, "_base_instructions", None)) is not None:
        agent._base_instructions = base.replace("\n\n" + lines.CHAT.PROMPT_NOTE, "")
        deps.evidence.prefix_sha = voice_prefix_sha(agent._base_instructions, [t.id for t in agent.tools])
    session.input.set_audio_enabled(True)
    session.output.set_audio_enabled(True)


# The only hosts the worker may send its API key and signed tokens to. Comma-separated names.
LIVEKIT_HOSTS_SETTING = "WORKER_LIVEKIT_HOSTS"
LIVEKIT_HOSTS_DEFAULT = "localhost,127.0.0.1,::1,livekit"


def _livekit_url(argv: list[str], env: Mapping[str, str]) -> str:
    """The URL the worker will use: `--url` wins over LIVEKIT_URL."""
    for i, a in enumerate(argv[1:], 1):
        if a == "--url":
            return argv[i + 1] if i + 1 < len(argv) else ""
        if a.startswith("--url="):
            return a[len("--url="):]
    return env.get("LIVEKIT_URL", "")


def refuse_dev_mode(argv: list[str], env: Mapping[str, str]) -> None:
    """Exit at start-up on every route that makes the SDK use LiveKit Cloud or reach a host that is not ours: dev mode,
    `connect`, `download-files`, LIVEKIT_REMOTE_EOT_URL (even empty), LIVEKIT_OBSERVABILITY_URL, and a LiveKit URL whose
    host is not in WORKER_LIVEKIT_HOSTS. The host name is compared as written, not resolved."""
    if {"dev", "console", "--dev"} & set(argv[1:]) or env.get("LIVEKIT_DEV_MODE"):
        raise SystemExit("the agent worker never runs in dev mode: it would use LiveKit Cloud turn detection")
    if {"connect", "download-files"} & set(argv[1:]):
        raise SystemExit("the agent worker never runs `connect` or `download-files`: each reaches a host that is not "
                         "the local stack (LiveKit Cloud or any remote host: a room by URL, the internet)")
    if "LIVEKIT_REMOTE_EOT_URL" in env:
        raise SystemExit("LIVEKIT_REMOTE_EOT_URL must not be set: it would use LiveKit Cloud turn detection")
    if env.get("LIVEKIT_OBSERVABILITY_URL"):
        raise SystemExit("the agent worker must not use LiveKit Cloud: LIVEKIT_OBSERVABILITY_URL is set")
    url = _livekit_url(argv, env)
    host = (urlparse(url).hostname or "").lower() if url else ""
    allowed = {h.strip().lower() for h in env.get(LIVEKIT_HOSTS_SETTING, LIVEKIT_HOSTS_DEFAULT).split(",") if h.strip()}
    if url and host not in allowed:
        raise SystemExit(f"the agent worker must not use LiveKit Cloud or a remote host: its LiveKit URL has host {host!r}, "
                         f"which is not in {LIVEKIT_HOSTS_SETTING} ({', '.join(sorted(allowed))})")


STT_MODEL_DEFAULT = "mlx-community/whisper-large-v3-turbo-asr-fp16"


def stt_model() -> str:
    """STT_MODEL, or the default. Only the shape is checked, not that the model exists."""
    model = os.environ.get("STT_MODEL", STT_MODEL_DEFAULT)
    if not model or len(model) > 300 or any(c.isspace() or not c.isprintable() for c in model):
        raise ValueError("STT_MODEL must be 1 to 300 characters with no whitespace or control characters")
    return model


def speech_to_text(vad=None):
    """The call's local speech-to-text (STT_URL). The session and a person's voice each get their own instance, so the
    person's speech never counts in the caller's turn metrics. With `vad` and SPEECH_EARLY_STT=1 the utterance is sent
    before the VAD's end of speech (early_stt)."""
    from livekit.plugins import openai
    stt = openai.STT(base_url=os.environ["STT_URL"], api_key="local", model=stt_model(),
                     client=openai_client(os.environ["STT_URL"], server_name=os.environ.get("STT_SERVER_NAME") or None))
    if vad is None or os.environ.get("SPEECH_EARLY_STT") != "1":
        return stt
    from synapse.workers.early_stt import EarlyStart
    return EarlyStart(stt=stt, vad=vad)


def build_session(vad, deps: CallDeps) -> AgentSession[CallDeps]:
    from livekit.agents import tts as tts_lib

    @functools.cache
    def speech(speed: float):
        # shortcut: fixed lines are pre-rendered at normal speed only, so another speed synthesises them live
        tts = fixed_audio.cached_tts(fixed_audio.call_voice(getattr(deps, "call_id", "")), speed, base_url=os.environ["TTS_URL"], api_key="local")
        if fixed_audio.stream_settings()[1] or fixed_audio.first_chunk_chars():
            tts = tts_lib.StreamAdapter(tts=tts, sentence_tokenizer=fixed_audio.sentence_tokenizer())
        if speed != fixed_audio.SPEED:
            deps.evidence.listen(tts)  # the session's own is attached by the entrypoint
        return tts

    serve_agents(llm=agent_models(deps), tts=lambda speed: None if speed == fixed_audio.SPEED else speech(speed))
    model = make_livekit_llm("voice", pinned=pinned_by(deps))
    return AgentSession(
        vad=vad,
        stt=speech_to_text(vad),
        llm=model if getattr(deps, "engine", None) is None else deps.engine.llm(model),  # with a flow: only the step's tools
        tts=speech(fixed_audio.SPEED),
        turn_handling=turn_handling(),
        aec_warmup_duration=AEC_WARMUP,
        user_away_timeout=pace.settings().away_timeout,
        conn_options=SessionConnectOptions(llm_conn_options=LLM_CONN, stt_conn_options=SPEECH_CONN, tts_conn_options=SPEECH_CONN),
        userdata=deps,
    )


# The server's load: 1.0 while speech input or output is down, so no new call lands on a worker that cannot speak or hear.
dependency_health = DependencyHealth(default_probes(), cgroup=Path("/sys/fs/cgroup"))

_frames: dict[str, list] = {}


def fixed_frames(voice: str = fixed_audio.VOICE["voice"]):
    if voice not in _frames:
        path = tts_down_wav(voice)
        try:
            _frames[voice] = load_fixed_audio(path)
        except (FileNotFoundError, ValueError) as e:  # a worker that cannot say it must not take calls
            raise SystemExit(f"cannot load the recorded line {path.name}: {type(e).__name__}") from None
    return _frames[voice]


PROCESS_INIT_TIMEOUT = env_setting("WORKER_INIT_TIMEOUT", "120", float, 10, 600)  # seconds a job process may take to start

server = AgentServer(host=os.environ.get("WORKER_HOST", "127.0.0.1"), port=env_setting("WORKER_PORT", "8821", int, 1, 65535),
                     num_idle_processes=1, initialize_process_timeout=PROCESS_INIT_TIMEOUT, setup_fnc=prewarm, load_threshold=0.7, load_fnc=dependency_health.load,
                     drain_timeout=env_setting("DRAIN_TIMEOUT", "3600", int, 1))


@server.rtc_session(agent_name="agent")
async def entrypoint(ctx: JobContext):
    refuse_dev_mode(sys.argv, os.environ)
    meta = parse_job_meta(ctx)
    call_id, token = meta.call_id, meta.worker_token
    usage.bind_scope(call_id=call_id)  # every model request of this job carries the call id
    channel = parse_channel(ctx)
    adopt_call_trace(ctx)
    evidence = TurnEvidence()
    client = CallStateClient(call_id, token, agent=FRONT_DOOR, evidence=evidence)
    memory = MemoryClient(call_id, token, agent=FRONT_DOOR, evidence=evidence, caller_sid=lambda: client.caller_sid)
    knowledge = KnowledgeClient(call_id, token, agent=FRONT_DOOR,
                                caller_sid=lambda: client.caller_sid)
    client.origin = "chat" if channel == "chat" else "voice"
    deps = CallDeps(call_id, client, memory, evidence=evidence, knowledge=knowledge,
                    provider_report=ctx.proc.userdata.get("providers"), channel=channel, sampling=ctx.proc.userdata.get("sampling", False),
                    embedder=ctx.proc.userdata.get("embedder"))
    deps.publish_expect = lambda kind: ctx.room.local_participant.set_attributes({"synapse.expect": kind})
    deps.fault_hold = True  # until the pump runs: a fault meanwhile is handed over then
    fenced = False

    def leave(service: str = "") -> None:  # a 403 "bad token": a newer worker owns the call, so say nothing and go
        nonlocal fenced
        if not fenced:
            fenced = True
            log.warning("call %s: token replaced (%s); leaving", call_id, service)
            ctx.shutdown("token replaced")
    client.on_fenced = memory.on_fenced = leave
    failures = deps.failures
    lost = relieved = False
    told_lost = False
    session = None
    live_sink = None
    save = None
    summary = None
    background: set[asyncio.Task] = set()

    async def bounded(what: str, budget: float, start) -> None:
        try:
            await asyncio.wait_for(start(), budget)
        except TimeoutError as e:
            log.warning("call %s: %s cut short: %s", call_id, what, type(e).__name__)

    # Each shutdown step runs even when an earlier one raised, and each is bounded.
    async def flush_answer() -> None:
        try:
            agent = session.current_agent
        except (AttributeError, RuntimeError):
            return
        if grounding := getattr(agent, "grounding", None):
            await grounding.flush_answer()

    def end_agent_span() -> None:
        with suppress(AttributeError, RuntimeError):
            session.current_agent.end_agent_span()

    async def close_out() -> None:
        """The closed report carries why (store.END_REASONS). When the assistant ended the call and call-state never heard it,
        the worker deletes the room itself. A job that made way for a new assistant (relieve) reports nothing."""
        if relieved:
            return
        try:
            told = await asyncio.wait_for(report_closed(client, deps.end_reason or "closed"), CLOSED_BUDGET)
        except TimeoutError:
            log.warning("call %s: closed report cut short: TimeoutError", call_id)
            told = False
        if not told and END_REASONS.get(deps.end_reason) == "agent" and not person_has_call(deps):
            await bounded("room delete", DELETE_BUDGET, ctx.delete_room)

    async def close_live() -> None:
        if live_sink is not None:
            await bounded("live transcript", 0.2, live_sink.aclose)

    async def finish():
        deps.ended.set()
        adopt_call_trace(ctx)
        await expect_input(deps, "")
        await bounded("last lines", LINES_BUDGET, transcript.join)  # before the poster is cancelled below
        async with AsyncExitStack() as after:  # runs last-pushed first
            after.push_async_callback(close_live)  # runs last: never ahead of the closed report
            after.push_async_callback(flush_job, ctx)
            after.callback(end_agent_span)  # before the flush: on_exit may not run when the session closes
            after.callback(partial(log_usage_summary, service="agent"), evidence.ledger, call_id, None, log)
            after.push_async_callback(knowledge.aclose)
            after.push_async_callback(close_call, call_id)
            after.push_async_callback(bounded, "answer record", ANSWER_BUDGET, flush_answer)
            after.push_async_callback(memory.aclose)
            after.push_async_callback(client.aclose)
            if deps.engine is not None:
                after.push_async_callback(deps.engine.aclose)
            if save:
                after.push_async_callback(bounded, "memory save", SAVE_BUDGET, save)
            after.push_async_callback(close_out)
            for t in background:
                t.cancel()

    ctx.add_shutdown_callback(finish)

    # One queue and one task keep the posted lines in order; the call never waits for it.
    transcript: asyncio.Queue[QueuedLine] = asyncio.Queue(TRANSCRIPT_QUEUE)

    async def post_transcript() -> None:
        while True:
            line = await transcript.get()
            try:
                await client.transcript(line.who, line.text, origin=line.origin, grounding=line.grounding, timings=line.timings,
                                        seg=line.seg, truncated=line.cut, cue=line.cue, person=line.person)
            except Exception as e:
                log.warning("call %s: transcript post failed: %s", call_id, type(e).__name__)
            transcript.task_done()

    # Nothing is spoken and no model is called until the caller is in the room; a chat call has no room token, so it only connects.
    caller = None
    try:
        if channel == "chat":
            await ctx.connect()
        else:
            caller = await asyncio.wait_for(ctx.wait_for_participant(identity=f"caller-{call_id}"), CALLER_JOIN_TIMEOUT)
    except Exception as e:
        log.warning("caller never joined call %s (%s)", call_id, type(e).__name__)
        ctx.shutdown("caller never joined")
        return

    def report(sid):
        if client.caller_sid is not None and summary is not None:
            summary.restart()
        client.caller_sid = sid  # set before the report, so later requests carry it
        task = asyncio.create_task(report_caller_joined(client, sid))
        background.add(task)
        task.add_done_callback(background.discard)
        return task

    reported = caller is None or await report(caller.sid)
    # The fence, before anything is said: a worker whose token was replaced or whose call has ended leaves without a word.
    if not await owns_call(client):
        log.warning("call %s: this worker does not own the call; leaving", call_id)
        ctx.shutdown("not the call's agent")
        return
    if not reported:
        retry = asyncio.create_task(retry_first_report(client, lambda: start_fault_handoff(deps, session)))
        background.add(retry)
        retry.add_done_callback(background.discard)
        retry.add_done_callback(task_failed("first report retry"))

    @ctx.room.on("participant_connected")
    def joined(p):
        if p.identity == f"caller-{call_id}" and p.sid != client.caller_sid:
            report(p.sid)
    ctx.room.on("disconnected", lambda *_: deps.ended.set())
    if caller is None:  # the caller was already in the room: no event comes for it
        for p in list(ctx.room.remote_participants.values()):
            joined(p)

    humans = humans_enabled(os.environ)
    record = None  # the call's record, read before anything else asks call-state for more than reads
    try:
        record = await (fetch_record(client) if meta.resume else asyncio.wait_for(client.get_record(), RECORD_WAIT))
        if record["active"]:  # call-state refuses a claim that is not the active agent (agent_identity)
            for c in (client, memory, knowledge):
                c.set_agent(record["active"])
    except Exception as e:
        log.warning("call %s: could not %s: %s", call_id, "resume" if meta.resume else "read the active agent", type(e).__name__)
        record = None
    has_flow = await _has_flow(client)
    if has_flow:
        deps.engine = make_engine(os.environ.get("FLOW_ENGINE"), client=client, realiser=StepRealiser(client, humans=humans))
        try:
            await deps.engine.start()
        except Exception as e:
            log.warning("call %s: flow engine did not start, continuing without it: %s", call_id, type(e).__name__)
            await deps.engine.aclose()
            deps.engine = None
        else:
            ctx.proc.userdata["synapse_flow_engine"] = deps.engine.name
            audit_rows(call_id, "", [("flow.engine", "success", f"engine_{deps.engine.name}")])

    kw = {"humans": True} if humans else {}
    first = deps.engine.first_agent if deps.engine is not None else None  # None: no agent to start with, so a person
    consumed = 0  # last acked chat inbound id
    directive_after = 0  # the newest directive a worker took; the pump starts after it
    before = None  # a task: what the call said before the line dropped
    prior = ""  # the record's summary
    if meta.resume and record is None:  # logged above
        first = ResumeFailed()
    elif meta.resume:
        try:
            client.seed_seq(record)
            directive_after = int(record.get("directive_after") or 0)
            prior = record.get("summary") or ""
            first = resumed_agent(record, **({"notes": deps.lines} if deps.channel == "chat" else {}), **kw)
            consumed = int(record.get("chat_consumed") or 0)
            before = asyncio.ensure_future(full_transcript(memory, "", True))
            t = asyncio.create_task(_set_attribute(ctx, record["active"]))
            background.add(t)
            t.add_done_callback(background.discard)
        except Exception as e:
            log.warning("call %s: could not resume: %s", call_id, type(e).__name__)
            first = ResumeFailed()
    elif record is not None:
        try:
            client.seed_seq(record)
            active, consumed = record["active"], int(record.get("chat_consumed") or 0)
            directive_after = int(record.get("directive_after") or 0)
            prior = record.get("summary") or ""
            if first is None and has_flow and active:  # a flow whose engine did not start: its first agent from the record
                first = resolve(active)(**kw)
        except Exception as e:
            log.warning("call %s: could not read the active agent: %s", call_id, type(e).__name__)

    session = build_session(ctx.proc.userdata["vad"], deps)
    deps.digit_pace = pace.DigitPace(session, pace.settings())
    if deps.engine is not None:
        deps.engine.session = session
    poster = asyncio.create_task(post_transcript())
    background.add(poster)
    partials = PartialPoster(client, token)
    t = asyncio.create_task(partials.run())
    background.add(t)
    t.add_done_callback(background.discard)
    interim = CallerInterim(partials, deps, call_id)
    evidence.attach(session)
    checkpointer = Checkpointer(client, memory, session, before)
    summary = RollingSummary(session, client, evidence.ledger, background, prior=prior)
    deps.compactor = Compactor(session, summary, evidence.ledger, background)

    async def save_all():
        extra = {"prefix": await before} if before else {}
        await save_call_memory(session, memory, ledger=evidence.ledger, **extra)
    # save once: the session close starts it and shutdown waits for that same save
    save = once(save_all)

    async def hang_up() -> None:
        await bounded("last lines", CLOSED_BUDGET, transcript.join)
        ctx.shutdown("agent ended")

    def post_line(text: str) -> None:
        try:
            transcript.put_nowait(QueuedLine("agent", text, "chat"))
        except asyncio.QueueFull:
            log.warning("call %s: transcript line dropped, the queue is full", call_id)

    def mark_lost() -> None:
        nonlocal lost
        lost = True
        if channel == "chat":
            deps.lost_chat_line = post_line

    def relieve() -> None:
        """The session closed while a person had the call, or one may still come. Once neither holds, this job leaves the room
        without ending the call: the watcher redispatches an agent that resumes from the record. A chat is the exception: its
        caller reads the honest line and the call ends as no_colleague."""
        nonlocal relieved, told_lost
        if lost and not relieved and not told_lost and not deps.fault_hold and not person_has_call(deps) and not person_may_come(deps):
            if channel == "chat":
                told_lost = True
                log.warning("call %s: the assistant was lost on a chat and no person can come; ending it", call_id)
                if not deps.end_reason:
                    deps.end_reason = "no_colleague"
                    if getattr(deps, "staff", None) is None:
                        post_line(deps.lines.FAULT_NO_TEAM)
                t = asyncio.create_task(hang_up())
                background.add(t)
                t.add_done_callback(background.discard)
                return
            relieved = True
            log.warning("call %s: the assistant was lost while a person had the call; leaving for a new one", call_id)
            ctx.shutdown("assistant lost")

    @session.on("close")
    def _(ev):
        nonlocal handoff
        if handoff:  # a call that ends before the new agent speaks still keeps its handoff span
            emit_span("handoff", handoff[0], call_id, start=handoff[1], end=time.time())
            handoff = None
        deps.digit_pace.release()
        save()
        why = getattr(ev, "reason", None)
        if why == CloseReason.PARTICIPANT_DISCONNECTED:
            deps.end_reason = deps.end_reason or "caller_left"
        elif why == CloseReason.ERROR and not deps.end_reason:
            log.warning("call %s: the assistant's session failed; the call goes on for a new assistant or a person", call_id)
            mark_lost()
            if humans:
                start_fault_handoff(deps, session, said=channel != "chat")
            relieve()
            return
        if END_REASONS.get(deps.end_reason) != "agent":
            return
        if person_has_call(deps):
            log.warning("call %s: the assistant stopped (%s) while a person has the call; the call goes on", call_id, deps.end_reason)
            mark_lost()
            return
        t = asyncio.create_task(hang_up())
        background.add(t)
        t.add_done_callback(background.discard)

    voice = fixed_audio.call_voice(call_id)
    log.info("call %s: voice %s", call_id, voice)
    fixed_audio.keep_transfer_lines(voice, os.environ.get("TTS_URL", ""))
    install_fault_handlers(session, fixed_frames(voice))

    @session.on("error")
    def _(ev):
        failures.add(ev)

    @session.on("agent_state_changed")
    def _(ev):
        if deps.engine is not None:
            deps.engine.agent_state(ev)
        if ev.new_state == "listening" and _running():
            deps.compactor.idle()

    watch_finals(session, client, background)
    session.on("user_input_transcribed", interim.heard)
    speaking_now: dict[str, bool] = {}
    speaking_last: dict[str, asyncio.Task] = {}  # one report at a time per speaker, in the order the states came

    async def report_speaking(who: str, on: bool, after: asyncio.Task | None) -> None:
        if after is not None:
            await asyncio.wait([after])
        await client.speaking(who, on)

    def speaking(who: str, on: bool) -> None:
        if speaking_now.get(who, False) == on:
            return
        speaking_now[who] = on
        t = speaking_last[who] = asyncio.create_task(report_speaking(who, on, speaking_last.get(who)))
        background.add(t)
        t.add_done_callback(background.discard)
    session.on("user_state_changed", lambda ev: speaking("caller", ev.new_state == "speaking"))
    session.on("agent_state_changed", lambda ev: speaking("agent", ev.new_state == "speaking"))

    heard = False
    handoff = None  # (span attrs, start) of a handoff the new agent has not yet spoken after

    @session.on("conversation_item_added")
    def _(ev):
        nonlocal heard, handoff
        item = ev.item
        if handoff and item.type == "message" and item.role == "assistant":  # the handoff ends when the new agent first speaks (created_at = speech start)
            emit_span("handoff", handoff[0], call_id, start=handoff[1], end=getattr(item, "created_at", None) or time.time())
            handoff = None
        # the cue, the digit pace and the filler check read what was generated, so a reply cut off before its "say your PIN" still opens the window
        replies = live_sink.take_generated() if live_sink is not None and item.type == "message" and item.role == "assistant" else []
        generated = " ".join(replies) or getattr(item, "text_content", None)
        if any(t in lines.FILLERS for t in replies):
            evidence.fillers.add(item.id)
        answered = evidence.answers(item)
        failed, timed = (failures.take(), evidence.take(item)) if answered else (None, None)
        if item.type == "agent_handoff":
            deps.digit_pace.release()
        elif item.type == "message" and item.role == "assistant" and any(t in lines.DIGIT_PROMPTS for t in replies or [item.text_content]):
            deps.digit_pace.arm()  # exact match on our own fixed line, never a pattern on the model's reply
        if item.type == "message" and item.role in ("user", "assistant") and (text := getattr(item, "text_content", None)):
            origin = client.origin
            if item.role == "user":
                origin = "chat" if item.id in client.typed_ids or deps.channel == "chat" else "voice"
                client.typed_ids.discard(item.id)
                # mixed or unknown is chat: audio makes agent lines voice only when no typed turn is in flight or unrecorded
                if origin == "chat" or not client.typed_ids:
                    client.origin = origin
            elif deps.channel != "voice" and not heard:
                origin = "chat"
            heard = item.role == "user"
            try:
                grounding = None
                if item.role == "assistant":
                    grounding, deps.grounding = deps.grounding, None
                if item.role == "user":
                    text = unquote(text, "caller_speech")
                else:  # the agent's read-back of an identifier the caller passed shows the label, as the caller's own line does
                    text = relabel_text(session.history, text)
                who = "caller" if item.role == "user" else "agent"
                seg = interim.take_seg() if who == "caller" else live_sink.take_seg() if live_sink is not None else None
                partials.finish(who, seg)
                transcript.put_nowait(QueuedLine(who, text[:TRANSCRIPT_CHARS], origin, grounding,
                                                 turn_timings(timed) if timed is not None else None,
                                                 cut := item.role == "assistant" and bool(getattr(item, "interrupted", False)), seg,
                                                 cut and names_cue(generated or "")))
            except asyncio.QueueFull:
                log.warning("call %s: transcript line dropped, the queue is full", call_id)
            if item.role == "assistant":
                try:
                    cue_state.step(call_id, generated or text)  # the agent's "say your PIN" opens the window the caller's pieces are masked under
                except Exception as e:
                    log.warning("call %s: cue step failed: %s", call_id, type(e).__name__)
        if item.type == "message":  # timings only, never the text
            log_turn_metrics(item, call_id, ctx.proc.userdata.get("synapse_agent", FRONT_DOOR), failed, timed)
        if item.type == "message" and item.role == "assistant" and _running():
            c = asyncio.create_task(checkpointer.maybe())
            background.add(c)
            c.add_done_callback(background.discard)
            summary.turn()
        if item.type == "message" and deps.engine is not None and item.role == "assistant":
            deps.engine.spoken(item)
        if item.type == "message" and item.role == "user" and deps.expecting and _running():
            s = asyncio.create_task(settle_expect(deps))
            background.add(s)
            s.add_done_callback(background.discard)
        if item.type == "agent_handoff" and defined_agent.known(item.new_agent_id):
            handoff = ({"synapse.handoff.from": getattr(item, "old_agent_id", None) or "none", "synapse.handoff.to": item.new_agent_id},
                       getattr(item, "created_at", None) or time.time())
            t = asyncio.create_task(_set_attribute(ctx, item.new_agent_id))
            e = asyncio.create_task(expect_input(deps, ""))
            background.add(e)
            e.add_done_callback(background.discard)
            background.add(t)
            t.add_done_callback(background.discard)

    down = meta.fault or first is None or not await reachable()  # any of them: start on hold and hand the call to a person
    if down and deps.engine is not None:
        await deps.engine.aclose()
        deps.engine = None
        ctx.proc.userdata.pop("synapse_flow_engine", None)
    if channel == "chat":
        session.input.set_audio_enabled(False)
        session.output.set_audio_enabled(False)
        switch = lambda *_: switch_to_voice(session, deps, ctx.room.metadata)  # noqa: E731  the SDK emits (old, new): read the room's own value
        ctx.room.on("room_metadata_changed", switch)
        switch()
    try:
        await session.start(agent=Holding() if down else first, room=ctx.room,
                            room_options=room_options(call_id, channel), **SESSION_START)
    except Exception as e:
        log.error("call %s: the session did not start: %s", call_id, type(e).__name__)
        if humans and await escalate_without_session(deps):
            relieved = True
        else:
            deps.end_reason = "no_colleague"
        ctx.shutdown("session did not start")
        return
    live_sink = install_live(session, partials)
    staff = None
    if humans:
        def on_mode(mode: str) -> None:
            was = deps.mode
            set_mode(deps, mode)
            if was == "active" and deps.mode == "passive":
                try:
                    session.interrupt(force=True)
                except Exception as e:
                    log.warning("call %s: interrupt on take-over failed: %s", call_id, type(e).__name__)
            elif deps.fault is not None and was == "passive" and deps.mode == "active":
                deps.fault = None  # deps.fault_tries is kept, so a new fault has no fresh budget
                if (lost and channel == "chat") or isinstance(getattr(session, "current_agent", None), Holding):  # nobody here can answer
                    start_fault_handoff(deps, session)
                elif deps.engine is not None:
                    r = asyncio.create_task(deps.engine.resume())
                    background.add(r)
                    r.add_done_callback(background.discard)
                    r.add_done_callback(task_failed("flow resume"))
            elif deps.fault is not None and was == "waiting" and deps.mode == "active":
                fault_again(deps, session)
            relieve()
        staff = deps.staff = StaffOnCall()
        deps.gave_up = relieve
        spoken = fixed_line_say(session, staff)

        async def pump_say(text: str, wait_staff: bool = False) -> None:
            if deps.lost_chat_line is not None:
                deps.lost_chat_line(text)
            else:
                await spoken(text, wait_staff)
        deps.pump = DirectivePump(client, pump_say, on_mode, dead_end=lambda: end_call_no_colleague(deps, session),
                                  person=lambda seq, text: person_turn(session, client, seq, text), catch_up=directive_after > 0)
        deps.pump.consumed(directive_after)
        t = asyncio.create_task(deps.pump.run())
        background.add(t)
        t.add_done_callback(background.discard)
        t.add_done_callback(on_pump_done(on_mode))

        def relay(identity: str, event: str) -> None:
            task = asyncio.create_task(relay_staff_media(client, identity, event))
            background.add(task)
            task.add_done_callback(background.discard)
        def staff_audio(p, *_):
            who = staff_audio_identity(p)
            if who:
                staff.joined(who)
                relay(who, "track_published")
        ctx.room.on("participant_connected", staff_audio)
        ctx.room.on("track_published", lambda pub, p: staff_audio(p))
        hearing: dict[str, asyncio.Task] = {}  # staff identity -> the task transcribing their voice

        def person_said(user: str, text: str) -> None:
            try:
                transcript.put_nowait(QueuedLine("person", text[:TRANSCRIPT_CHARS], "voice", person=user))
            except asyncio.QueueFull:
                log.warning("call %s: person line dropped, the queue is full", call_id)

        def hear(track, _pub, p) -> None:
            if p.identity.startswith(AGENT_PREFIX) and track.kind == rtc.TrackKind.KIND_AUDIO and p.identity not in hearing:
                task = hearing[p.identity] = asyncio.create_task(hear_person(track, speech_to_text(), ctx.proc.userdata["vad"],
                                                                   lambda text, user=staff_id_of(p.identity): person_said(user, text)))
                background.add(task)
                task.add_done_callback(background.discard)
                task.add_done_callback(lambda _t, who=p.identity: hearing.pop(who, None))
                task.add_done_callback(task_failed("person transcript"))

        def unhear(identity: str) -> None:
            if (task := hearing.pop(identity, None)) is not None:
                task.cancel()
        ctx.room.on("track_subscribed", hear)
        ctx.room.on("track_unsubscribed", lambda _t, _pub, p: unhear(p.identity))
        def staff_left(p):
            if p.identity.startswith(AGENT_PREFIX):
                unhear(p.identity)
                staff.left(p.identity)
                relay(p.identity, "participant_left")
                relieve()
        ctx.room.on("participant_disconnected", staff_left)
        for p in list(ctx.room.remote_participants.values()):
            staff_audio(p)
            for pub in list(p.track_publications.values()):
                if pub.track is not None:
                    hear(pub.track, pub, p)

    reading = False

    def read_chat() -> None:
        nonlocal reading
        if reading:
            return
        reading = True

        def post(who: str, text: str) -> bool:
            try:
                transcript.put_nowait(QueuedLine(who, text[:TRANSCRIPT_CHARS], "chat"))
                return True
            except asyncio.QueueFull:
                return False
        async def call_over() -> None:
            # nobody leaves a chat's room, so end the job now, the last answer record first
            await bounded("answer record", ANSWER_BUDGET, flush_answer)
            ctx.shutdown("call ended")
        deps.chat_gate = chat_verify_gate(channel, client, post, session.stt)
        reader = asyncio.create_task(ChatReader(client, session, post, cursor=consumed, gate=deps.chat_gate, on_ended=call_over).run())
        reader.add_done_callback(task_failed("chat reader"))
        background.add(reader)

    if channel != "voice":
        read_chat()
    else:
        def add_chat(*_) -> None:
            """Continue in chat: call-state's chat leg (a client cannot write room metadata) makes the call chat+voice, once.
            The same session, agent and verification go on; a rejoin to the room is still a new participant to call-state."""
            if deps.channel != "voice" or channel_of(ctx.room.metadata) != "chat+voice":
                return
            deps.channel = "chat+voice"
            stay_when_caller_leaves(session)
            read_chat()
        ctx.room.on("room_metadata_changed", add_chat)
        add_chat()
    watch_away(session, deps, staff,
               in_room=lambda: any(p.identity == f"caller-{call_id}" for p in list(ctx.room.remote_participants.values())))
    release_faults(deps, session)
    relieve()
    if down:
        start_fault_handoff(deps, session)


async def person_turn(session, client, seq: int, text: str) -> bool:
    ok = await client.person_line(seq, text)
    if ok:
        person_held(session, text)
    return ok


def _running() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


async def _has_flow(client) -> bool:
    """Whether call-state holds a flow for this call."""
    try:
        return "step" in await client.get_flow()
    except Exception as e:
        log.info("call %s: no flow position: %s", client.call_id, type(e).__name__)
        return False


async def _set_attribute(ctx: JobContext, agent_id: str) -> None:
    try:
        await ctx.room.local_participant.set_attributes({"synapse.agent": agent_id})
    except Exception as e:
        log.warning("could not publish the active agent: %s", type(e).__name__)


def use_livekit_credentials(env=os.environ) -> None:
    """Hand the key pair to the server here, in the main process. A job process then has a plain LIVEKIT_API_SECRET beside
    its _FILE: never call check_secret_env or secret_from_env("LIVEKIT_API_SECRET") there, strict mode would refuse it."""
    check_secret_env(env)
    server.update_options(api_key=env.get("LIVEKIT_API_KEY", ""), api_secret=secret_from_env("LIVEKIT_API_SECRET", env).reveal())


def main() -> None:
    refuse_dev_mode(sys.argv, os.environ)
    usage.declare_process(usage.ExecMode.LIVE, "agent")
    otel.setup("agent", global_meter=True)
    use_livekit_credentials()
    engine_name()
    from synapse.providers.factory import refuse_foreign_anthropic_base_url
    refuse_foreign_anthropic_base_url()
    # in the main process: a fault in a job process's own prewarm would leave every call failing behind a green health check
    stt_model()
    vad_min_silence()
    pace.settings()
    fixed_audio.stream_settings()
    check_providers()
    for voice in fixed_audio.voices():
        fixed_frames(voice)
    dependency_health.start()
    fixed_audio.choose_directory()
    threading.Thread(target=fixed_audio.warm_retrying, args=(os.environ.get("TTS_URL", ""),), daemon=True, name="fixed-audio-warm").start()
    from synapse.memory import extract
    provider = make_provider("synapse-worker-main", roots=False)
    extract.start(tracer=provider.get_tracer("synapse.memory") if provider else None)
    cli.run_app(server)


if __name__ == "__main__":
    main()

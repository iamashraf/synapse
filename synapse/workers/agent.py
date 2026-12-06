"""The one agent worker: one voice session per call, in which the front door and the specialists hand off to each other."""
import asyncio
import logging
import os
import sys
import threading
from collections.abc import Mapping
from contextlib import AsyncExitStack
from functools import partial
from typing import NamedTuple
from urllib.parse import urlparse

from livekit import rtc
from livekit.agents import (AgentServer, AgentSession, APIConnectOptions, CloseReason, JobContext, SessionConnectOptions,
                            TurnHandlingOptions, cli, inference, room_io)

from synapse.errlog import task_failed
from synapse import otel, specialists
from synapse.guard import cue_state, names_cue, unquote_caller
from synapse.callstate.limits import env_setting
from synapse.callstate.store import END_REASONS
from synapse.providers.factory import make_livekit_llm
from synapse.providers.secrets import check_secret_env, secret_from_env
from synapse.usage import log_usage_summary
from synapse.tls.clients import openai_client
from synapse.tracing import emit_span, make_provider
from synapse.workers import fixed_audio, lines, pace, studio_agent
from synapse.workers.away import watch_away
from synapse.workers.base import RECORD_WAIT, CallDeps, expect_input, resolve, settle_expect
from synapse.workers.chat_inbound import ChatReader
from synapse.workers.closing import person_has_call
from synapse.workers.chat_verify import chat_verify_gate
from synapse.workers.common import (CallStateClient, MemoryClient, TurnEvidence, adopt_call_trace, audit_rows, flush_job, load_prompts,
                                    channel_of, log_turn_metrics, once, parse_channel, parse_job_meta, prewarm, report_caller_joined,
                                    report_closed, retry_first_report, save_call_memory, turn_timings, vad_min_silence, watch_finals)
from synapse.workers.faults import (DependencyHealth, default_probes, install_fault_handlers, load_fixed_audio,
                                    tts_down_wav)
from synapse.workers.flow_engine import ENGINES, make_engine
from synapse.workers.flow_steps import Holding, StepRealiser
from synapse.workers.front_door import FrontDoor
from synapse.livekit_grants import AGENT_PREFIX
from synapse.workers.human import (StaffOnCall, end_call_no_colleague, escalate_without_session, fault_again, person_may_come,
                                   relay_staff_media, release_faults, staff_audio_identity, start_fault_handoff)
from synapse.workers.knowledge import KnowledgeAgent, KnowledgeClient
from synapse.workers.live_transcript import CallerInterim, PartialPoster, install as install_live
from synapse.workers.providers_wiring import check_providers, pinned_by, reachable
from synapse.workers.compaction import Compactor
from synapse.workers.handoff import RollingSummary
from synapse.workers.resume import Checkpointer, ResumeFailed, fetch_record, full_transcript, owns_call, resumed_agent
from synapse.workers.waiting import DirectivePump, on_pump_done, person_held, set_mode

log = logging.getLogger(__name__)

TRANSCRIPT_QUEUE = 100  # lines waiting to be posted; past this a line is dropped (logged), never waited for


class QueuedLine(NamedTuple):
    """One transcript line waiting to be posted, with what was fixed when it was queued. Named fields: a producer that
    has no grounding or timings leaves them out, and a new field never breaks one that does not know it."""
    who: str
    text: str
    origin: str
    grounding: dict | None = None
    timings: dict | None = None  # an agent line's turn timings (turn_timings)
    cut: bool = False  # the library's `interrupted`: the reply was cut off, its text is what our synchroniser saw played
    seg: str | None = None  # the live segment this line ends: call-state drops its partial in the same write
    cue: bool = False  # a cut reply whose generated text named a secret: call-state opens its cue window from this flag
TRANSCRIPT_CHARS = 2000  # the most call-state accepts; it masks the whole line first and cuts to 500 itself, so a number is never split by a cut here

# shortcut: plain HTTP on loopback to the call-state and memory services; upgrade before leaving localhost
# shortcut: per-call worker token arrives in dispatch metadata; no per-worker credentials yet
CALLER_JOIN_TIMEOUT = env_setting("CALLER_JOIN_TIMEOUT", "60", float, 10, 600)  # seconds a dispatched call waits for its caller
# The supervisor gives a job's shutdown 10 s (the SDK's shutdown_process_timeout). Worst case here: the closed report
# 2 + the memory save 5 + the trace flush 2 = 9 s, so the report and the flush always fit; the clients close at once.
# A closed report that failed after an assistant's end adds the room delete, 1 (10 s), but that save started at the
# session close, before the job's end.
CLOSED_BUDGET = 2.0
DELETE_BUDGET = 1.0
SAVE_BUDGET = 5.0
ANSWER_BUDGET = 5.0  # the last answer record: two tries of 2 s


# The model call: the framework owns retries (the vendor client's are off, so they do not multiply). Slow turns seen in
# earlier runs were Claude requests answered 503 or timing out and retried; the turn metrics count those retries.
# One retry, 5 s each: worst case 5 + 0.1 + 5 = about 10 s. The library waits 0.1 s before the first retry and
# retry_interval (1.0 s) before later ones (types.py _interval_for_retry), so with one retry the interval is unused.
# The caller hears a fixed line at base.FIRST_TOKEN_DEADLINE, not after the last attempt.
LLM_CONN = APIConnectOptions(max_retry=1, retry_interval=1.0, timeout=5.0)
# Speech (Whisper, Kokoro): the openai plugin uses `timeout` as the connect bound only; its read bound is a fixed 30 s
# (httpx.Timeout(30, connect=...)), so no value here cuts a long reply. The SDK client does not retry (max_retries=0, the
# plugin's for http, tls.clients.openai_client for https), so these are the only retries. The library default (3 retries,
# 10 s) kept a caller silent about 44 s before STT_DOWN_TEXT or the recorded line when the host did not answer; this is
# 3 + 0.1 + 3 s. A local connect, mTLS handshake included, takes milliseconds. A service that accepts and then hangs
# still costs 2 x 30 s.
SPEECH_CONN = APIConnectOptions(max_retry=1, retry_interval=1.0, timeout=3.0)

# Passed to session.start. record=False: the SDK's default follows the job's server-side flag, and a recording
# uploads audio, transcript and traces to LiveKit Cloud. session_host=False: the default lets any participant in the
# room drive the session over a byte-stream topic (run_input injects text as the caller; get_chat_history reads it).
SESSION_START = {"record": False, "session_host": False}


# Seconds from the agent's first speech during which the library replaces the caller's audio with silence, so the agent's
# own voice is not heard as the caller before the browser's echo canceller settles. The library's default is 3.0 s, which
# fills the whole greeting (about 2.9 s): a caller who talked over it was not heard at all. 0.5 s keeps the first moments
# protected; what is newly exposed is everything from 0.5 s to the end of the greeting. Risk, not measurable here: on a
# real loudspeaker the greeting's voice after 0.5 s reaches the microphone and, if the browser's echo cancellation (the
# call page asks for it) has not settled by then, could be heard as the caller and cut the greeting off. The end-to-end
# suite runs with a muted fake microphone and cannot test echo; the owner places a call on a real speaker.
AEC_WARMUP = 0.5


def humans_enabled(env: Mapping[str, str]) -> bool:
    """Callers may ask for a person (the request_human tool and the directive pump). Off unless ESCALATION_HUMANS=1."""
    return env.get("ESCALATION_HUMANS") == "1"


TRANSFER_WAIT = 10.0  # seconds the transfer line waits for the transferring person to leave the voice room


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
    """The conversation-quality starting values (plan, "Starting values"); measure them before changing. SPEECH_ENDPOINT* change
    the delays and opt in to the library's dynamic mode; unset, the dict is exactly the fixed 0.3 / 2.5."""
    s = pace.settings()
    return TurnHandlingOptions(
        # explicit v1-mini: the SDK's automatic choice is the cloud v1 under dev mode or LIVEKIT_REMOTE_EOT_URL
        # (agents inference/eot/detector.py:56-62); the weights are compiled into livekit-local-inference
        turn_detection=inference.TurnDetector(version="v1-mini"),
        endpointing={**({"mode": "dynamic"} if s.endpointing == "dynamic" else {}),
                     "min_delay": s.endpoint_min, "max_delay": s.endpoint_max},
        # off: an early reply sends the raw transcript to the model before guard_turn masks it (PIN/PAN leak); a
        # masked-preemptive variant is a later option. Explicit: the library's default is on.
        preemptive_generation={"enabled": False},
        # mode "vad": the SDK would choose the cloud adaptive detector under dev mode (agent_activity.py:5342-5357)
        interruption={"enabled": True, "mode": "vad", "min_duration": 0.25},
    )


def room_options(call_id: str, channel: str = "voice") -> room_io.RoomOptions:
    """The only input is the audio of the caller whose token POST /calls made. No typed text (the default would
    accept `lk.chat` messages as turns), no video, no other kind of participant, no pre-connect audio buffer (the
    default handler takes a buffer from any participant), no noise-cancellation service (the default is none).
    Chat calls get no room text input either: their text arrives through the inbound-chat reader, not the room's
    text stream. Their audio input and output exist but entrypoint starts them disabled, so a later switch to chat+voice only enables them (the STT and TTS plugins are built either way).
    No room text output: the default streams raw, unmasked STT and agent text on `lk.transcription` to every
    subscriber in the room (room_io/room_io.py:157-184); the masked call-state transcript is the record."""
    return room_io.RoomOptions(
        text_input=False, text_output=False,
        audio_input=room_io.AudioInputOptions(pre_connect_audio=False), video_input=False,
        participant_identity=f"caller-{call_id}", participant_kinds=[rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD])


def switch_to_voice(session, deps: CallDeps, raw) -> None:
    """Room metadata set by call-state's voice leg (server-side; a client cannot write it): only chat -> chat+voice is
    honoured, once. It enables audio on the same session; anything else, and a repeat, does nothing. A bank action
    still needs a fresh classified yes to its own read-back: nothing here touches that."""
    if deps.channel != "chat" or channel_of(raw) != "chat+voice":
        return
    deps.channel = "chat+voice"
    deps.lines = lines.for_channel(deps.channel)
    gate, deps.chat_gate = deps.chat_gate, None  # chat+voice keeps the voice steps (chat_verify_gate): verify_caller runs them from here
    if gate is not None:
        gate.stop()  # a typed check still waiting ends now (the page hides its field on a call); the voice steps take over
    session.input.set_audio_enabled(True)
    session.output.set_audio_enabled(True)


# The only hosts the worker may send its API key and signed tokens to: the LiveKit server of the compose stack
# (deploy/compose.yaml gives the worker LIVEKIT_URL=ws://livekit:9980) and this machine. Comma-separated names.
LIVEKIT_HOSTS_SETTING = "WORKER_LIVEKIT_HOSTS"
LIVEKIT_HOSTS_DEFAULT = "localhost,127.0.0.1,::1,livekit"


def _livekit_url(argv: list[str], env: Mapping[str, str]) -> str:
    """The URL the worker will use: `--url` wins over LIVEKIT_URL (cli/_legacy.py: option with envvar)."""
    for i, a in enumerate(argv[1:], 1):
        if a == "--url":
            return argv[i + 1] if i + 1 < len(argv) else ""
        if a.startswith("--url="):
            return a[len("--url="):]
    return env.get("LIVEKIT_URL", "")


def refuse_dev_mode(argv: list[str], env: Mapping[str, str]) -> None:
    """Exit at start-up on every route that makes the SDK use LiveKit Cloud or reach a host that is not ours. `dev` and
    `console` set LIVEKIT_DEV_MODE (cli/_legacy.py:1665), which switches end-of-turn and interruption detection to the
    cloud and sends a token signed with the API secret; LIVEKIT_REMOTE_EOT_URL does the same, and it counts when set
    to an empty string (utils/misc.py is_hosted tests `is not None`); LIVEKIT_OBSERVABILITY_URL makes each job set up
    cloud tracing (job.py:76); `connect` joins a room by URL and `download-files` fetches from the internet. The
    LiveKit URL, from `--url` or the environment, must name a host of WORKER_LIVEKIT_HOSTS: no URL at all is left to
    the SDK, which then fails to start. The host name is compared as written, not resolved."""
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


STT_MODEL_DEFAULT = "mlx-community/whisper-large-v3-turbo-asr-fp16"  # scripts/stack.sh warms the same default


def stt_model() -> str:
    """STT_MODEL, or the default. The speech server runs on the host, so only the shape is checked, not that it exists."""
    model = os.environ.get("STT_MODEL", STT_MODEL_DEFAULT)
    if not model or len(model) > 300 or any(c.isspace() or not c.isprintable() for c in model):
        raise ValueError("STT_MODEL must be 1 to 300 characters with no whitespace or control characters")
    return model


def build_session(vad, deps: CallDeps) -> AgentSession[CallDeps]:
    from livekit.agents import tts as tts_lib
    from livekit.plugins import openai

    tts = fixed_audio.cached_tts(fixed_audio.call_voice(getattr(deps, "call_id", "")), base_url=os.environ["TTS_URL"], api_key="local")
    if fixed_audio.stream_settings()[1] or fixed_audio.first_chunk_chars():  # an explicit adapter, so the splitting matches the fixed-line keys
        tts = tts_lib.StreamAdapter(tts=tts, sentence_tokenizer=fixed_audio.sentence_tokenizer())
    model = make_livekit_llm("voice", agent=specialists.FRONT_DOOR, pinned=pinned_by(deps))
    return AgentSession(
        vad=vad,
        stt=openai.STT(base_url=os.environ["STT_URL"], api_key="local", client=openai_client(os.environ["STT_URL"]),
                       model=stt_model()),
        # the model comes from the voice role in deploy/providers.toml; the default is Claude through the login profile
        llm=model if getattr(deps, "engine", None) is None else deps.engine.llm(model),  # with a flow: only the step's tools
        # one voice for every agent so the caller hears no change at handoff, picked from the call id (call_voice)
        tts=tts,
        turn_handling=turn_handling(),
        aec_warmup_duration=AEC_WARMUP,  # explicit: an unset value is also reset to 3.0 s when the caller's track links
        user_away_timeout=pace.settings().away_timeout,  # the silence before away.py asks if the caller is still there
        conn_options=SessionConnectOptions(llm_conn_options=LLM_CONN, stt_conn_options=SPEECH_CONN, tts_conn_options=SPEECH_CONN),
        userdata=deps,
    )


# The server's load: 1.0 while speech input or output is down (0007 reported zero), so no new call lands on a worker
# that cannot speak or hear. main() starts the probe thread.
dependency_health = DependencyHealth(default_probes())

_frames: dict[str, list] = {}  # voice -> the recorded line for a voice outage, loaded once per process


def fixed_frames(voice: str = fixed_audio.VOICE["voice"]):
    if voice not in _frames:
        path = tts_down_wav(voice)
        try:
            _frames[voice] = load_fixed_audio(path)
        except (FileNotFoundError, ValueError) as e:  # a worker that cannot say it must not take calls
            raise SystemExit(f"cannot load the recorded line {path.name}: {type(e).__name__}") from None
    return _frames[voice]


# LiveKit's own default is 10s and it respawns a timed-out job process at once, so a host where `import livekit.agents` takes
# 37-65s (memory-starved) failed every start forever. A longer bound lets the slow start finish; the library has no back-off hook.
PROCESS_INIT_TIMEOUT = env_setting("WORKER_INIT_TIMEOUT", "120", float, 10, 600)  # seconds a job process may take to start

server = AgentServer(host=os.environ.get("WORKER_HOST", "127.0.0.1"), port=int(os.environ.get("WORKER_PORT", "8821")),
                     num_idle_processes=1, initialize_process_timeout=PROCESS_INIT_TIMEOUT, setup_fnc=prewarm, load_threshold=0.7, load_fnc=dependency_health.load,
                     drain_timeout=int(os.environ.get("DRAIN_TIMEOUT", "3600")))


@server.rtc_session(agent_name="agent")
async def entrypoint(ctx: JobContext):
    refuse_dev_mode(sys.argv, os.environ)  # also covers a worker started by another route than __main__ below
    meta = parse_job_meta(ctx)
    call_id, token = meta.call_id, meta.worker_token
    channel = parse_channel(ctx)
    adopt_call_trace(ctx)  # the call's trace becomes the parent of every span this job starts
    evidence = TurnEvidence()  # the call's per-turn timings: the clients time their calls into it
    client = CallStateClient(call_id, token, agent=specialists.FRONT_DOOR, evidence=evidence)
    memory = MemoryClient(call_id, token, agent=specialists.FRONT_DOOR, evidence=evidence, caller_sid=lambda: client.caller_sid)
    knowledge = KnowledgeClient(call_id, token, agent=specialists.FRONT_DOOR,  # KNOWLEDGE_URL, default http://127.0.0.1:8802
                                caller_sid=lambda: client.caller_sid)
    client.origin = "chat" if channel == "chat" else "voice"
    deps = CallDeps(call_id, client, memory, evidence=evidence, knowledge=knowledge,
                    provider_report=ctx.proc.userdata.get("providers"), channel=channel, sampling=ctx.proc.userdata.get("sampling", False),
                    embedder=ctx.proc.userdata.get("embedder"))
    # the page opens the PIN pad on this attribute (a voice call has no event stream); the value is "pin" or "", never text
    deps.publish_expect = lambda kind: ctx.room.local_participant.set_attributes({"synapse.expect": kind})
    deps.fault_hold = True  # until the pump runs: a fault meanwhile (a resume, the first report, an on_enter) is handed over then
    fenced = False

    def leave(service: str = "") -> None:  # a 403 "bad token" from either service: a newer worker owns the call, so say nothing and go
        nonlocal fenced
        if not fenced:
            fenced = True
            log.warning("call %s: token replaced (%s); leaving", call_id, service)  # the client class only: never the body
            ctx.shutdown("token replaced")
    client.on_fenced = memory.on_fenced = leave
    failures = deps.failures
    lost = relieved = False  # the session closed while a person had the call; then this job left so a new assistant comes
    told_lost = False  # a lost chat nobody can take: its caller was told and the call is ending (relieve)
    session = None  # set once the caller has joined
    live_sink = None  # set right after session.start: our own synchroniser's text end (live_transcript.install)
    save = None  # set once there is a session to save; a call nobody joined has nothing to save
    summary = None  # the rolling record summary, set with the session
    background: set[asyncio.Task] = set()

    async def bounded(what: str, budget: float, start) -> None:
        try:
            await asyncio.wait_for(start(), budget)
        except TimeoutError as e:  # cut short: say which step, by type only
            log.warning("call %s: %s cut short: %s", call_id, what, type(e).__name__)

    # Registered before anything can fail. Runs: report the call closed (frees its slot; the memory service accepts
    # a save for an ended call), save, close the clients, and last the trace flush, each step even when an earlier
    # one raised and each bounded so the report and the flush fit the supervisor's window.
    async def flush_answer() -> None:
        try:
            agent = session.current_agent
        except (AttributeError, RuntimeError):  # no session (None), or one never started ("VoiceAgent isn't running"): no answer to post
            return
        if isinstance(agent, KnowledgeAgent):
            await agent.flush_answer()

    async def close_out() -> None:
        """The closed report carries why (store.END_REASONS); call-state ends the call once and deletes its room, so the page
        sees the end. When the assistant ended the call and call-state never heard it, the worker deletes the room itself:
        left with the caller in it, the watcher would redispatch a worker that greets them again after the goodbye. The
        watcher then ends the call as caller_left (it cannot tell the assistant ended it). A job that made way for a new
        assistant (relieve) reports nothing: the call goes on."""
        if relieved:
            return
        try:
            told = await asyncio.wait_for(report_closed(client, deps.end_reason or "closed"), CLOSED_BUDGET)
        except TimeoutError:
            log.warning("call %s: closed report cut short: TimeoutError", call_id)
            told = False
        if not told and END_REASONS.get(deps.end_reason) == "agent" and not person_has_call(deps):
            await bounded("room delete", DELETE_BUDGET, ctx.delete_room)

    async def close_live() -> None:  # our synchroniser's tasks; 0.2 s at most, inside the supervisor's 10 s
        if live_sink is not None:
            await bounded("live transcript", 0.2, live_sink.aclose)

    async def finish():
        deps.ended.set()  # a verify step waiting for the voice-leg caller stops now (verify.py)
        adopt_call_trace(ctx)  # the framework runs this callback in a context of its own
        await expect_input(deps, "")  # the call is over: leave no PIN pad asked for
        async with AsyncExitStack() as after:  # runs last-pushed first
            after.push_async_callback(close_live)  # pushed first, so it runs last: never ahead of the closed report
            after.push_async_callback(flush_job, ctx)
            after.callback(partial(log_usage_summary, service="agent"), evidence.ledger, call_id, None, log)  # the call's cost, per agent label
            after.push_async_callback(knowledge.aclose)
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

    # Each final caller utterance and agent line goes to call-state for the supervisor's view. One queue and one task keep
    # them in order; the call never waits for it (the client is bounded and returns False on failure).
    transcript: asyncio.Queue[QueuedLine] = asyncio.Queue(TRANSCRIPT_QUEUE)

    async def post_transcript() -> None:
        while True:
            line = await transcript.get()
            try:
                await client.transcript(line.who, line.text, origin=line.origin, grounding=line.grounding, timings=line.timings,
                                        seg=line.seg, truncated=line.cut, cue=line.cue)  # the cut travels with the line: one write, nothing to lose
            except Exception as e:  # the type only, never the text
                log.warning("call %s: transcript post failed: %s", call_id, type(e).__name__)
            transcript.task_done()  # hang_up waits on join(): the goodbye is in the record before the call ends

    # Nothing is spoken and no model is called until the caller is in the room: the session starts only after this.
    # A chat call is the exception: POST /calls mints it no room token, so nobody joins; its typed text needs only the room.
    caller = None
    try:
        if channel == "chat":
            await ctx.connect()
        else:
            caller = await asyncio.wait_for(ctx.wait_for_participant(identity=f"caller-{call_id}"), CALLER_JOIN_TIMEOUT)
    except Exception as e:  # a timeout, or a room that cannot be joined
        log.warning("caller never joined call %s (%s)", call_id, type(e).__name__)
        ctx.shutdown("caller never joined")  # the shutdown callback above reports /closed
        return

    def report(sid):
        if client.caller_sid is not None and summary is not None:  # a new participant: call-state clears the summary, so does this worker
            summary.restart()
        client.caller_sid = sid  # set before the report, so later requests carry it even when the report fails
        task = asyncio.create_task(report_caller_joined(client, sid))
        background.add(task)
        task.add_done_callback(background.discard)
        return task

    reported = caller is None or await report(caller.sid)  # the first join is recorded before anything else asks call-state
    # The fence (after the report: call-state's state read now needs the caller's sid), before anything is said: a worker whose token was replaced (a timed-out dispatch attempt, or the worker
    # a redispatch replaced) or whose call has ended (404, also after a call-state restart) leaves without a word.
    if not await owns_call(client):
        log.warning("call %s: this worker does not own the call; leaving", call_id)
        ctx.shutdown("not the call's agent")
        return
    if not reported:
        # never an end (owner rule): the join is still not recorded after the retries, so a person takes the call
        retry = asyncio.create_task(retry_first_report(client, lambda: start_fault_handoff(deps, session)))  # before the pump: held
        background.add(retry)
        retry.add_done_callback(background.discard)
        retry.add_done_callback(task_failed("first report retry"))

    @ctx.room.on("participant_connected")
    def joined(p):  # the same identity joining again (a new sid) is reported: call-state drops the old verification
        if p.identity == f"caller-{call_id}" and p.sid != client.caller_sid:  # on a chat call: the voice leg's joiner
            report(p.sid)
    ctx.room.on("disconnected", lambda *_: deps.ended.set())  # the room is gone: a verify step waiting for the voice-leg caller stops
    if caller is None:  # a voice leg's caller already in the room when this worker connected: no event comes for it
        for p in list(ctx.room.remote_participants.values()):
            joined(p)

    if await _has_flow(client):  # make_engine raises for a name that is not built: that is not caught here
        deps.engine = make_engine(os.environ.get("FLOW_ENGINE"), client=client, realiser=StepRealiser(client))
        try:  # before the session: its model is wrapped only for a call that has a working engine
            await deps.engine.start()
        except Exception as e:  # the type only: the caller still gets a call, on the old path
            log.warning("call %s: flow engine did not start, continuing without it: %s", call_id, type(e).__name__)
            await deps.engine.aclose()
            deps.engine = None
        else:  # only an engine that runs the call is named: on every later span and in the worker's audit trail
            ctx.proc.userdata["synapse_flow_engine"] = deps.engine.name
            audit_rows(call_id, "", [("flow.engine", "success", f"engine_{deps.engine.name}")])

    humans = humans_enabled(os.environ)
    kw = {"humans": True} if humans else {}  # off: construct exactly as before
    first = FrontDoor(**kw)
    if deps.engine is not None:  # the flow's position names the first agent; a redispatch lands on its own step
        first = deps.engine.first_agent or first
    consumed = 0  # last acked chat inbound id; a missing field or an unreadable record starts at 0
    directive_after = 0  # the newest directive a worker took; the pump starts after it (a failed read starts at 0)
    before = None  # a task: what the call said before the line dropped
    prior = ""  # the record's summary: a resumed or redispatched worker summarises on from it
    if meta.resume:
        try:
            record = await fetch_record(client)
            client.seed_seq(record)
            directive_after = int(record.get("directive_after") or 0)
            prior = record.get("summary") or ""
            first = resumed_agent(record, **({"notes": deps.lines} if deps.channel == "chat" else {}), **kw)
            consumed = int(record.get("chat_consumed") or 0)
            before = asyncio.ensure_future(full_transcript(memory, "", True))
            t = asyncio.create_task(_set_attribute(ctx, record["active"]))
            background.add(t)
            t.add_done_callback(background.discard)
        except Exception as e:  # the caller is in the room and must not get silence
            log.warning("call %s: could not resume: %s", call_id, type(e).__name__)
            first = ResumeFailed()
    else:
        try:  # a job re-dispatched mid-call (another replica): call-state's active agent is the one to start with
            rec = await asyncio.wait_for(client.get_record(), RECORD_WAIT)
            client.seed_seq(rec)
            active, consumed = rec["active"], int(rec.get("chat_consumed") or 0)
            directive_after = int(rec.get("directive_after") or 0)
            prior = rec.get("summary") or ""
            if active != specialists.FRONT_DOOR:
                if deps.engine is None:  # with a flow the position decides
                    first = resolve(active)(**kw)
        except Exception as e:  # the type only; the front door is the safe start
            log.warning("call %s: could not read the active agent: %s", call_id, type(e).__name__)

    session = build_session(ctx.proc.userdata["vad"], deps)
    deps.digit_pace = pace.DigitPace(session, pace.settings())
    if deps.engine is not None:
        deps.engine.session = session
    poster = asyncio.create_task(post_transcript())
    background.add(poster)
    partials = PartialPoster(client, token)  # the live transcript: masked partials, separate from the finals queue
    t = asyncio.create_task(partials.run())
    background.add(t)
    t.add_done_callback(background.discard)
    interim = CallerInterim(partials, deps, call_id)
    evidence.attach(session)
    checkpointer = Checkpointer(client, memory, session, before)
    summary = RollingSummary(session, client, evidence.ledger, background, prior=prior)  # the handoff note's summary
    deps.compactor = Compactor(session, summary, evidence.ledger, background)  # keeps a long call's context in budget

    async def save_all():
        extra = {"prefix": await before} if before else {}
        await save_call_memory(session, memory, ledger=evidence.ledger, **extra)
    # save once: the session closes when the caller leaves and starts the save; shutdown waits for that same save
    # (the summary takes a Claude request) before it closes the memory client
    save = once(save_all)

    async def hang_up() -> None:  # the closing line played (closing.end): it reaches the record, then the job ends
        await bounded("last lines", CLOSED_BUDGET, transcript.join)
        ctx.shutdown("agent ended")

    def post_line(text: str) -> None:  # a lost chat's line: its session is closed, so straight to the record the chat page reads
        try:
            transcript.put_nowait(QueuedLine("agent", text, "chat"))
        except asyncio.QueueFull:
            log.warning("call %s: transcript line dropped, the queue is full", call_id)

    def mark_lost() -> None:
        nonlocal lost
        lost = True
        if channel == "chat":  # the fault path's and the pump's lines are posted from now on (human._say, pump_say)
            deps.lost_chat_line = post_line

    def relieve() -> None:
        """The session closed while a person had the call, or one may still come (a fault handoff not given up). Once
        neither holds (a hand-back, a lost staff connection, nobody can come), this job leaves the room without ending the
        call: the watcher sees no agent and redispatches one that resumes from the record (no new-call greeting). Until
        then the job stays: the watcher sends nobody and ends nothing, and the job relays the person's audio events.
        A chat is the exception: the watcher's redispatch limit would end it without a word (its caller is on the page, not in
        the room). Its caller reads the honest line (the closed session cannot say it) and the call ends as no_colleague."""
        nonlocal relieved, told_lost
        if lost and not relieved and not told_lost and not deps.fault_hold and not person_has_call(deps) and not person_may_come(deps):
            if channel == "chat":
                told_lost = True
                log.warning("call %s: the assistant was lost on a chat and no person can come; ending it", call_id)
                if not deps.end_reason:  # a fault; an assistant end (a lapse while a person had the chat) keeps its own reason, no fault line
                    deps.end_reason = "no_colleague"
                    if getattr(deps, "staff", None) is None:  # with staff, fault_again posted FAULT_GAVE_UP as it gave up
                        post_line(deps.lines.FAULT_NO_TEAM)
                t = asyncio.create_task(hang_up())  # the line reaches the record, then the closed report ends the call
                background.add(t)
                t.add_done_callback(background.discard)
                return
            relieved = True
            log.warning("call %s: the assistant was lost while a person had the call; leaving for a new one", call_id)
            ctx.shutdown("assistant lost")

    @session.on("close")
    def _(ev):
        deps.digit_pace.release()  # the window timer must not outlive the call
        save()
        why = getattr(ev, "reason", None)
        if why == CloseReason.PARTICIPANT_DISCONNECTED:  # the caller left: LiveKit closes the room, the job ends with it
            deps.end_reason = deps.end_reason or "caller_left"
        elif why == CloseReason.ERROR and not deps.end_reason:  # the library gave up on a failing service,
            # without a word: never an end (owner rule). An end already under way (a goodbye, a flow end) still ends
            log.warning("call %s: the assistant's session failed; the call goes on for a new assistant or a person", call_id)
            mark_lost()  # relieve() leaves without ending the call: the watcher sends a new assistant, which resumes
            if humans:  # a person first: a new assistant on the same failing service fails the same way
                # once per fault, held while the job starts; nothing can be said now, but a chat's caller reads the line
                start_fault_handoff(deps, session, said=channel != "chat")
            relieve()  # while the job starts it stays: release_faults below decides
            return
        if END_REASONS.get(deps.end_reason) != "agent":
            return
        if person_has_call(deps):  # a person has the call (or is connecting to it): it stays theirs
            log.warning("call %s: the assistant stopped (%s) while a person has the call; the call goes on", call_id, deps.end_reason)
            mark_lost()  # relieve() makes way for a new assistant when the call comes back
            return
        t = asyncio.create_task(hang_up())  # a session close alone leaves the job, and the caller, in the room
        background.add(t)
        t.add_done_callback(background.discard)

    voice = fixed_audio.call_voice(call_id)
    log.info("call %s: voice %s", call_id, voice)
    install_fault_handlers(session, fixed_frames(voice))

    @session.on("error")
    def _(ev):
        failures.add(ev)

    @session.on("agent_state_changed")
    def _(ev):
        if deps.engine is not None:
            deps.engine.agent_state(ev)  # a reply started: the next transition waits (briefly) for its report
        if ev.new_state == "listening" and _running():
            deps.compactor.idle()  # the call is between turns: the only time the context may be rebuilt

    watch_finals(session, client, background)  # every final transcript is screened, even when the agent's hook is skipped
    session.on("user_input_transcribed", interim.heard)  # interim text only; none with batch Whisper
    speaking_now: dict[str, bool] = {}

    def speaking(who: str, on: bool) -> None:  # edges only; never the text
        if speaking_now.get(who, False) == on:
            return
        speaking_now[who] = on
        t = asyncio.create_task(client.speaking(who, on))
        background.add(t)
        t.add_done_callback(background.discard)
    session.on("user_state_changed", lambda ev: speaking("caller", ev.new_state == "speaking"))
    session.on("agent_state_changed", lambda ev: speaking("agent", ev.new_state == "speaking"))

    heard = False  # a caller item was recorded since the last agent line

    @session.on("conversation_item_added")
    def _(ev):
        nonlocal heard
        item = ev.item
        # an assistant item holds the played text (our synchroniser); the cue, the digit pace and the filler check read what
        # was generated, as they did before, so a reply cut off before its "say your PIN" still opens the window
        replies = live_sink.take_generated() if live_sink is not None and item.type == "message" and item.role == "assistant" else []
        generated = " ".join(replies) or getattr(item, "text_content", None)
        if any(t in lines.FILLERS for t in replies):
            evidence.fillers.add(item.id)  # a cut filler is still a filler: by item, its played start matches no line
        # taken once, before the line is queued: the turn's timings go with the line and on the metrics line below
        answered = evidence.answers(item)
        failed, timed = (failures.take(), evidence.take(item)) if answered else (None, None)
        if item.type == "agent_handoff":
            deps.digit_pace.release()  # a new agent: the pace belongs to the step that asked
        elif item.type == "message" and item.role == "assistant" and any(t in lines.DIGIT_PROMPTS for t in replies or [item.text_content]):
            deps.digit_pace.arm()  # exact match on our own fixed line, never a pattern on the model's reply
        if item.type == "message" and item.role in ("user", "assistant") and (text := getattr(item, "text_content", None)):
            origin = client.origin  # an agent line's: the reader sets chat when a typed turn starts
            if item.role == "user":  # the reader marks a typed turn by its id before feeding it; anything else is audio
                origin = "chat" if item.id in client.typed_ids or deps.channel == "chat" else "voice"
                client.typed_ids.discard(item.id)  # a lost turn's id stays until its late item comes
                # mixed or unknown is chat (a wrong purge is the safe side): audio makes agent lines voice only when no
                # typed turn is in flight or unrecorded. shortcut: a typed item that never records keeps it chat for the call
                if origin == "chat" or not client.typed_ids:
                    client.origin = origin
            elif deps.channel != "voice" and not heard:  # a turn the hook stopped recorded no caller item: unknown, so chat
                origin = "chat"
            heard = item.role == "user"
            try:
                grounding = None
                if item.role == "assistant":  # the knowledge agent's evidence for this reply, taken once
                    grounding, deps.grounding = deps.grounding, None
                if item.role == "user":  # a flagged turn is quoted for the model only: people read the (masked) words
                    text = unquote_caller(text)
                who = "caller" if item.role == "user" else "agent"
                seg = interim.take_seg() if who == "caller" else live_sink.take_seg() if live_sink is not None else None
                partials.finish(who, seg)  # the final is queued: its partial is never sent again
                transcript.put_nowait(QueuedLine(who, text[:TRANSCRIPT_CHARS], origin, grounding,
                                                 turn_timings(timed) if timed is not None else None,
                                                 cut := item.role == "assistant" and bool(getattr(item, "interrupted", False)), seg,
                                                 cut and names_cue(generated or "")))
            except asyncio.QueueFull:
                log.warning("call %s: transcript line dropped, the queue is full", call_id)
            if item.role == "assistant":  # after the put: a bad line can never cost the transcript its row
                try:
                    cue_state.step(call_id, generated or text)  # the agent's "say your PIN" opens the window the caller's pieces are masked under (guard_turn steps the caller's lines)
                except Exception as e:
                    log.warning("call %s: cue step failed: %s", call_id, type(e).__name__)
        if item.type == "message":  # timings only, never the text
            log_turn_metrics(item, call_id, ctx.proc.userdata.get("synapse_agent", specialists.FRONT_DOOR), failed, timed)
        if item.type == "message" and item.role == "assistant" and _running():  # off the reply path; finish() cancels it
            c = asyncio.create_task(checkpointer.maybe())
            background.add(c)
            c.add_done_callback(background.discard)
            summary.turn()  # one exchange done; it starts a background request only once a window of turns has passed
        if item.type == "message" and deps.engine is not None and item.role == "assistant":
            deps.engine.spoken(item)  # what the caller heard of the reply: a count, in order with the turn posts
        if item.type == "message" and item.role == "user" and deps.expecting and _running():  # the keypad may have verified the caller
            s = asyncio.create_task(settle_expect(deps))
            background.add(s)
            s.add_done_callback(background.discard)
        if item.type == "agent_handoff" and (item.new_agent_id in specialists.names() | {specialists.FRONT_DOOR} or studio_agent.known(item.new_agent_id)):
            # the page shows which team the caller is with; the confirmation task's own handoff items are skipped
            emit_span("handoff", {"synapse.handoff.from": getattr(item, "old_agent_id", None) or "none", "synapse.handoff.to": item.new_agent_id}, call_id)
            t = asyncio.create_task(_set_attribute(ctx, item.new_agent_id))
            e = asyncio.create_task(expect_input(deps, ""))  # a new agent: the old one's wait for a PIN is over
            background.add(e)
            e.add_done_callback(background.discard)
            background.add(t)
            t.add_done_callback(background.discard)

    down = not await reachable()  # the chosen model's server does not answer and no fallback is set: a person takes the call
    if down and deps.engine is not None:  # the flow cannot run without the model; Holding drops every turn meanwhile
        await deps.engine.aclose()
        deps.engine = None
        ctx.proc.userdata.pop("synapse_flow_engine", None)
    if channel == "chat":  # the room IO is built with audio; it stays off until the room metadata says chat+voice
        session.input.set_audio_enabled(False)
        session.output.set_audio_enabled(False)
        switch = lambda *_: switch_to_voice(session, deps, ctx.room.metadata)  # noqa: E731  the SDK emits (old, new): read the room's own value
        ctx.room.on("room_metadata_changed", switch)
        switch()  # a voice leg set the metadata before this listener existed: no event comes for it
    try:
        await session.start(agent=Holding() if down else first, room=ctx.room,
                            room_options=room_options(call_id, channel), **SESSION_START)
    except Exception as e:  # never an end for a fault (owner rule): a person takes the call; nobody can come: no_colleague
        log.error("call %s: the session did not start: %s", call_id, type(e).__name__)
        if humans and await escalate_without_session(deps):
            relieved = True  # queued for a person: this job leaves without reporting the call closed
        else:
            deps.end_reason = "no_colleague"
        ctx.shutdown("session did not start")
        return
    live_sink = install_live(session, partials)  # paced, masked partials; the room gets no text (room_options)
    staff = None
    if humans:  # speaks call-state's directives and follows its mode; a new worker starts in the mode call-state reports
        def on_mode(mode: str) -> None:
            was = deps.mode
            set_mode(deps, mode)
            if was == "active" and deps.mode == "passive":  # a person took the call from the assistant: it stops talking now
                try:
                    session.interrupt(force=True)
                except Exception as e:  # nothing was speaking, or the session is closing: the turn gate still drops its turns
                    log.warning("call %s: interrupt on take-over failed: %s", call_id, type(e).__name__)
            elif deps.fault is not None and was == "passive" and deps.mode == "active":  # a person handed the call back
                deps.fault = None  # the assistant takes it again; deps.fault_tries is kept, so a new fault has no fresh budget
                if lost and channel == "chat":  # a lost chat goes to a person again; once nobody can come relieve() ends it honestly
                    start_fault_handoff(deps, session)  # its line is posted (deps.lost_chat_line)
                elif deps.engine is not None:  # the flow goes on from call-state's position (halted by the fault handoff)
                    r = asyncio.create_task(deps.engine.resume())
                    background.add(r)
                    r.add_done_callback(background.discard)
                    r.add_done_callback(task_failed("flow resume"))
            elif deps.fault is not None and was == "waiting" and deps.mode == "active":  # the wait failed (polls down): again
                fault_again(deps, session)
            relieve()  # last: after a hand-back clears the fault or a new attempt starts
        staff = deps.staff = StaffOnCall()
        deps.gave_up = relieve  # a lost job leaves once nobody can come (human.fault_again)
        spoken = fixed_line_say(session, staff)

        async def pump_say(text: str, wait_staff: bool = False) -> None:
            if deps.lost_chat_line is not None:  # a lost chat: its caller reads the directive line
                deps.lost_chat_line(text)
            else:
                await spoken(text, wait_staff)
        deps.pump = DirectivePump(client, pump_say, on_mode, dead_end=lambda: end_call_no_colleague(deps, session),
                                  person=lambda seq, text: person_turn(session, client, seq, text), catch_up=directive_after > 0)
        deps.pump.consumed(directive_after)  # before the task runs: a person turn typed while no worker was up is still ahead of it
        t = asyncio.create_task(deps.pump.run())
        background.add(t)  # cancelled with the other background tasks at shutdown
        t.add_done_callback(background.discard)
        t.add_done_callback(on_pump_done(on_mode))

        def relay(identity: str, event: str) -> None:  # the room is the witness of a staff voice join; call-state decides whether it counts
            task = asyncio.create_task(relay_staff_media(client, identity, event))
            background.add(task)
            task.add_done_callback(background.discard)
        def staff_audio(p, *_):  # (participant) or (publication, participant): the last argument is the participant
            who = staff_audio_identity(p)
            if who:
                staff.joined(who)  # the assistant goes quiet at once; call-state's own join comes later
                relay(who, "track_published")
        ctx.room.on("participant_connected", staff_audio)
        ctx.room.on("track_published", lambda pub, p: staff_audio(p))
        def staff_left(p):
            if p.identity.startswith(AGENT_PREFIX):
                staff.left(p.identity)
                relay(p.identity, "participant_left")
                relieve()
        ctx.room.on("participant_disconnected", staff_left)
        for p in list(ctx.room.remote_participants.values()):  # a staff member already in the room when this worker came (a restart mid-escalation)
            staff_audio(p)

    if channel != "voice":  # typed caller text is read for chat and chat+voice only
        def post(who: str, text: str) -> bool:
            try:
                transcript.put_nowait(QueuedLine(who, text[:TRANSCRIPT_CHARS], "chat"))
                return True
            except asyncio.QueueFull:
                return False
        async def call_over() -> None:
            # nobody leaves a chat's room, so LiveKit would close it only at its empty_timeout, minutes later: end the job now,
            # the last answer record first (the shutdown runs the same save, summary and closed report a voice hang-up does)
            await bounded("answer record", ANSWER_BUDGET, flush_answer)
            ctx.shutdown("call ended")
        deps.chat_gate = chat_verify_gate(channel, client, post, session.stt)
        reader = asyncio.create_task(ChatReader(client, session, post, cursor=consumed, gate=deps.chat_gate, on_ended=call_over).run())
        reader.add_done_callback(task_failed("chat reader"))
        background.add(reader)
    watch_away(session, deps, staff)
    release_faults(deps, session)  # after the pump, as `down` below
    relieve()  # a session lost while the job started: it leaves now unless a person may come
    if down:  # after the pump: it follows the escalation's mode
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
    except RuntimeError:  # a handler called outside the loop: there is nothing to start a task on
        return False


async def _has_flow(client) -> bool:
    """Whether call-state holds a flow for this call (it answers 404 when it does not)."""
    try:
        return "step" in await client.get_flow()
    except Exception as e:  # the type only: no flow, or none that can be read, is the old path
        log.info("call %s: no flow position: %s", client.call_id, type(e).__name__)
        return False


async def _set_attribute(ctx: JobContext, agent_id: str) -> None:
    try:
        await ctx.room.local_participant.set_attributes({"synapse.agent": agent_id})
    except Exception as e:
        log.warning("could not publish the active agent: %s", type(e).__name__)


def use_livekit_credentials(env=os.environ) -> None:
    """Hand the key pair to the server here, in the main process: unset, the SDK reads a plain LIVEKIT_API_SECRET.
    The SDK then copies both into this process's own environment for its job processes (never in `podman inspect`,
    but readable through the podman socket). So a job process has a plain LIVEKIT_API_SECRET beside its _FILE: never call
    check_secret_env or secret_from_env("LIVEKIT_API_SECRET") there, strict mode would refuse it
    (tests/test_secret_reads_use_helper.py pins this)."""
    check_secret_env(env)
    server.update_options(api_key=env.get("LIVEKIT_API_KEY", ""), api_secret=secret_from_env("LIVEKIT_API_SECRET", env).reveal())


def main() -> None:
    refuse_dev_mode(sys.argv, os.environ)
    otel.setup("agent", global_meter=True)  # the main process: the memory extractor's calls and the lines job processes forward
    use_livekit_credentials()
    if os.environ.get("FLOW_ENGINE", "direct") not in ENGINES:  # at start-up, not in the first call's job
        raise SystemExit(f"FLOW_ENGINE must be one of: {', '.join(ENGINES)}")
    from synapse.providers.factory import refuse_foreign_anthropic_base_url
    refuse_foreign_anthropic_base_url()
    # Here, in the main process: a fault in a job process's own prewarm is only logged and the process respawned, while this
    # process stays registered and healthy, so every call would fail behind a green health check.
    load_prompts()
    stt_model()  # a bad STT_MODEL stops the worker here too
    vad_min_silence()  # a bad SPEECH_VAD_SILENCE stops the worker here too
    pace.settings()  # a bad SPEECH_ENDPOINT*, SPEECH_DIGIT* or SPEECH_FILLER* value stops the worker here too
    fixed_audio.stream_settings()  # a bad SPEECH_* value stops the worker here, not on the first call
    check_providers()  # likewise: a front door with no usable model stops the worker here, with the reasons in its log
    for voice in fixed_audio.voices():  # a bad SPEECH_VOICE, or a voice's recorded line missing, stops the worker here, not mid-call
        fixed_frames(voice)
    dependency_health.start()
    # the fixed lines are synthesised once, here, in the background: the worker registers and takes calls at once, and a
    # line not yet on disk is synthesised live. Each call's process loads the finished ones (fixed_audio.py).
    fixed_audio.choose_directory()
    threading.Thread(target=fixed_audio.warm_retrying, args=(os.environ.get("TTS_URL", ""),), daemon=True, name="fixed-audio-warm").start()
    # post-call facts: one thread here, never in a call's process; off without the job token file or the role
    from synapse.memory import extract
    provider = make_provider("synapse-worker-main")  # this process has no tracer of its own: memory.extract runs here
    extract.start(tracer=provider.get_tracer("synapse.memory") if provider else None)
    cli.run_app(server)


if __name__ == "__main__":
    main()

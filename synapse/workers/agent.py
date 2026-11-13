"""The one agent worker: one voice session per call, in which the front door and the specialists hand off to each other."""
import asyncio
import logging
import os
from contextlib import AsyncExitStack

from livekit.agents import AgentServer, AgentSession, JobContext, cli, room_io

from synapse import specialists
from synapse.callstate.limits import env_setting
from synapse.workers.base import CallDeps
from synapse.workers.common import (LOAD_THRESHOLD, CallStateClient, MemoryClient, flush_job, no_load, once, parse_metadata,
                                    prewarm, report_caller_joined, report_closed, save_call_memory)
from synapse.workers.front_door import FrontDoor

log = logging.getLogger(__name__)

# shortcut: plain HTTP on loopback to the call-state and memory services; upgrade before leaving localhost
# shortcut: per-call worker token arrives in dispatch metadata; no per-worker credentials yet
CALLER_JOIN_TIMEOUT = env_setting("CALLER_JOIN_TIMEOUT", "60", float, 10, 600)  # seconds a dispatched call waits for its caller
# The supervisor gives a job's shutdown 10 s (the SDK's shutdown_process_timeout). Worst case here: the closed report
# 2 + the memory save 5 + the trace flush 2 = 9 s, so the report and the flush always fit; the clients close at once.
CLOSED_BUDGET = 2.0
SAVE_BUDGET = 5.0


def build_session(vad, deps: CallDeps) -> AgentSession[CallDeps]:
    import anthropic as anthropic_sdk
    from livekit.plugins import anthropic, openai

    return AgentSession(
        vad=vad,
        stt=openai.STT(base_url=os.environ["STT_URL"], api_key="local",
                       model="mlx-community/whisper-large-v3-turbo-asr-fp16"),
        # the plugin insists on a key string even when given a client; the client's profile auth is what's used
        llm=anthropic.LLM(model="claude-haiku-5-5", max_tokens=1024,
                          client=anthropic_sdk.AsyncAnthropic(), api_key="unused-profile-auth"),
        # one voice for every agent so the caller hears no change at handoff
        tts=openai.TTS(base_url=os.environ["TTS_URL"], api_key="local", model="kokoro", voice="af_heart",
                       response_format="wav"),
        userdata=deps,
    )


server = AgentServer(host=os.environ.get("WORKER_HOST", "127.0.0.1"), port=int(os.environ.get("WORKER_PORT", "8821")),
                     num_idle_processes=1, setup_fnc=prewarm, load_threshold=LOAD_THRESHOLD, load_fnc=no_load,
                     drain_timeout=int(os.environ.get("DRAIN_TIMEOUT", "3600")))


@server.rtc_session(agent_name="agent")
async def entrypoint(ctx: JobContext):
    call_id, token = parse_metadata(ctx)
    client = CallStateClient(call_id, token, agent=specialists.FRONT_DOOR)
    memory = MemoryClient(call_id, token, agent=specialists.FRONT_DOOR)
    deps = CallDeps(call_id, client, memory)
    save = None  # set once there is a session to save; a call nobody joined has nothing to save
    background: set[asyncio.Task] = set()

    async def bounded(what: str, budget: float, start) -> None:
        try:
            await asyncio.wait_for(start(), budget)
        except TimeoutError as e:  # cut short: say which step, by type only
            log.warning("call %s: %s cut short: %s", call_id, what, type(e).__name__)

    # Registered before anything can fail. Runs: report the call closed (frees its slot; the memory service accepts
    # a save for an ended call), save, close the clients, and last the trace flush, each step even when an earlier
    # one raised and each bounded so the report and the flush fit the supervisor's window.
    async def finish():
        async with AsyncExitStack() as after:  # runs last-pushed first
            after.push_async_callback(flush_job, ctx)
            after.push_async_callback(memory.aclose)
            after.push_async_callback(client.aclose)
            if save:
                after.push_async_callback(bounded, "memory save", SAVE_BUDGET, save)
            after.push_async_callback(bounded, "closed report", CLOSED_BUDGET, lambda: report_closed(client))
            for t in background:
                t.cancel()

    ctx.add_shutdown_callback(finish)

    # Nothing is spoken and no model is called until the caller is in the room: the session starts only after this.
    try:
        await asyncio.wait_for(ctx.wait_for_participant(identity=f"caller-{call_id}"), CALLER_JOIN_TIMEOUT)
    except Exception as e:  # a timeout, or a room that cannot be joined
        log.warning("caller never joined call %s (%s)", call_id, type(e).__name__)
        ctx.shutdown("caller never joined")  # the shutdown callback above reports /closed
        return
    joined = asyncio.create_task(report_caller_joined(client))
    background.add(joined)

    session = build_session(ctx.proc.userdata["vad"], deps)
    # save once: the session closes when the caller leaves and starts the save; shutdown waits for that same save
    # (the summary takes a Claude request) before it closes the memory client
    save = once(lambda: save_call_memory(session, memory))

    @session.on("close")
    def _(ev):
        save()

    @session.on("conversation_item_added")
    def _(ev):
        item = ev.item
        if item.type == "agent_handoff" and item.new_agent_id in specialists.names() | {specialists.FRONT_DOOR}:
            # the page shows which team the caller is with; the confirmation task's own handoff items are skipped
            t = asyncio.create_task(_set_attribute(ctx, item.new_agent_id))
            background.add(t)
            t.add_done_callback(background.discard)

    # only the caller's identity is linked: without it the room input links the first participant that joins
    await session.start(agent=FrontDoor(), room=ctx.room,
                        room_options=room_io.RoomOptions(participant_identity=f"caller-{call_id}"))


async def _set_attribute(ctx: JobContext, agent_id: str) -> None:
    try:
        await ctx.room.local_participant.set_attributes({"synapse.agent": agent_id})
    except Exception as e:
        log.warning("could not publish the active agent: %s", type(e).__name__)


if __name__ == "__main__":
    cli.run_app(server)

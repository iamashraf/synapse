"""Front-door worker: greets, routes, hands off. It has no bank tools."""
import asyncio
from contextlib import AsyncExitStack
import os

from livekit.agents import Agent, AgentServer, JobContext, RunContext, cli, function_tool

from synapse.prompts import system_prompt
from synapse.workers.common import (LOAD_THRESHOLD, CallStateClient, build_session, flush_job, guard_turn, no_load,
                                    parse_metadata, prewarm, report_closed, announce_caller)

# shortcut: plain HTTP on loopback to the call-state service; upgrade before leaving localhost
# shortcut: per-call worker token arrives in dispatch metadata; no per-worker credentials yet
# shortcut: only lost_card is enabled; the other targets answer "not available" without a service call
ENABLED = {"lost_card"}
UNAVAILABLE = "That service is not available in this demo yet. Offer the caller something else."
FAILED = "The transfer did not go through. Tell the caller you could not transfer them and carry on helping."

PROMPT = system_prompt("front_door")
INSTRUCTIONS = PROMPT.text


async def run_handoff(client, target, mute, unmute, poll=0.5, sleep=asyncio.sleep):
    """Returns "left" when the specialist joined, else a message for the model. Input is muted only in between."""
    try:
        await client.request_handoff(target)
        mute()
        while True:
            status = (await client.handoff_status())["status"]
            if status == "joined":
                return "left"
            if status == "failed":
                break
            await sleep(poll)  # the service turns a missing join into "failed", so this ends
    except Exception:
        pass
    unmute()
    return FAILED


class FrontDoor(Agent):
    def __init__(self, client, ctx):
        super().__init__(instructions=INSTRUCTIONS)
        self._client, self._ctx = client, ctx
        self.handed_off = False  # the call goes on with the specialist, so this worker must not report it closed

    async def on_user_turn_completed(self, turn_ctx, new_message):
        guard_turn(new_message)

    @function_tool
    async def check_verification(self) -> str:
        """Check whether the caller has verified on the keypad. Returns only verified or unverified."""
        try:
            state = (await self._client.get_state())["state"]
        except Exception:
            return "Cannot check right now."
        return "verified" if state == "verified" else "unverified"

    @function_tool
    async def transfer_to_specialist(self, context: RunContext, target: str) -> str:
        """Transfer the caller to a specialist. Only 'lost_card' is available.

        Args:
            target: the specialist, for example lost_card
        """
        if target not in ENABLED:
            return UNAVAILABLE
        await context.wait_for_playout()  # let "one moment" finish before muting
        inp = context.session.input
        result = await run_handoff(self._client, target, lambda: inp.set_audio_enabled(False),
                                   lambda: inp.set_audio_enabled(True))
        if result == "left":
            self.handed_off = True
            self._ctx.shutdown("handed off")
            return "Transferred."
        return result


server = AgentServer(host=os.environ.get("WORKER_HOST", "127.0.0.1"), port=int(os.environ.get("WORKER_PORT", "8821")),
                     num_idle_processes=1, setup_fnc=prewarm, load_threshold=LOAD_THRESHOLD, load_fnc=no_load,
                     drain_timeout=int(os.environ.get("DRAIN_TIMEOUT", "3600")))


@server.rtc_session(agent_name="front_door")
async def entrypoint(ctx: JobContext):
    call_id, token = parse_metadata(ctx)
    client = CallStateClient(call_id, token, agent="front_door")
    agent = FrontDoor(client, ctx)
    watch = None

    async def finish():
        if watch:
            watch.cancel()
        async with AsyncExitStack() as after:  # runs last-pushed first, each one even if an earlier step raised
            after.push_async_callback(flush_job, ctx)
            after.push_async_callback(client.aclose)
            if not agent.handed_off:
                after.push_async_callback(report_closed, client)

    ctx.add_shutdown_callback(finish)
    session = build_session(ctx)
    await session.start(agent=agent, room=ctx.room)
    watch = asyncio.create_task(announce_caller(ctx, client))
    session.generate_reply(instructions="Greet the caller and ask how you can help.")


if __name__ == "__main__":
    cli.run_app(server)

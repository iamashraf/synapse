"""Text-only session tests: the real call-state app in process, a scripted (or real) model, no audio.

A module, not a fixture inside one test file, because later pieces import it (5b, 6, 7, 10).
`harness(...)` builds a call, starts an AgentSession on one start agent and returns a Harness; its methods run caller
turns and read what happened. Tests are plain functions: the harness owns an event loop and `close_all` (called by the
autouse fixture in conftest.py) closes every session at the end of a test.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import virtual_clock
from fake_audio import FakeTTS, Speaker
from fake_llm import FakeLLM
from flow_registry_fixtures import head_flows
from seeded import snapshot as seeded_snapshot

from livekit import rtc
from livekit.agents import AgentSession, AgentTask, StopResponse, llm
from synapse.callstate.app import create_app
from synapse.flow import lines as flow_lines, store
from synapse.workers import agent, defined_agent, lines
from synapse.providers.factory import make_livekit_llm
from synapse.workers.base import CallDeps
from synapse.workers.common import CallStateClient, TurnEvidence
from synapse.studio.load_agent import load_agent
from peer import Peer
from seed_agents import FrontDoor
from synapse.workers.providers_wiring import check_roles, pinned_by

BASE = "http://127.0.0.1:8800"


def LostCard(**kw):
    """The lost_card seed, pinned and verified as a call would."""
    return load_agent("lost_card")(**kw)


LostCard.label = "lost_card"

_main_line_root: Path | None = None


def main_line_flows() -> Path:
    """A per-process temp copy of flows/ with `main` bound to main_line@v001, where every specialist is a step: the
    committed binding (lost_card_line, demo 1) has no knowledge agents. Tests that give a flows_root are unchanged."""
    global _main_line_root
    if _main_line_root is None:
        _main_line_root = Path(tempfile.mkdtemp(prefix="main_line_flows_")) / "flows"
        shutil.copytree(head_flows(), _main_line_root)  # HEAD's flows/, not the working copy
        flow_lines.bind("main", "main_line", "v001", number=None, label="Main line", exposure="public",
                        approval=None, actor="tester", channel="shell", root=_main_line_root)
    return _main_line_root
_open: list[Harness] = []


class Boom:
    """A call-state client that fails the test if any call-state method is used."""

    def set_agent(self, label: str) -> None:
        pass

    def __getattr__(self, name: str):
        raise AssertionError(f"call-state was called: {name}")


class Down:
    """A call-state client whose service is unreachable."""

    def set_agent(self, label: str) -> None:
        pass

    def __getattr__(self, name: str):
        async def fail(*a, **kw):
            raise httpx.ConnectError("down")
        return fail


class FakeMemory:
    call_id = "memory"

    def set_agent(self, label: str) -> None:
        pass

    async def recall(self, q):
        return []

    async def recall_pack(self, q=""):  # no earlier calls: the record gets no recall
        return {"untrusted": True, "source": "memory", "episodes": [], "facts": []}

    async def save(self, kind, text):
        pass

    async def aclose(self):
        pass


class FakeDispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


def _is_handoff(item) -> bool:
    """A move from one agent to another; the item that records the session's first agent has no old agent."""
    return item.type == "agent_handoff" and item.old_agent_id is not None


# Seconds a pending confirmation is watched after a reply that left it waiting. Its own timers: the detector's
# allowance before the end of the read-back is VAD_PREFIX_PADDING (0.5 s); nothing in confirm.py acts after an unclear
# reply (the ask-again line only restarts the 20 s silence timer, which ends with nothing done). A stray freeze 0.4 s
# or 1.5 s later (the cases tests inject) falls inside 2 s. The window runs on the loop's skipping clock (below).
OBSERVE = 2.0
END_OF_TURN_S = 0.42  # the library's end_of_turn_delay the harness puts on each turn's message, as a spoken turn has it


class _SkippingLoop(asyncio.SelectorEventLoop):
    """An event loop whose clock can skip ahead: while `skip` is set, a wait for the next timer advances the clock
    to it instead of sleeping, so a 2 s observation window costs no real time and timers fire in their real order.
    The clock also stands still while a call-state request runs on a thread (virtual_clock._busy): the in-process service
    answers in no time, as a fast one would, so a worker timeout (RECORD_WAIT, STATUS_WAIT) never fires on machine load."""
    skip = False
    _skew = 0.0

    def __init__(self):
        super().__init__()
        select = self._selector.select

        def fast_select(timeout=None):
            if self.skip and timeout and not virtual_clock._busy:  # sync endpoints run on anyio threads: a thread's result wakes a real wait
                if events := select(0):
                    return events
                self._skew += timeout
                return []
            return select(timeout)
        self._selector.select = fast_select

    def time(self):
        return super().time() + self._skew - virtual_clock.held()


class Harness:
    def __init__(self, tmp_path, *, responses, llm, start, active, verified, client, hop_limit, gate_handoff,
                 instructions, stop_at_handoff, fail_on, delay, audio, tts, engine=False, flows_root=None, providers=None, channel="voice", peer=None,
                 runner=None, app=None):
        self.peer = peer
        self.providers = providers
        self.fail_on = fail_on
        self.engine_on, self.engine = engine, None  # a DirectEngine on the call's flow (the start agent is then the flow's)
        self.audio = audio
        self.tts = tts
        self.delay = delay
        self.shared = runner is not None  # calls on one loop and one call-state app (a load test); the owner closes both
        self.runner = runner or asyncio.Runner(loop_factory=_SkippingLoop)
        self.channel = channel
        self.audit_path = tmp_path / "audit.jsonl"
        self.app = app or create_app(dispatcher=FakeDispatcher(), audit_path=str(self.audit_path), hop_limit=hop_limit,
                                     flows_root=flows_root or main_line_flows(), studio_snapshot=seeded_snapshot())
        self.llm = llm if llm is not None or providers is not None else FakeLLM(responses)
        self.stopped = False
        self.gate = asyncio.Event() if gate_handoff else None  # created inside the loop below
        self.gate_handoff = gate_handoff
        self.waiting: asyncio.Event | None = None
        self.stop_at_handoff = stop_at_handoff
        self.says: list[SimpleNamespace] = []  # every session.say(text, ...) the agents made, with its keyword arguments
        _open.append(self)
        self.runner.run(self._start(start, active, verified, client, instructions))

    async def _start(self, start, active, verified, client, instructions):
        transport = httpx.ASGITransport(app=self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE})
        call = (await self.http.post("/calls")).json()
        self.call_id = call["call_id"]
        self.keypad_token = call["keypad_token"]
        self.evidence = TurnEvidence()
        # a peer states the worker's certificate identity, so call-state's agent identity check runs (none: it is skipped)
        worker_transport = httpx.ASGITransport(app=Peer(self.app, self.peer)) if self.peer else transport
        real = CallStateClient(self.call_id, self.app.state.calls[self.call_id]["worker_token"], agent="front_door",
                               base_url=BASE, transport=worker_transport, evidence=self.evidence)
        self._real_client = real
        real.caller_sid = "PA_first"  # worker requests carry the caller's sid
        await real.caller_joined("PA_first")  # verify needs a recorded participant
        defined_agent.register((await real.get_flow()).get("studio_agents"))  # as the worker's engine does with each view
        if verified or active != "front_door":  # a specialist is entered only by a verified caller; an unverified start is reset below
            r = await self.http.post(f"/calls/{self.call_id}/verify", headers={"X-Keypad-Token": call["keypad_token"]},
                                     json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"})
            assert r.status_code == 200
        if active != "front_door":  # call-state must agree with the start agent
            assert await real.request_handoff(active) == {"allowed": True}
            await real.mark_joined(active)
            if not verified:  # the state a caller is in when a verification is withdrawn at a specialist
                assert await real.reset_verification() == {"state": "unverified"}
        if self.fail_on:  # that call-state call raises, as if the service were down for it
            async def fail(*a, **kw):
                raise httpx.ConnectError("down")
            setattr(real, self.fail_on, fail)
        for name, seconds in self.delay.items():  # that call-state call answers late, as a slow bank would
            async def slow(*a, _plain=getattr(real, name), _seconds=seconds, **kw):
                await asyncio.sleep(_seconds)
                return await _plain(*a, **kw)
            setattr(real, name, slow)
        if self.gate_handoff:
            self.gate, self.waiting = asyncio.Event(), asyncio.Event()
            plain = real.request_handoff

            async def gated(to, reason=None, **kw):
                self.waiting.set()
                await self.gate.wait()
                return await plain(to, reason, **kw)
            real.request_handoff = gated
        if self.engine_on:
            import os

            from synapse.workers.flow_engine import make_engine
            from synapse.workers.flow_steps import StepRealiser
            self.engine = make_engine(os.environ.get("FLOW_ENGINE", "direct"), client=client or real,
                                      realiser=StepRealiser(client or real))  # FLOW_ENGINE=langgraph runs the same tests on it
        self.deps = CallDeps(self.call_id, client or real, FakeMemory(), evidence=self.evidence, engine=self.engine,
                         channel=self.channel)
        if self.providers is not None:  # the worker's start-up check, as prewarm stores it
            self.deps.provider_report = check_roles(self.providers)
            if self.llm is None:  # the session model comes from the registry, as build_session builds it
                self.llm = make_livekit_llm("voice", registry=self.providers,
                                            pinned=pinned_by(self.deps))
        if self.stop_at_handoff:  # no model call once the handoff has happened
            real_chat, empty = self.llm.chat, FakeLLM().chat
            self.llm.chat = lambda **kw: (empty if self.stopped else real_chat)(**kw)
        self.fake = self.llm  # the scripted model; `llm` is the engine's guard around it when there is an engine
        if self.engine:
            self.llm = self.engine.llm(self.llm)
        self.tts = self.tts or (FakeTTS(self.audio) if self.audio else None)  # speech that takes `audio` seconds a sentence
        self.speaker = Speaker() if self.tts else None
        self.session = AgentSession(llm=self.llm, userdata=self.deps, **({"tts": self.tts} if self.tts else {}))
        if self.speaker:
            self.session.output.audio = self.speaker
        say = self.session.say

        def recorded_say(text, **kw):
            self.says.append(SimpleNamespace(text=text, **kw))
            return say(text, **kw)
        self.session.say = recorded_say

        @self.session.on("conversation_item_added")
        def _(ev):
            if _is_handoff(ev.item):
                self.stopped = self.stop_at_handoff

        agent_cls = start
        kw = {} if instructions is None else {"instructions": instructions}
        if self.engine:
            self.engine.session = self.session

            @self.session.on("agent_state_changed")  # as agent.entrypoint's handlers do
            def _(ev):
                self.engine.agent_state(ev)

            @self.session.on("conversation_item_added")
            def _(ev):
                if ev.item.type == "message" and ev.item.role == "assistant":
                    self.engine.spoken(ev.item)
            await self.engine.start()
            agent = self.engine.first_agent
        else:
            agent = agent_cls(**kw)
        # the start run is done once on_enter has returned and every speech it made (a line, a reply) has finished
        await (await self.session.start(agent=agent, capture_run=True))

    def close(self):
        if getattr(self, "_closed", False):   # a test may close its harness itself; the autouse close_all then finds it closed
            return
        self._closed = True

        async def go():
            if self.engine:
                await self.engine.aclose()
            await self.session.aclose()
            await self._real_client.aclose()
            await self.http.aclose()
        try:
            self.runner.run(go())
        finally:
            if not self.shared:
                self.runner.close()

    # --- driving the call

    async def _quiet(self, polls: int = 10) -> None:
        """Return once `polls` loop polls in a row found no call-state request running on a thread
        (virtual_clock._busy). A fixed real-time sleep would end before a loaded machine finished the request."""
        quiet = 0
        while quiet < polls:
            await asyncio.sleep(0.01)
            quiet = 0 if virtual_clock._busy else quiet + 1

    def settle(self) -> None:
        """Wait for the background posts (entered, turn, spoken) the call's tasks made on this loop."""
        self.runner.run(self._quiet())

    def run(self, text: str):
        """One caller turn. A text turn skips the agent's on_user_turn_completed hook (only a spoken turn runs it), so
        it is called here first, as the framework does for speech: the guard quotes flagged text. A hook that raises
        StopResponse ends the turn there (no model step, as in the framework); the harness then waits for what that
        set going (a confirmation task finishing, its lines being said) to settle."""
        return self.runner.run(self.turn(text))

    async def turn(self, text: str):
        """`run` on the harness's loop, for a test that watches the loop while the turn runs."""
        msg = llm.ChatMessage(role="user", content=[text], metrics={"end_of_turn_delay": END_OF_TURN_S})  # as a spoken turn's
        try:
            await self.session.current_agent.on_user_turn_completed(self.session.history.copy(), msg)
        except StopResponse:
            return await self._settle_after_stop()
        if (cards := getattr(self.session.current_agent, "_cards_task", None)) is not None:
            await cards  # the fake bank answers before the model's first token, as the live one does: the rows are in this request
        return await self.session.run(user_input=msg.text_content)

    async def _settle_after_stop(self) -> None:
        """Wait until the turn's consequences are finished. A confirmation still waiting for the caller after the reply
        (an unclear reply, an ignored turn) must then show that it stays idle: nothing the session could schedule may
        change the call-state audit log or the spoken lines for OBSERVE seconds."""
        def state():
            return (self.audit_path.read_text() if self.audit_path.exists() else "", len(self.says), len(self._items()))
        while True:
            quiet = 0
            for _ in range(300):
                await asyncio.sleep(0.01)
                # a confirmation left waiting for the caller is idle; one that has finished is still handing the call back
                agent = self.session.current_agent
                busy = (isinstance(agent, AgentTask) and agent.done()) or self.session.current_speech is not None or virtual_clock._busy
                quiet = 0 if busy else quiet + 1
                if quiet >= 10:
                    break
            agent = self.session.current_agent
            if not (isinstance(agent, AgentTask) and not agent.done()):
                return  # finished: the fast path
            before = state()
            loop = asyncio.get_running_loop()
            loop.skip = True
            try:
                await asyncio.sleep(OBSERVE)
            finally:
                loop.skip = False
            if state() == before:
                return

    def run_interrupted(self, text: str) -> None:
        """Interrupt the turn while the handoff request waits, then release it."""
        assert self.gate_handoff, "run_interrupted needs gate_handoff=True"

        async def go():
            run = self.session.run(user_input=text)
            await self.waiting.wait()  # the tool is running and its request is held
            interrupted = self.session.interrupt(force=True)
            self.gate.set()
            await interrupted
            await run
        self.runner.run(go())

    def verify(self) -> None:
        """The caller enters their details on the keypad during the call (the keypad's own HTTP route)."""
        async def go():
            r = await self.http.post(f"/calls/{self.call_id}/verify", headers={"X-Keypad-Token": self.keypad_token},
                                     json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"})
            assert r.status_code == 200
        self.runner.run(go())

    # --- reading what happened

    def _items(self):
        return self.session.history.items

    def assistant_texts(self) -> list[str]:
        return [i.text_content for i in self._items() if i.type == "message" and i.role == "assistant" and i.text_content]

    def first_filler(self) -> str:
        """The first waiting line of this call: the rotation starts at an offset from the call id (lines.filler_offset)."""
        return lines.FILLER_FIRST[lines.filler_offset(self.call_id)]

    def assistant_texts_before_handoff(self) -> list[str]:
        """What the assistant said in the caller's turn that ended in the first handoff (not the greeting before it)."""
        out = []
        for i in self._items():
            if _is_handoff(i):
                break
            if i.type == "message" and i.role == "user":
                out = []
            elif i.type == "message" and i.role == "assistant" and i.text_content:
                out.append(i.text_content)
        return out

    def assistant_texts_between_handoff_and(self, tool: str) -> list[str]:
        """What the caller heard after the first handoff and before the named tool was called."""
        out, seen = [], False
        for i in self._items():
            seen = seen or _is_handoff(i)
            if seen and i.type == "function_call" and i.name == tool:
                break
            if seen and i.type == "message" and i.role == "assistant" and i.text_content:
                out.append(i.text_content)
        return out

    def said(self, text: str) -> SimpleNamespace:
        """The session.say call that spoke `text` (its keyword arguments, for example allow_interruptions)."""
        return next(s for s in self.says if s.text == text)

    def speech_for(self, user_text: str) -> list[str]:
        """What the assistant said after the caller's `user_text` and before the next caller turn."""
        out, on = [], False
        for i in self._items():
            if i.type == "message" and i.role == "user":
                on = i.text_content == user_text
            elif on and i.type == "message" and i.role == "assistant" and i.text_content:
                out.append(i.text_content)
        return out

    def tool_outputs(self) -> list[str]:
        return [i.output for i in self._items() if i.type == "function_call_output"]

    def tool_output(self, text: str) -> str:
        """Run a caller turn and return the last tool output it produced."""
        self.run(text)
        return self.tool_outputs()[-1]

    def record(self) -> dict:
        return self.app.state.calls[self.call_id]["record"].model_dump()

    def audit(self) -> list[dict]:
        return [json.loads(line) for line in self.audit_path.read_text().splitlines()]

    def allowed_actions(self) -> list[str]:
        return [r["action"] for r in self.audit() if r["outcome"] == "allowed"]

    def card(self, handle: str = "card-1") -> str:
        """The bank's status for the card behind this call's handle."""
        real = self.app.state.calls[self.call_id]["handles"][handle]
        return self.app.state.bank.execute("SELECT status FROM cards WHERE card_id=?", (real,)).fetchone()[0]


def harness(tmp_path, *, responses=(), llm=None, start=FrontDoor, active="front_door", verified=False, client=None,
            hop_limit=6, gate_handoff=False, instructions=None, stop_at_handoff=False, fail_on=None,
            delay=None, audio=0.0, tts=None, engine=False, flows_root=None, providers=None, channel="voice", peer=None,
            runner=None, app=None) -> Harness:
    """`instructions` applies to the start agent only. `stop_at_handoff=True` makes the model unavailable from the
    moment the handoff item appears, so a run ends before the new agent's first model call. `delay` maps a call-state
    method to the seconds it takes to answer. `audio` > 0 gives the session a fake voice and speaker (tests/fake_audio.py):
    every sentence takes that many seconds to play; `tts` gives the session that voice instead (with the fake speaker).
    `peer` ("agent") presents that certificate identity to call-state, so its agent identity check runs. `providers` (a Providers, see openai_providers) runs the worker's start-up check into the call's userdata and, when no
    `llm` is given, builds the session model from its voice role, as the worker does. `runner` and `app` put this call on
    an existing loop and call-state app, beside other calls (tests/test_load_calls.py); the caller closes the runner."""
    return Harness(tmp_path, responses=list(responses), llm=llm, start=start, active=active, verified=verified,
                   client=client, hop_limit=hop_limit, gate_handoff=gate_handoff, instructions=instructions,
                   stop_at_handoff=stop_at_handoff, fail_on=fail_on, delay=delay or {}, audio=audio, tts=tts, engine=engine,
                   flows_root=flows_root, providers=providers, channel=channel, peer=peer, runner=runner, app=app)


def lost_card_harness(tmp_path, **kw) -> Harness:
    return harness(tmp_path, **{"start": LostCard, "active": "lost_card", "verified": True, **kw})


def close_all() -> None:
    while _open:
        _open.pop().close()


# --- a fake job for the worker entrypoint

class FakeJobCtx:
    def __init__(self, participant):
        self.events, self.client_calls, self.shutdown_callbacks, self.clients = [], [], [], []
        self.session_started = self.flushed = False
        self.shutdown_reason = None
        self.claude_clients = 0
        self.said = []
        self.session = None
        self.start_kwargs = None
        self.participant = participant
        self.job = SimpleNamespace(metadata=json.dumps({"call_id": "c1", "worker_token": "t"}))
        self.proc = SimpleNamespace(userdata={"vad": object()})
        self.sids = []  # every sid the worker reported
        self.failing_sids = set()
        self.client = None  # the worker's call-state client (a fake)
        self.room = rtc.EventEmitter()  # the SDK's own emitter: a callback gets the args its arity takes, as in production
        self.room.metadata, self.room.remote_participants = "", {}
        self.add_shutdown_callback = self.shutdown_callbacks.append

    @property
    def room_handlers(self) -> dict:
        return {name: list(fns) for name, fns in self.room._events.items()}

    async def connect(self) -> None:
        self.events.append("connected")

    def set_room_metadata(self, raw: str) -> None:  # as livekit.rtc.Room does on a metadata change
        old, self.room.metadata = self.room.metadata, raw
        self.room.emit("room_metadata_changed", old, raw)

    @property
    def llm_requests(self) -> int:
        return self.claude_clients + (len(self.session.llm.requests) if self.session else 0)

    def shutdown(self, reason: str = "") -> None:
        self.shutdown_reason = reason

    def delete_room(self, room_name=None):  # JobContext.delete_room: a future for the LiveKit API call
        self.events.append("room deleted")
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done


def fake_job_ctx(monkeypatch, *, participant=SimpleNamespace(identity="caller-c1", sid="PA_first"), join_delay: float = 0.0,
                 save_raises: bool = False, closed_raises: bool = False, start_raises: bool = False,
                 aclose_raises: bool = False, save_hangs: bool = False, closed_hangs: bool = False,
                 metadata: dict | None = None, state: int | dict = {"state": "unverified"}, record: dict | Exception | None = None,
                 checkpoint_text: str | None = None, checkpoint_hangs: bool = False, active: str | None = None,
                 flow: dict | None = None, consumed: int | None = None):
    """A JobContext stand-in and fakes for everything agent.entrypoint builds, installed with monkeypatch.

    participant=None means the caller never joins; any other participant joins, but wait_for_participant returns it only
    when it asks for that participant's identity (or for none). save_hangs/closed_hangs: that call never returns.
    ctx.start_kwargs holds what session.start was given. ctx.events records the order of what happened; ctx.llm_requests
    counts Claude clients built plus model calls made; `active` is the agent call-state's record names (None: it cannot be read); ctx.client_calls lists call-state calls; ctx.flushed says the
    trace flush ran. metadata: the job's metadata (default: call c1, token t, no resume). state: what get_state answers
    (a dict, or an int for an HTTP error status). record: what get_record answers (or raises). checkpoint_text: what the
    memory service holds for the call. ctx.checkpoints lists the texts written; ctx.save_kwargs the extra arguments of the save."""
    import anthropic

    from synapse.workers import agent

    ctx = FakeJobCtx(participant)
    ctx.checkpoints, ctx.save_kwargs, ctx.checkpoint_cancelled, ctx.seeded, ctx.lines = [], {}, False, [], []
    ctx.timings, ctx.cuts, ctx.partials, ctx.speaking = [], [], [], []
    if metadata is not None:
        ctx.job.metadata = json.dumps(metadata)

    async def wait_for_participant(identity=None):
        if participant is None or (identity is not None and identity != participant.identity):
            await asyncio.Event().wait()
        await asyncio.sleep(join_delay)
        ctx.events.append("participant joined")
        return participant
    ctx.wait_for_participant = wait_for_participant

    class Client:
        call_id = "c1"
        origin, caller_sid = "voice", None

        on_fenced = None

        def __init__(self, *a, **kw):
            ctx.clients.append(self)
            self.typed_ids = set()
            ctx.client = ctx.client or self  # the first built is the call-state client

        async def caller_joined(self, sid):
            if sid in ctx.failing_sids:  # the report for this participant raises
                raise RuntimeError("call-state down")
            ctx.events.append("caller_joined")
            ctx.client_calls.append("caller_joined")
            ctx.sids.append(sid)

        async def closed(self, reason="closed"):
            ctx.events.append("closed")
            ctx.closed_reason = reason
            ctx.client_calls.append("closed")
            if closed_hangs:
                await asyncio.Event().wait()
            if closed_raises:
                raise RuntimeError("call-state down")

        async def get_state(self):
            if isinstance(state, int):
                raise httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"), response=httpx.Response(state))
            return state

        async def get_record(self):
            if isinstance(record, Exception):
                raise record
            if record is None and active is not None:
                return {"active": active, **({} if consumed is None else {"chat_consumed": consumed})}
            return record

        async def checkpoint(self, text):
            try:
                if checkpoint_hangs:
                    await asyncio.Event().wait()
            except asyncio.CancelledError:
                ctx.checkpoint_cancelled = True
                raise
            ctx.checkpoints.append(text)

        async def get_checkpoint(self):
            return checkpoint_text

        async def aclose(self):
            ctx.events.append("aclose")
            if aclose_raises:
                raise RuntimeError("close failed")

        async def transcript(self, who, text, final=True, origin=None, grounding=None, timings=None, seg=None, truncated=False, cue=False, person=None):
            ctx.lines.append((who, text, origin or self.origin))
            ctx.timings.append((who, timings))
            if truncated:
                ctx.cuts.append((who, len(ctx.lines) - 1))
            return len(ctx.lines) - 1  # a seq, as the real client's 204

        async def partial(self, who, seg, rev, text, held):
            ctx.partials.append((who, seg, rev, text, held))
            return 204

        async def speaking(self, who, on):
            ctx.speaking.append((who, on))
            return True

        def seed_seq(self, rec):
            ctx.seeded.append(rec.get("transcript_next_seq"))

        def set_agent(self, label):
            pass

        async def get_flow(self):
            return flow or {"refused": "no flow", "status": 404}

    class Session:
        def __init__(self):
            self.handlers = {}
            self.input = SimpleNamespace(audio_enabled=True, set_audio_enabled=lambda v: setattr(self.input, "audio_enabled", v))
            self.output = SimpleNamespace(audio_enabled=True, set_audio_enabled=lambda v: setattr(self.output, "audio_enabled", v))

        def on(self, name, fn=None):  # both forms, every handler kept (as the SDK): handlers[name] calls them in order
            def reg(fn):
                prev = self.handlers.get(name)
                self.handlers[name] = fn if prev is None else (lambda ev, a=prev, b=fn: (a(ev), b(ev))[0])
                return fn
            return reg(fn) if fn is not None else reg

        llm = FakeLLM()
        stt = None  # AgentSession.stt: the chat gate hears a spoken answer with it
        history = SimpleNamespace(messages=lambda: [])

        def say(self, text, **kw):
            ctx.said.append(text)
            done = asyncio.get_running_loop().create_future()
            done.set_result(None)
            return done

        async def start(self, **kw):
            if start_raises:
                raise RuntimeError("start failed")
            ctx.start_kwargs = kw
            ctx.session_started = True
            ctx.events.append("session started")
            ctx.session = self

    def claude_client(*a, **kw):
        ctx.claude_clients += 1
        raise AssertionError("a Claude client was built")

    async def save(session, memory, **kw):
        ctx.events.append("save")
        ctx.save_kwargs = kw
        if save_hangs:
            await asyncio.Event().wait()
        if save_raises:
            raise RuntimeError("save failed")

    async def flush(c):
        ctx.events.append("flush_job")
        ctx.flushed = True

    monkeypatch.setattr(anthropic, "AsyncAnthropic", claude_client)
    monkeypatch.setattr(anthropic, "Anthropic", claude_client)
    monkeypatch.setattr(agent, "CallStateClient", Client)
    monkeypatch.setattr(agent, "MemoryClient", Client)
    monkeypatch.setattr(agent, "build_session", lambda vad, deps: Session())
    monkeypatch.setattr(agent, "save_call_memory", save)
    monkeypatch.setattr(agent, "flush_job", flush)
    monkeypatch.setattr(agent, "resolve", lambda label: (lambda **kw: f"agent:{label}"))
    monkeypatch.setattr(agent, "fixed_frames", lambda voice=None: [])  # the recorded wav is not in the repository until Task 6
    return ctx


async def run_shutdown(ctx) -> None:
    for fn in ctx.shutdown_callbacks:
        await fn()


def openai_providers(srv, root, *, roles=None, extra=None, **entry):
    """A Providers whose default entry is the openai-compatible server `srv` (a FakeOpenAI that is up), declared and probed
    so the start-up check passes. The probe's requests are taken back out: the script and the request list are as before.
    `roles` adds role bindings, `extra` more entries (never probed); `entry` overrides the default entry's fields."""
    from synapse.providers.config import ProvidersConfig
    from synapse.providers.probe import run_probe
    from synapse.providers.registry import Providers
    caps = {"streaming": True, "tools": True, "forced_tool": True, "usage": "exact", "context_window": 32768}
    base = {"kind": "openai-compatible", "model": "fake-model", "base_url": srv.base_url, "capabilities": caps}
    cfg = ProvidersConfig.model_validate({"default": "fake", "roles": roles or {}, "providers": {
        "fake": {**base, **entry}, **{k: {**base, **v} for k, v in (extra or {}).items()}}})
    from synapse.entry_agent import FRONT_DOOR  # these sessions test the call path, not the prompt gate: fake-model has none (Task 5)
    p = Providers(cfg, env={"SYNAPSE_UNGATED_AGENTS": ",".join(sorted({FRONT_DOOR}))}, root=root)
    script = list(srv.script)
    srv.script[:] = []  # the probe gets the server's plain-model answers
    assert run_probe("fake", p, root=root).passed
    srv.script[:] = script
    srv.reset()
    return p


def with_agent(monkeypatch) -> dict:
    """fake_job_ctx arguments for a call with a flow and a first agent. This fake has no flow engine, so the engine does not
    start and the worker takes the record's active agent, as it does for a real flow whose engine failed. A call with no
    flow goes to a person instead."""
    class NoEngine:
        name, first_agent = "direct", None

        async def start(self):
            raise RuntimeError("no engine in this fake")

        async def aclose(self):
            pass
    monkeypatch.setattr(agent, "make_engine", lambda *a, **k: NoEngine())
    return {"active": "front_door", "flow": {"step": "front"}}


def run_entry(monkeypatch, **kw):
    ctx = fake_job_ctx(monkeypatch, **kw)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    return ctx

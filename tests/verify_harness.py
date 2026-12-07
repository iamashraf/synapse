"""Verification-flow tests: the real call-state app in process (voiceprints, date-of-birth hashes), a real AgentSession
over the scripted voice session (tests/voice_session.py), and a spy on the client's voice and date-of-birth calls.

`verify_harness(...)` is plain code; the call is created on the first `run`. `run(target, speeches)` hosts a task or a
TaskGroup in a front door that awaits it (the result is `.result`), or runs an agent as the start agent."""
from __future__ import annotations

import json

import asyncio
import contextlib
import time

import httpx
import numpy as np
from fake_llm import FakeLLM
from fake_stt import FakeRecognizeStream, FakeSTT, FakeUserSpeech
from voice_session import STT_DELAY, Speech, VoiceRun, run_voice_session

from livekit.agents import AgentTask
from livekit.agents.beta.workflows import TaskGroup
from synapse.callstate.app import create_app
from synapse.callstate.voiceprints import VoicePrints
from synapse.workers.base import CallDeps
from synapse.workers.common import CallStateClient, TurnEvidence
from synapse.workers.front_door import FrontDoor

BASE = "http://127.0.0.1:8800"
PEPPER = "p" * 32


def tone(seconds: float, rate: int = 24000) -> np.ndarray:
    return (np.sin(np.arange(int(seconds * rate)) * 0.05) * 8000).astype(np.int16)


class _Stream(FakeRecognizeStream):
    async def _fake_user_speech_task(self) -> None:
        """As the copied one, but on one clock for every stream: a stream opened at an agent switch skips the speeches
        whose transcripts were already due, where the copied stream would replay the whole script from its own start."""
        await self._input_ch.recv()
        stt = self._stt
        stt._origin = getattr(stt, "_origin", None) or time.perf_counter()

        def now() -> float:
            return time.perf_counter() - stt._origin
        opened = now()
        for sp in stt._fake_user_speeches:
            due = sp.end_time + sp.stt_delay
            if due <= opened:
                continue
            await asyncio.sleep(max(0.0, due - now()))
            self.send_fake_transcript(sp.transcript, is_final=True)
        with contextlib.suppress(asyncio.InvalidStateError):
            stt._done_fut.set_result(None)


class OneClockSTT(FakeSTT):
    def stream(self, *, language=None, conn_options=None):
        kw = {} if conn_options is None else {"conn_options": conn_options}
        from livekit.agents.types import DEFAULT_API_CONNECT_OPTIONS
        stream = _Stream(stt=self, **({"conn_options": DEFAULT_API_CONNECT_OPTIONS} | kw))
        self._stream_ch.send_nowait(stream)
        return stream


class Dispatcher:
    def dispatch(self, agent_name, room, metadata):
        pass


class FakeMemory:
    call_id = "memory"

    def set_agent(self, label: str) -> None:
        pass

    async def recall(self, q):
        return []

    async def save(self, kind, text):
        pass

    async def aclose(self):
        pass


class Spy:
    """Wraps a call-state client: counts voice calls, keeps the date of birth each verify_dob call carried."""

    def __init__(self, inner):
        self._inner, self.voice_calls, self.dob_calls = inner, 0, []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def voice_verify(self, customer_id, embedding):
        self.voice_calls += 1
        return await self._inner.voice_verify(customer_id, embedding)

    async def verify_dob(self, dob_iso):
        self.dob_calls.append(dob_iso)
        return await self._inner.verify_dob(dob_iso)


class Host(FrontDoor):
    """A front door that runs `target` on entering, with the front door's own guard and tools after it."""

    def __init__(self, target):
        super().__init__()
        self.target, self.result = target, None

    async def on_enter(self) -> None:
        self.result = await self.target


class VerifyHarness:
    def __init__(self, tmp_path, *, embedder, enrolled, tier, client, memory_delete=None, store=None):
        self.tmp_path, self.embedder, self.tier, self._client = tmp_path, embedder, tier, client
        self.audit_path = tmp_path / "audit.jsonl"
        self.app = create_app(dispatcher=Dispatcher(), audit_path=str(self.audit_path), voiceprints=(vp := VoicePrints(enrolled, *(store or ()))),  # store: (sealed path, key) so an enrolment can be kept
                              dob_pepper=PEPPER, state_db=str(tmp_path / "state.db"),
                              **({"memory_delete": memory_delete} if memory_delete else {}))
        self.vp, self.enrolled, self.host, self.ready = vp, enrolled, None, False
        with self.app.state.store.tx():
            for cid in enrolled:  # a template enrolled with consent, as the enrolment leaves it
                self.app.state.bank.execute("INSERT INTO voice_consent(customer_id, call_id, granted_at) VALUES (?,?,1.0)", (cid, "x"))
        self.spy = Spy(client)  # the inner client is the real one unless `client` is given; set on the first run
        self.deps = CallDeps("pending", self.spy, FakeMemory(), embedder=embedder)  # tasks are built from it before the call exists

    async def _ready(self) -> None:
        if self.ready:
            return
        self.ready = True
        transport = httpx.ASGITransport(app=self.app)
        self.http = httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE})
        call = (await self.http.post("/calls")).json()
        self.call_id = call["call_id"]
        real = CallStateClient(self.call_id, self.app.state.calls[self.call_id]["worker_token"], agent="front_door",
                               base_url=BASE, transport=transport, evidence=TurnEvidence())
        real.caller_sid = "PA_harness"  # call-state refuses a worker read that names no participant sid
        await real.caller_joined("PA_harness")
        if self.tier == "voice_verified":
            assert (await real.voice_verify("C1001", self.enrolled["C1001"].tolist()))["verified"]
        elif self.tier == "strong_verified":
            r = await self.http.post(f"/calls/{self.call_id}/verify", headers={"X-Keypad-Token": call["keypad_token"]},
                                     json={"customer_id": "C1001", "pin": "4821", "card_last4": "1111"})
            assert r.status_code == 200
        self.real = real
        self.spy._inner = self._client or real
        self.deps.call_id = self.call_id

    # settle 8: an outcome holds the floor up to 2 s of quiet (4 s at most) after its line
    async def run(self, target, speeches: list[Speech], *, llm: FakeLLM | None = None, settle: float = 8.0) -> VoiceRun:
        """`target`: an AgentTask or a TaskGroup (hosted in a front door) or an agent (the start agent)."""
        await self._ready()
        self.host = Host(target) if isinstance(target, (AgentTask, TaskGroup)) or asyncio.iscoroutine(target) else target
        try:
            fakes = [FakeUserSpeech(start_time=sp.start, end_time=sp.end, transcript=sp.transcript, stt_delay=STT_DELAY)
                     for sp in speeches]
            run = await run_voice_session(self.host, speeches, llm=llm, userdata=self.deps, settle=settle,
                                          stt=OneClockSTT(fake_user_speeches=fakes))
        finally:
            await self.http.aclose()
            await self.real.aclose()
        self.result = getattr(self.host, "result", None)
        return run

    @property
    def voice_calls(self) -> int:
        return self.spy.voice_calls

    def record(self) -> dict:
        return self.app.state.calls[self.call_id]["record"].model_dump()

    def audit(self) -> list[dict]:
        return [json.loads(line) for line in self.audit_path.read_text().splitlines()]


def verify_harness(tmp_path, *, embedder, enrolled: dict[str, np.ndarray], tier="unverified", client=None,
                   memory_delete=None, store=None) -> VerifyHarness:
    return VerifyHarness(tmp_path, embedder=embedder, enrolled=enrolled, tier=tier, client=client, memory_delete=memory_delete, store=store)

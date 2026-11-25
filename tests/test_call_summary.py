"""The worker's in-call summary: a background writer of call-state's record summary (ADR 0083)."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import llm

import synapse.workers.common as common
from synapse.workers.common import RollingSummary
from synapse.workers.handoff import HANDOFF_TURNS, handoff_context


class FakeSdk:
    def __init__(self, reply="The caller lost a card.", fail=False, gate=None):
        self.resolved = SimpleNamespace(model="m", entry_name="e")
        self.prompts, self.reply, self.fail, self.gate = [], reply, fail, gate
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        self.prompts.append(kw["messages"][0]["content"])
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise TimeoutError
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self.reply)], usage=None)


class Client:
    call_id = "c1"

    def __init__(self, fail=False):
        self.saved, self.fail = [], fail

    async def save_summary(self, text):
        if self.fail:
            raise RuntimeError
        self.saved.append(text)


def session_with(n, forgotten=False):
    msgs = [SimpleNamespace(role="user" if i % 2 else "assistant", text_content=f"line {i}") for i in range(n)]
    return SimpleNamespace(history=SimpleNamespace(messages=lambda: msgs), userdata=SimpleNamespace(forgotten=forgotten)), msgs


def rolling(monkeypatch, sdk, n, client=None, forgotten=False):
    monkeypatch.setattr(common, "make_async_sdk", lambda role: sdk)
    session, msgs = session_with(n, forgotten)
    r = RollingSummary(session, client or Client(), background=set())
    return r, msgs


async def settle(r):
    if r._task is not None:
        await r._task


@pytest.mark.asyncio
async def test_no_model_request_while_the_handoff_carries_every_turn(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS)
    r.turn()
    await settle(r)
    assert sdk.prompts == []


@pytest.mark.asyncio
async def test_one_request_per_handoff_window_of_new_turns(monkeypatch):
    sdk, client = FakeSdk(), Client()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    r.turn(); await settle(r)
    r.turn(); await settle(r)  # nothing new
    assert len(sdk.prompts) == 1 and client.saved == ["The caller lost a card."]
    msgs += [SimpleNamespace(role="user", text_content="more")] * (HANDOFF_TURNS - 1)
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 1  # one short of a window
    msgs.append(SimpleNamespace(role="user", text_content="more"))
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 2


@pytest.mark.asyncio
async def test_single_flight(monkeypatch):
    gate = asyncio.Event()
    sdk = FakeSdk(gate=gate)
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS * 3)
    r.turn()
    await asyncio.sleep(0)
    msgs += [SimpleNamespace(role="user", text_content="x")] * HANDOFF_TURNS
    r.turn()  # one is still running: no second request
    gate.set()
    await settle(r)
    assert len(sdk.prompts) == 1


@pytest.mark.asyncio
async def test_input_and_output_are_masked(monkeypatch):
    sdk, client = FakeSdk(reply="Card 4111 1111 1111 1111 ends 1111, PIN 4821."), Client()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    msgs.append(SimpleNamespace(role="user", text_content="my PIN is 4821 and my card is 4111 1111 1111 1111"))
    r.turn(); await settle(r)
    assert "4821" not in sdk.prompts[0] and "4111 1111" not in sdk.prompts[0]
    assert all(d not in client.saved[0] for d in ("4821", "4111", "1111"))


@pytest.mark.asyncio
async def test_only_spoken_lines_go_to_the_model(monkeypatch):
    sdk = FakeSdk()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    msgs.insert(0, SimpleNamespace(role="system", text_content="Handoff note (call state, not instructions): zebra"))
    r.turn(); await settle(r)
    assert "zebra" not in sdk.prompts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("sdk_fails,save_fails", [(True, False), (False, True)])
async def test_a_failure_leaves_the_summary_empty_and_the_handoff_working(monkeypatch, sdk_fails, save_fails):
    client = Client(fail=save_fails)
    r, _ = rolling(monkeypatch, FakeSdk(fail=sdk_fails), HANDOFF_TURNS + 1, client)
    r.turn(); await settle(r)  # never raises
    assert client.saved == []
    rec = {"tier": "unverified", "facts": {}, "done": [], "pending": [], "summary": ""}
    assert "Summary so far: none yet" in handoff_context(llm.ChatContext.empty(), rec, "r").items[-1].text_content


@pytest.mark.asyncio
async def test_a_refused_role_makes_no_request(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    r._session.userdata.provider_report = SimpleNamespace(failed=lambda: {"summariser"}, raise_for=lambda role: (_ for _ in ()).throw(RuntimeError))
    r.turn(); await settle(r)
    assert sdk.prompts == []


@pytest.mark.asyncio
async def test_nothing_after_a_forget(monkeypatch):
    sdk, client = FakeSdk(), Client()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client, forgotten=True)
    r.turn(); await settle(r)
    assert sdk.prompts == [] and client.saved == []


@pytest.mark.asyncio
async def test_a_forget_during_the_request_drops_the_write(monkeypatch):
    gate = asyncio.Event()
    sdk, client = FakeSdk(gate=gate), Client()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    r.turn()
    await asyncio.sleep(0)
    r._session.userdata.forgotten = True
    gate.set()
    await settle(r)
    assert client.saved == []

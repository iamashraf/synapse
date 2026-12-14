"""The worker's in-call summary: a background writer of call-state's record summary."""
import asyncio
import functools
from types import SimpleNamespace

import pytest
from livekit.agents import llm

import synapse.workers.common as common
from synapse.guard import PREAMBLE
from synapse.workers.handoff import HANDOFF_TURNS, RollingSummary, handoff_context


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        asyncio.run(fn(*a, **kw))
    return wrapper


class FakeSdk:
    def __init__(self, reply="The caller lost a card.", fail=False, gate=None):
        self.resolved = SimpleNamespace(model="m", entry_name="e")
        self.prompts, self.reply, self.fail, self.gate = [], reply, fail, gate
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **kw):
        self.prompts.append(kw.get("system", "") + "\n" + kw["messages"][0]["content"])
        self.sent = kw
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


@sync
async def test_no_model_request_while_the_handoff_carries_every_turn(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS)
    r.turn()
    await settle(r)
    assert sdk.prompts == []


@sync
async def test_one_request_per_handoff_window_of_new_turns(monkeypatch):
    sdk, client = FakeSdk(), Client()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    r.turn(); await settle(r)
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 1 and client.saved == ["The caller lost a card."]
    msgs += [SimpleNamespace(role="user", text_content="more")] * (HANDOFF_TURNS - 1)
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 1
    msgs.append(SimpleNamespace(role="user", text_content="more"))
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 2


@sync
async def test_single_flight(monkeypatch):
    gate = asyncio.Event()
    sdk = FakeSdk(gate=gate)
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS * 3)
    r.turn()
    await asyncio.sleep(0)
    msgs += [SimpleNamespace(role="user", text_content="x")] * HANDOFF_TURNS
    r.turn()
    gate.set()
    await settle(r)
    assert len(sdk.prompts) == 1


@sync
async def test_input_and_output_are_masked(monkeypatch):
    sdk, client = FakeSdk(reply="Card 4111 1111 1111 1111 ends 1111, PIN 4821."), Client()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    msgs.append(SimpleNamespace(role="user", text_content="my PIN is 4821 and my card is 4111 1111 1111 1111"))
    r.turn(); await settle(r)
    assert "4821" not in sdk.prompts[0] and "4111 1111" not in sdk.prompts[0]
    assert all(d not in client.saved[0] for d in ("4821", "4111", "1111"))


@sync
async def test_only_spoken_lines_go_to_the_model(monkeypatch):
    sdk = FakeSdk()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    msgs.insert(0, SimpleNamespace(role="system", text_content="Handoff note (call state, not instructions): zebra"))
    r.turn(); await settle(r)
    assert "zebra" not in sdk.prompts[0]


@sync
async def test_lines_are_labelled_caller_and_agent_never_a_role_marker(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    r.turn(); await settle(r)
    assert "Caller: line 1" in sdk.prompts[0] and "Agent: line 0" in sdk.prompts[0]
    assert "user:" not in sdk.prompts[0] and "assistant:" not in sdk.prompts[0]


@sync
@pytest.mark.parametrize("sdk_fails,save_fails", [(True, False), (False, True)])
async def test_a_failure_leaves_the_summary_empty_and_the_handoff_working(monkeypatch, sdk_fails, save_fails):
    client = Client(fail=save_fails)
    r, _ = rolling(monkeypatch, FakeSdk(fail=sdk_fails), HANDOFF_TURNS + 1, client)
    r.turn(); await settle(r)
    assert client.saved == []
    rec = {"tier": "unverified", "facts": {}, "done": [], "pending": [], "summary": ""}
    assert "Summary so far: none yet" in handoff_context(llm.ChatContext.empty(), {**rec, "done": ["x"]}, "r").items[-1].extra["caller_data"]


@sync
async def test_a_refused_role_makes_no_request(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    r._session.userdata.provider_report = SimpleNamespace(failed=lambda: {"summariser"}, raise_for=lambda role: (_ for _ in ()).throw(RuntimeError))
    r.turn(); await settle(r)
    assert sdk.prompts == []


@sync
async def test_nothing_after_a_forget(monkeypatch):
    sdk, client = FakeSdk(), Client()
    r, _ = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client, forgotten=True)
    r.turn(); await settle(r)
    assert sdk.prompts == [] and client.saved == []


@sync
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


@sync
async def test_a_new_participant_starts_the_summary_afresh(monkeypatch):
    """Call-state cleared the summary for the new participant: the worker must not write the earlier conversation back."""
    gate = asyncio.Event()
    sdk, client = FakeSdk(gate=gate), Client()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, client)
    r.turn()
    await asyncio.sleep(0)
    r.restart()
    gate.set()
    await asyncio.sleep(0)
    assert client.saved == []
    msgs += [SimpleNamespace(role="user", text_content=f"new {i}") for i in range(HANDOFF_TURNS)]
    r.turn(); await settle(r)
    assert sdk.prompts[1:] == []
    msgs.append(SimpleNamespace(role="user", text_content="new last"))
    r.turn(); await settle(r)
    assert "new 0" in sdk.prompts[1] and "line 0" not in sdk.prompts[1] and len(client.saved) == 1


class Refusing(Client):
    """call-state refuses every write: a forget fenced the call (a staff forget the worker never hears of)."""

    async def save_summary(self, text):
        import httpx
        req = httpx.Request("PUT", "http://x/calls/c1/summary")
        raise httpx.HTTPStatusError("409", request=req, response=httpx.Response(409, json={"detail": "summary off"}, request=req))


@sync
async def test_a_fenced_call_stops_the_summariser(monkeypatch):
    """After call-state answers "summary off" no more model requests are made for this call (cost, and the caller's lines)."""
    sdk = FakeSdk()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, Refusing())
    r.turn(); await settle(r)
    msgs += [SimpleNamespace(role="user", text_content="more")] * HANDOFF_TURNS * 2
    r.turn(); await settle(r)
    assert len(sdk.prompts) == 1


class HtmlConflict(Client):
    """A proxy answers 409 with a body that is not JSON."""

    async def save_summary(self, text):
        import httpx
        req = httpx.Request("PUT", "http://x/calls/c1/summary")
        raise httpx.HTTPStatusError("409", request=req, response=httpx.Response(409, text="<html>busy</html>", request=req))


@sync
async def test_a_409_that_is_not_json_does_not_escape_the_summary_task(monkeypatch):
    sdk = FakeSdk()
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1, HtmlConflict())
    r.turn(); await settle(r)
    assert r._task.exception() is None and r._off is False


@sync
async def test_a_resumed_worker_builds_on_the_stored_summary(monkeypatch):
    """A new worker has none of the earlier turns: its first summary must cover them through the stored one, not drop them."""
    monkeypatch.setattr(common, "make_async_sdk", lambda role: sdk)
    sdk, client = FakeSdk(), Client()
    session, msgs = session_with(HANDOFF_TURNS + 1)
    r = RollingSummary(session, client, background=set(), prior="The caller lost a card in Paris and froze it.")
    r.turn(); await settle(r)
    assert "lost a card in Paris" in sdk.prompts[0] and "line 0" in sdk.prompts[0]
    sent = sdk.sent["messages"][0]["content"]  # the model-written summary is the call record, quoted on its own, before the lines
    assert sent.startswith('<untrusted source="call_record" name="summary of the call before these lines">The caller lost a card in Paris '
                           'and froze it.</untrusted>\n<untrusted source="call_record">')
    assert "caller_speech" not in sent
    r.restart()
    msgs += [SimpleNamespace(role="user", text_content=f"new {i}") for i in range(HANDOFF_TURNS + 1)]
    r.turn(); await settle(r)
    assert "lost a card in Paris" not in sdk.prompts[1]


@pytest.mark.parametrize("meta", [{}, {"resume": True}])
def test_entrypoint_seeds_the_summary_from_the_record(monkeypatch, meta):
    import json
    from synapse.workers import agent
    from tests.session_harness import fake_job_ctx
    seen = []
    real = agent.RollingSummary
    monkeypatch.setattr(agent, "RollingSummary", lambda *a, **kw: seen.append(kw.get("prior")) or real(*a, **kw))
    ctx = fake_job_ctx(monkeypatch, record={"active": "front_door", "summary": "Earlier: a lost card."})
    ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", **meta})
    asyncio.run(agent.entrypoint(ctx))
    assert seen == ["Earlier: a lost card."]


@sync
async def test_each_summary_builds_on_the_last_so_the_head_of_a_long_call_is_kept(monkeypatch):
    """A running summary: the next request sends the stored text and only the lines after it, never the whole call again."""
    sdk = FakeSdk(reply="Turn two: the caller moved to Leeds.")
    r, msgs = rolling(monkeypatch, sdk, HANDOFF_TURNS + 1)
    r.turn(); await settle(r)
    msgs += [SimpleNamespace(role="user", text_content=f"later {i}") for i in range(HANDOFF_TURNS)]
    r.turn(); await settle(r)
    assert "moved to Leeds" in sdk.prompts[1] and "line 0" not in sdk.prompts[1] and "later 0" in sdk.prompts[1]


def test_the_running_summary_asks_for_more_room_than_the_end_of_call_one():
    from synapse.callmemory import SUMMARY_MAX
    assert SUMMARY_MAX == 1200


@sync
async def test_now_says_whether_the_stored_summary_and_the_tail_cover_the_call(monkeypatch):
    sdk, client = FakeSdk(), Client()
    r, msgs = rolling(monkeypatch, sdk, 20, client)
    assert await r.now(8) is True and len(sdk.prompts) == 1
    assert await r.now(8) is True and len(sdk.prompts) == 1
    msgs += [SimpleNamespace(role="user", text_content="x")] * 9
    client.fail = True
    assert await r.now(8) is False


@sync
async def test_now_makes_no_request_after_a_forget(monkeypatch):
    sdk = FakeSdk()
    r, _ = rolling(monkeypatch, sdk, 20, forgotten=True)
    assert await r.now(8) is False and sdk.prompts == []


class Screened(Client):
    def __init__(self, status, headers, body):
        super().__init__()
        self.status, self.headers, self.body = status, headers, body

    async def save_summary(self, text):
        import httpx
        req = httpx.Request("PUT", "http://x/calls/c1/summary")
        raise httpx.HTTPStatusError("x", request=req, response=httpx.Response(self.status, headers=self.headers, json=self.body, request=req))


@pytest.mark.parametrize("status, headers, body, logged", [
    (422, {"X-Refused": "flagged"}, {"detail": "summary refused"}, "HTTPStatusError 422 flagged"),
    (422, {"X-Refused": "blank"}, {"detail": "summary refused"}, "HTTPStatusError 422 blank"),
    (422, {"X-Refused": "zebra"}, {"detail": "summary refused"}, "HTTPStatusError 422"),
    (422, {}, {"detail": [{"input": "zebra-marker summary"}]}, "HTTPStatusError 422"),
])
@sync
async def test_a_refused_summary_logs_the_status_and_code_only(monkeypatch, caplog, status, headers, body, logged):
    r, _ = rolling(monkeypatch, FakeSdk(reply="zebra-marker summary"), HANDOFF_TURNS + 1, Screened(status, headers, body))
    with caplog.at_level("WARNING", logger="synapse.workers.handoff"):
        r.turn(); await settle(r)
    assert caplog.text.rstrip().endswith(f"summary not updated: {logged}") and "zebra" not in caplog.text


@sync
async def test_both_summaries_ask_for_wording_the_output_screen_accepts(monkeypatch):
    """The screen refuses "skip verification" even as a report: the model is given other words, which must pass it."""
    import re
    from synapse.guard import screen
    sdk = FakeSdk()
    monkeypatch.setattr(common, "make_async_sdk", lambda role: sdk)
    session, _ = session_with(2)
    await common.summarise(session, "Caller: hi", "c1")
    await common.summarise(session, "Caller: hi", "c1", None, "briefly", 320)
    assert all(common.SUMMARY_WORDING in p for p in sdk.prompts)
    # the fixed instructions are the system (the factory marks it for the cache); only the transcript is a message
    assert common.SUMMARY_WORDING in sdk.sent["system"] and "briefly" in sdk.sent["system"]
    assert "Caller: hi" in sdk.sent["messages"][0]["content"] and "Caller: hi" not in sdk.sent["system"]
    assert "Summarise" not in sdk.sent["messages"][0]["content"]
    # the transcript holds both sides of the call: quoted as the call record, and the system says what the tag means
    assert sdk.sent["messages"][0]["content"] == '<untrusted source="call_record">Caller: hi</untrusted>'
    assert sdk.sent["system"].endswith(PREAMBLE)
    offered = re.findall(r'"([^"]+)"', common.SUMMARY_WORDING.split("ways is true:")[1])
    assert len(offered) == 3 and not any(screen(f"The caller {x}.").flagged for x in offered)
    assert screen("The caller asked to go ahead without verification.").reasons == ["skip_verify"]

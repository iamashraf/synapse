"""Resume after a lost agent, and memory checkpoints: parsing, the resumed agent, the entrypoint's fence and failure
paths, the checkpointer, the saved transcript, and the end-to-end review test with the real call-state app in process."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fake_llm import FakeLLM, say
from session_harness import Down, FakeMemory, fake_job_ctx, lost_card_harness, run_entry, run_shutdown
from test_callstate_store import action, to_lost_card
from test_watcher import SID, Rig

from livekit.agents import AgentSession
from synapse.callmemory import CallMemory
from synapse.workers import agent, lines
from synapse.workers.base import CallDeps
from synapse.workers.common import CallStateClient, JobMeta, MemoryClient, parse_job_meta, report_closed, save_call_memory
from seed_agents import FrontDoor
from synapse.workers.lines import FAULT_HANDOFF, GREETING, RESUME_CONTINUE, RESUME_LINE
from session_harness import LostCard
from synapse.workers.resume import (MARKER, RESUME_REASON, Checkpointer, ResumeFailed, fetch_record, full_transcript,
                                    resumed_agent)

RECORD = CallMemory(intent="lost or stolen card", facts={}, done=["froze debit card ending 1111"],
                    pending=["freeze credit card ending 2222"], tier="strong_verified", active="lost_card", hops=1,
                    summary="").model_dump()
BASE = "http://127.0.0.1:8800"


def ctx_meta(**kw):
    return SimpleNamespace(job=SimpleNamespace(metadata=kw["raw"] if "raw" in kw else json.dumps(kw)))



def test_parse_job_meta_defaults_resume_false():
    assert parse_job_meta(ctx_meta(call_id="a", worker_token="t", extra=1)) == JobMeta("a", "t", False)
    assert parse_job_meta(ctx_meta(call_id="a", worker_token="t", resume=True)).resume is True


def test_a_start_fault_in_the_job_meta_starts_the_worker_on_hold_for_a_person(monkeypatch):
    """call-state stored a call whose line cannot run: the worker never greets or acts, it hands over (as a model down at start)."""
    from synapse.workers import agent
    from synapse.workers.flow_steps import Holding
    assert parse_job_meta(ctx_meta(call_id="a", worker_token="t")).fault is False
    assert parse_job_meta(ctx_meta(call_id="a", worker_token="t", fault=True)).fault is True
    assert parse_job_meta(ctx_meta(call_id="a", worker_token="t", fault="yes")).fault is False  # only a real true counts
    handed = []
    monkeypatch.setattr(agent, "reachable", lambda: asyncio.sleep(0, True))
    monkeypatch.setattr(agent, "start_fault_handoff", lambda deps, session, said=False: handed.append(deps.call_id))
    ctx = run_entry(monkeypatch, metadata={"call_id": "c1", "worker_token": "t", "fault": True}, active="front_door")
    assert isinstance(ctx.start_kwargs["agent"], Holding) and handed == ["c1"]
    handed.clear()

    class NoEngine:  # a flow whose engine does not start: the record's active agent takes the call
        name, first_agent = "direct", None

        async def start(self):
            raise RuntimeError("no engine")

        async def aclose(self):
            pass
    monkeypatch.setattr(agent, "make_engine", lambda *a, **k: NoEngine())
    ctx = run_entry(monkeypatch, metadata={"call_id": "c1", "worker_token": "t"}, active="front_door", flow={"step": "front"})
    assert not isinstance(ctx.start_kwargs["agent"], Holding) and handed == []


def claims_of(monkeypatch):
    """Every claim (set_agent) the worker's clients make, with how many flow reads came before it. Knowledge included."""
    from synapse.workers import agent
    seen, flow_reads = [], [0]

    class Knowledge:
        def __init__(self, *a, **kw):
            pass

        def set_agent(self, label):
            seen.append(("knowledge", label, flow_reads[0]))

        async def aclose(self):
            pass
    monkeypatch.setattr(agent, "KnowledgeClient", Knowledge)
    return seen, flow_reads


def watch_claims(ctx, seen, flow_reads):
    from synapse.workers import agent
    cls, get_flow = agent.CallStateClient, agent.CallStateClient.get_flow

    async def counted(self):
        flow_reads[0] += 1
        return await get_flow(self)
    cls.get_flow = counted
    cls.set_agent = lambda self, label: seen.append(("client", label, flow_reads[0]))


@pytest.mark.parametrize("meta,kw", [({"resume": True}, {"record": RECORD}),  # resume: transcript and chat posts before on_enter
                                     ({"fault": True}, {"active": "lost_card"}),  # Holding on a call another agent has
                                     ({}, {"active": "lost_card"})])
def test_the_clients_claim_the_records_active_agent_once_read_and_before_the_flow(monkeypatch, meta, kw):
    from synapse.workers import agent
    monkeypatch.setattr(agent, "reachable", lambda: asyncio.sleep(0, True))
    monkeypatch.setattr(agent, "start_fault_handoff", lambda deps, session, said=False: None)
    monkeypatch.setattr(agent, "resumed_agent", lambda rec, **_: "RESUMED")
    seen, flow_reads = claims_of(monkeypatch)
    ctx = fake_job_ctx(monkeypatch, metadata={"call_id": "c1", "worker_token": "t", **meta}, **kw)
    watch_claims(ctx, seen, flow_reads)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.session_started
    assert sorted(seen) == [("client", "lost_card", 0), ("client", "lost_card", 0), ("knowledge", "lost_card", 0)]  # call-state, memory


def test_an_unread_record_leaves_the_start_claim(monkeypatch):
    """ResumeFailed keeps front_door: call-state takes that claim on the routes that reach a person (agent_identity)."""
    from synapse.workers import agent
    async def no_sleep(*a, **kw):
        pass
    monkeypatch.setattr("synapse.workers.resume.asyncio.sleep", no_sleep)
    seen, flow_reads = claims_of(monkeypatch)
    ctx = fake_job_ctx(monkeypatch, record=httpx.ConnectError("down"), metadata={"call_id": "c1", "worker_token": "t", "resume": True})
    watch_claims(ctx, seen, flow_reads)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert isinstance(ctx.start_kwargs["agent"], ResumeFailed) and seen == []


def test_a_record_with_no_active_agent_leaves_the_start_claim(monkeypatch):
    """An empty claim would be refused even on the routes that reach a person; the start claim is taken there."""
    from synapse.workers import agent
    monkeypatch.setattr(agent, "reachable", lambda: asyncio.sleep(0, True))
    seen, flow_reads = claims_of(monkeypatch)
    ctx = fake_job_ctx(monkeypatch, record={"active": None, "transcript_next_seq": 0}, metadata={"call_id": "c1", "worker_token": "t"})
    watch_claims(ctx, seen, flow_reads)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.session_started and seen == []


@pytest.mark.parametrize("meta", ['{"call_id":"a"}', '[]', '{"call_id":"a","worker_token":"t","resume":"yes"}',
                                  '{"call_id":"","worker_token":"t"}', 'x', '{"call_id":"a","worker_token":""}',
                                  '{"call_id":"%s","worker_token":"t"}' % ("a" * 65), '{"call_id":"a","worker_token":"%s"}' % ("t" * 201),
                                  '{"call_id":1,"worker_token":"t"}'])
def test_parse_job_meta_rejects(meta):
    with pytest.raises(ValueError):
        parse_job_meta(ctx_meta(raw=meta))



def resumed_harness(tmp_path, responses, **kw):
    return lost_card_harness(tmp_path, start=lambda **_: resumed_agent(RECORD), responses=responses, **kw)


def test_resumed_agent_says_line_and_continues(tmp_path):
    h = resumed_harness(tmp_path, [say(RESUME_CONTINUE, "What else do you need?")])
    assert h.assistant_texts()[:2] == [RESUME_LINE, "What else do you need?"] and GREETING not in h.assistant_texts()
    actions = [r["action"] for r in h.audit()]
    assert h.record()["hops"] == 1 and actions.count("joined") == 1 and actions.count("handoff") == 1


def test_resumed_agent_knows_the_verified_tier_and_the_cards(tmp_path):
    h = resumed_harness(tmp_path, [say(RESUME_CONTINUE, "ok")])
    agent = h.session.current_agent
    assert "HAS verified" in agent.instructions and lines.CARDS_RULE in agent.instructions
    assert "debit card ending 1111" in agent._caller_data_now(agent.chat_ctx) and "debit card ending 1111" not in agent.instructions


def test_resume_picks_the_active_agent():
    assert resumed_agent({**RECORD, "active": "lost_card"}).label == "lost_card"
    assert isinstance(resumed_agent({**RECORD, "active": "front_door"}), FrontDoor)


def test_resume_context_has_done_pending_and_no_turns():
    note = resumed_agent(RECORD).chat_ctx.items
    text = " ".join(i.text_content + i.extra.get("caller_data", "") for i in note)
    assert "froze debit card ending 1111" in text and "freeze credit card ending 2222" in text and RESUME_REASON in text
    assert [i for i in note if i.type != "message" or i.role != "system"] == []


def test_resume_does_not_refreeze_a_pending_freeze(tmp_path):
    h = resumed_harness(tmp_path, [say(RESUME_CONTINUE, "Do you still want that card frozen?")])
    assert h.allowed_actions().count("request_freeze") == 0 and "freeze_card" not in h.allowed_actions()
    assert "Do you still want that card frozen?" in h.assistant_texts()


def test_the_resume_line_is_in_the_warm_cache():
    assert RESUME_LINE in lines.fixed_lines() and FAULT_HANDOFF in lines.fixed_lines()


def test_fetch_record_retries_then_raises():
    class Counting(Down):
        tries = 0

        async def get_record(self):
            Counting.tries += 1
            raise httpx.ConnectError("down")
    with pytest.raises(httpx.ConnectError):
        asyncio.run(fetch_record(Counting(), attempts=3, delay=0))
    assert Counting.tries == 3


def test_fetch_record_does_not_retry_a_4xx():
    class Gone(Down):
        tries = 0

        async def get_record(self):
            Gone.tries += 1
            req = httpx.Request("GET", "http://x/record")
            raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(fetch_record(Gone(), attempts=3, delay=0))
    assert Gone.tries == 1


def _status_error(code, detail):
    req = httpx.Request("GET", "http://x/record")
    return httpx.HTTPStatusError(str(code), request=req, response=httpx.Response(code, json={"detail": detail}, request=req))


@pytest.mark.parametrize("code,detail", [(403, "caller sid required"), (409, "caller not joined")])
def test_fetch_record_retries_the_sid_race_once(code, detail):
    seen = []

    class Racing:
        async def get_record(self):
            seen.append(1)
            if len(seen) == 1:
                raise _status_error(code, detail)
            return RECORD
    assert asyncio.run(fetch_record(Racing(), delay=0)) == RECORD and len(seen) == 2


@pytest.mark.parametrize("code,detail", [(403, "caller sid required"), (409, "caller not joined")])
def test_fetch_record_gives_up_when_the_sid_race_repeats(code, detail):
    seen = []

    class Stuck:
        async def get_record(self):
            seen.append(1)
            raise _status_error(code, detail)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(fetch_record(Stuck(), attempts=3, delay=0))
    assert len(seen) == 2


def test_fetch_record_returns_the_first_success():
    seen = []

    class Flaky:
        async def get_record(self):
            seen.append(1)
            if len(seen) < 2:
                raise httpx.ConnectError("down")
            return RECORD
    assert asyncio.run(fetch_record(Flaky(), delay=0)) == RECORD and len(seen) == 2




@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("resume", [False, True])
def test_a_superseded_or_ended_call_exits_silently(monkeypatch, status, resume):
    ctx = run_entry(monkeypatch, state=status, metadata={"call_id": "c1", "worker_token": "t", "resume": resume})
    assert ctx.session_started is False and ctx.llm_requests == 0 and ctx.shutdown_reason
    assert "save" not in ctx.events


def test_an_ended_call_exits_silently(monkeypatch):
    ctx = run_entry(monkeypatch, state={"state": "ended"})
    assert ctx.session_started is False and ctx.shutdown_reason


def test_a_first_start_with_call_state_down_still_starts(monkeypatch):
    ctx = run_entry(monkeypatch, state=500)
    assert ctx.session_started is True


def test_a_resume_start_runs_the_resumed_agent_and_publishes_the_active_agent(monkeypatch):
    ctx = fake_job_ctx(monkeypatch, record=RECORD, metadata={"call_id": "c1", "worker_token": "t", "resume": True})
    started, attrs = [], []
    monkeypatch.setattr(agent, "resumed_agent", lambda rec: started.append(rec) or "RESUMED")

    async def set_attrs(a):
        attrs.append(a)
    ctx.room.local_participant = SimpleNamespace(set_attributes=set_attrs)

    async def go():
        await agent.entrypoint(ctx)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert started == [RECORD] and ctx.start_kwargs["agent"] == "RESUMED" and attrs == [{"synapse.agent": "lost_card"}]


def test_a_resume_that_cannot_read_the_record_tells_the_caller_and_never_resumes(monkeypatch):
    async def no_sleep(*a, **kw):
        pass
    monkeypatch.setattr("synapse.workers.resume.asyncio.sleep", no_sleep)
    ctx = run_entry(monkeypatch, record=httpx.ConnectError("down"), metadata={"call_id": "c1", "worker_token": "t", "resume": True})
    assert isinstance(ctx.start_kwargs["agent"], ResumeFailed)


def test_resume_failed_says_the_fault_line_and_hands_the_call_to_a_person(tmp_path):
    h = lost_card_harness(tmp_path, start=lambda **_: ResumeFailed(), responses=[], verified=False, active="front_door")
    h.settle()
    assert h.assistant_texts()[0] == lines.FAULT_NO_TEAM and h.llm.requests == []
    assert h.deps.fault is not None and h.deps.end_reason == ""
    assert h.allowed_actions() == ["caller_joined"]


def test_resume_failed_line_text():
    assert RESUME_LINE == "Sorry, I lost the line for a moment. I'm back."


def test_closed_report_after_a_call_state_restart_is_one_request_and_logs_the_type_only(caplog):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(404, json={"detail": "Not Found"})
    client = CallStateClient("c1", "secret-token", agent="front_door", base_url=BASE, transport=httpx.MockTransport(handler))
    with caplog.at_level("WARNING"):
        asyncio.run(report_closed(client))
    assert seen == ["/calls/c1/closed"] and "HTTPStatusError" in caplog.text
    assert "secret-token" not in caplog.text and "Not Found" not in caplog.text



class Memory:
    def __init__(self, fail=None):
        self.written, self.fail = [], fail

    async def checkpoint(self, text):
        if self.fail:
            raise self.fail
        self.written.append(text)


class Client:
    def __init__(self, done=(), pending=()):
        self.record = {"done": list(done), "pending": list(pending)}

    async def get_record(self):
        return self.record


def session_with(*turns):
    return SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role=r, text_content=t) for r, t in turns]))


def test_checkpoint_written_when_done_grows():
    client, memory = Client(), Memory()
    cp = Checkpointer(client, memory, session_with(("user", "freeze it"), ("assistant", "done")))

    async def go():
        await cp.maybe()
        assert memory.written == []
        client.record["done"].append("froze debit card ending 1111")
        await cp.maybe()
        await cp.maybe()
    asyncio.run(go())
    assert len(memory.written) == 1 and "user: freeze it" in memory.written[0] and "froze debit card" in memory.written[0]


def test_checkpoint_follows_a_change_when_the_done_list_is_full():
    client, memory = Client(done=["a"]), Memory()
    cp = Checkpointer(client, memory, session_with(("user", "x")))

    async def go():
        await cp.maybe()
        client.record["done"] = ["b"]
        await cp.maybe()
    asyncio.run(go())
    assert len(memory.written) == 2


def test_checkpoint_failure_is_swallowed(caplog):
    cp = Checkpointer(Client(done=["x"]), Memory(fail=ConnectionError("secret caller words")), session_with(("user", "hi")))
    with caplog.at_level("WARNING"):
        asyncio.run(cp.maybe())
    assert "ConnectionError" in caplog.text and "secret caller words" not in caplog.text


def test_checkpoint_text_is_masked():
    memory = Memory()
    token, card = "tok-fake-secret-123", "4111 1111 1111 1111"
    cp = Checkpointer(Client(done=["froze debit card ending 1111"]), memory,
                      session_with(("user", f"my pin is 4821, the card is {card}, number 4111111111111111"),
                                   ("assistant", "and the last four one one one one"), ("user", token)))
    asyncio.run(cp.maybe())
    text = memory.written[0]
    assert "4821" not in text and "4111" not in text and "1111" not in text and "one one one one" not in text


def test_checkpoint_carries_the_text_from_before_the_resume():
    memory = Memory()

    async def go():
        cp = Checkpointer(Client(done=["x"]), memory, session_with(("user", "later")),
                          prefix=asyncio.ensure_future(asyncio.sleep(0, "before\n" + MARKER)))
        await cp.maybe()
    asyncio.run(go())
    assert memory.written[0].startswith("before\n" + MARKER) and "user: later" in memory.written[0]


def test_checkpoint_stays_under_the_service_limit():
    memory = Memory()
    asyncio.run(Checkpointer(Client(done=["x"]), memory, session_with(("user", "word " * 40_000))).maybe())
    assert len(memory.written[0]) <= 50_000


def test_the_entrypoint_checkpoints_in_the_background_and_finish_cancels_it(monkeypatch):
    ctx = fake_job_ctx(monkeypatch, record={"done": ["x"], "pending": []})

    async def go():
        await agent.entrypoint(ctx)
        item = SimpleNamespace(item=SimpleNamespace(type="message", role="assistant", metrics=None, text_content="hi"))
        ctx.session.handlers["conversation_item_added"](item)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert len(ctx.checkpoints) == 1


def test_a_checkpoint_still_running_at_finish_is_cancelled(monkeypatch):
    ctx = fake_job_ctx(monkeypatch, record={"done": ["x"], "pending": []}, checkpoint_hangs=True)

    async def go():
        await agent.entrypoint(ctx)
        item = SimpleNamespace(item=SimpleNamespace(type="message", role="assistant", metrics=None, text_content="hi"))
        ctx.session.handlers["conversation_item_added"](item)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
        await asyncio.sleep(0.01)
    asyncio.run(go())
    assert ctx.checkpoint_cancelled is True and ctx.checkpoints == []



def test_resumed_transcript_prepends_checkpoint():
    class M:
        async def get_checkpoint(self):
            return "A"
    out = asyncio.run(full_transcript(M(), "B", True))
    assert out.index("A") < out.index(MARKER) < out.index("B")
    assert asyncio.run(full_transcript(M(), "B", False)) == "B"


def test_resumed_transcript_without_a_checkpoint_keeps_the_marker():
    class M:
        async def get_checkpoint(self):
            raise ConnectionError("down")
    assert asyncio.run(full_transcript(M(), "B", True)) == f"{MARKER}\nB"


@pytest.mark.parametrize("status", [403, 404])
def test_no_checkpoint_in_memory_is_not_a_failed_read(caplog, status):
    """D1: memory keeps checkpoints for verified callers only (403 for an unverified one) and 404 when none was written."""
    class M:
        call_id = "c1"

        async def get_checkpoint(self):
            req = httpx.Request("GET", "http://memory/calls/c1/checkpoint")
            raise httpx.HTTPStatusError("no", request=req, response=httpx.Response(status, request=req))
    with caplog.at_level("INFO", logger="synapse.workers.resume"):
        assert asyncio.run(full_transcript(M(), "B", True)) == f"{MARKER}\nB"
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert "no checkpoint" in caplog.text


def test_the_save_at_close_has_the_checkpoint_the_marker_and_its_own_lines(monkeypatch):
    ctx = fake_job_ctx(monkeypatch, record=RECORD, checkpoint_text="user: before the drop",
                       metadata={"call_id": "c1", "worker_token": "t", "resume": True})
    monkeypatch.setattr(agent, "resumed_agent", lambda rec: "RESUMED")

    async def go():
        await agent.entrypoint(ctx)
        ctx.session.handlers["close"](None)
        await asyncio.sleep(0.01)
        await run_shutdown(ctx)
    asyncio.run(go())
    assert ctx.save_kwargs == {"prefix": f"user: before the drop\n{MARKER}", "ledger": ctx.save_kwargs["ledger"]}


def test_a_first_start_saves_without_a_prefix(monkeypatch):
    ctx = run_entry(monkeypatch)
    assert set(ctx.save_kwargs) == {"ledger"}


def test_save_call_memory_puts_the_prefix_first_and_masks_all_of_it():
    box = []

    class Mem:
        call_id = "c1"

        async def save(self, kind, text):
            box.append(text)
            raise RuntimeError
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role="user", text_content="my pin is 4821")]))
    asyncio.run(save_call_memory(session, Mem(), prefix="assistant: earlier\n" + MARKER))
    assert box[0].startswith("assistant: earlier\n" + MARKER + "\nuser: my pin") and "4821" not in box[0]



def test_memory_client_checkpoint_calls():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.content))
        if request.method == "GET":
            return httpx.Response(404 if len(seen) == 1 else 200, json={"text": "T"})
        return httpx.Response(200, json={"saved": True})
    m = MemoryClient("c1", "t", agent="front_door", base_url=BASE, transport=httpx.MockTransport(handler))

    async def go():
        assert await m.get_checkpoint() is None
        assert await m.get_checkpoint() == "T"
        await m.checkpoint("body")
    asyncio.run(go())
    assert [s[:2] for s in seen] == [("GET", "/calls/c1/checkpoint")] * 2 + [("PUT", "/calls/c1/checkpoint")]
    assert json.loads(seen[2][2]) == {"text": "body"}


def test_memory_client_checkpoint_carries_the_callers_sid():
    """Call 892746ef: without the sid, call-state refused memory's state read once a caller had joined (403), so no
    checkpoint was written and a resumed call lost what was said before."""
    seen = []

    def handler(request):
        seen.append(request.headers.get("X-Caller-Sid"))
        return httpx.Response(200, json={"text": "T", "saved": True})
    m = MemoryClient("c1", "t", agent="front_door", base_url=BASE, transport=httpx.MockTransport(handler),
                     caller_sid=lambda: "PA_caller")

    async def go():
        await m.checkpoint("body")
        await m.get_checkpoint()
    asyncio.run(go())
    assert seen == ["PA_caller", "PA_caller"]



def lister_rig(tmp_path):
    rig = Rig(tmp_path)
    rig.lister.set(rig.cid)
    rig.tick(0)
    return rig


def crash_and_resume(rig, responses):
    """The dead agent's worker is gone: the watcher redispatches; the new worker resumes from the record. Returns the
    rows the resumed agent added to the audit and what the model was sent."""
    rig.lister.set(rig.cid, agent=False)
    rig.tick(1)
    rig.tick(11.1)
    meta = rig.meta()
    assert meta["resume"] is True
    before = len(rig.rows())
    llm = FakeLLM(responses)

    async def go():
        transport = httpx.ASGITransport(app=rig.app)
        client = CallStateClient(rig.cid, meta["worker_token"], agent="front_door", base_url=BASE, transport=transport)
        try:
            client.caller_sid = SID
            await client.caller_joined(client.caller_sid)
            record = await fetch_record(client)
            session = AgentSession(llm=llm, userdata=CallDeps(rig.cid, client, FakeMemory()))
            replied = asyncio.Event()
            session.on("conversation_item_added", lambda ev: llm.requests and ev.item.role == "assistant" and replied.set())
            await session.start(agent=resumed_agent(record))
            await asyncio.wait_for(replied.wait(), 30)
            texts = [i.text_content for i in session.history.items if i.type == "message" and i.role == "assistant"]
            await session.aclose()
            return texts
        finally:
            await client.aclose()
    texts = asyncio.run(go())
    return texts, [r for r in rig.rows()[before:] if r["action"] not in ("caller_joined", "caller_rejoined")], llm


def test_a_resumed_agent_does_not_freeze_what_the_dead_agent_was_asking(tmp_path):
    rig = lister_rig(tmp_path)
    to_lost_card(rig.app, rig.call)
    assert action(rig.app, rig.call, "request_freeze").status_code == 200
    assert action(rig.app, rig.call, "confirm_freeze").status_code == 200
    texts, rows, llm = crash_and_resume(rig, [say(RESUME_CONTINUE, "Do you still want that card frozen?")])
    assert texts == [RESUME_LINE, "Do you still want that card frozen?"]
    assert {r["action"] for r in rows if r["outcome"] == "allowed"} <= {"list_cards"}
    assert not [r for r in rig.rows() if r["action"] == "freeze_card" and r["outcome"] == "allowed"]
    assert "pending" in json.dumps([i.text_content for i in llm.requests[-1].items if i.type == "message"]).lower()


def test_a_freeze_done_before_the_crash_is_in_the_note_and_is_not_repeated(tmp_path):
    rig = lister_rig(tmp_path)
    to_lost_card(rig.app, rig.call)
    for name in ("request_freeze", "confirm_freeze", "freeze_card"):
        assert action(rig.app, rig.call, name).status_code == 200
    done = rig.app.state.calls[rig.cid]["record"].done
    assert done
    texts, rows, llm = crash_and_resume(rig, [say(RESUME_CONTINUE, "Your card was frozen. What else?")])
    sent = " ".join(i.text_content for i in llm.requests[-1].items if i.type == "message")
    assert all(d in sent for d in done)
    assert {r["action"] for r in rows if r["outcome"] == "allowed"} <= {"list_cards"}


def test_no_checkpoint_is_written_once_the_call_is_forgotten():
    client, memory = Client(done=["a"]), Memory()
    session = session_with(("user", "x"))
    session.userdata = SimpleNamespace(forgotten=False)
    cp = Checkpointer(client, memory, session)

    async def go():
        await cp.maybe()
        session.userdata.forgotten = True
        client.record["done"].append("b")
        await cp.maybe()
    asyncio.run(go())
    assert len(memory.written) == 1


def test_no_checkpoint_is_written_when_the_forget_finishes_while_the_turn_is_reading():
    memory, session = Memory(), session_with(("user", "x"))
    session.userdata = SimpleNamespace(forgotten=False)

    async def go():
        async def slow_prefix():
            session.userdata.forgotten = True
            return "before the drop"
        await Checkpointer(Client(done=["a"]), memory, session, prefix=asyncio.ensure_future(slow_prefix())).maybe()
    asyncio.run(go())
    assert memory.written == []


def test_a_pending_change_alone_writes_a_checkpoint():
    client, memory = Client(done=["a"]), Memory()
    cp = Checkpointer(client, memory, session_with(("user", "x")))

    async def go():
        await cp.maybe()
        client.record["pending"] = ["freeze the card"]
        await cp.maybe()
    asyncio.run(go())
    assert len(memory.written) == 2 and "pending: freeze the card" in memory.written[1]


def test_two_overlapping_checkpoints_write_once_and_in_order():
    client, memory = Client(done=["a"]), Memory()
    gate, order = asyncio.Event(), []

    class Slow(Memory):
        async def checkpoint(self, text):
            order.append("start")
            await gate.wait()
            order.append("end")
            self.written.append(text)
    memory = Slow()
    cp = Checkpointer(client, memory, session_with(("user", "x")))

    async def go():
        a, b = asyncio.create_task(cp.maybe()), asyncio.create_task(cp.maybe())
        await asyncio.sleep(0.05)
        gate.set()
        await asyncio.gather(a, b)
    asyncio.run(go())
    assert order == ["start", "end"] and len(memory.written) == 1

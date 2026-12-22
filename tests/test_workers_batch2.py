"""Worker findings from the batch-2 code review: the transcript tail survives a shutdown, a knowledge timeout is not retried."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from session_harness import fake_job_ctx, run_shutdown

from synapse.workers import agent, knowledge
from synapse.workers.knowledge_client import KnowledgeClient, KnowledgeUnavailable


def test_lines_queued_at_shutdown_are_posted_before_the_poster_is_cancelled(monkeypatch):
    async def go():
        ctx = fake_job_ctx(monkeypatch)
        ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "voice"})
        await agent.entrypoint(ctx)
        fire = ctx.session.handlers["conversation_item_added"]
        for n, role in enumerate(("user", "assistant")):
            fire(SimpleNamespace(item=SimpleNamespace(id=f"i{n}", type="message", role=role, text_content=f"last words {n}", metrics={})))
        await run_shutdown(ctx)  # the caller hung up before the poster ran
        return ctx
    ctx = asyncio.run(go())
    assert [t for _, t, _ in ctx.lines] == ["last words 0", "last words 1"]


def test_a_knowledge_read_timeout_is_not_retried():
    attempts = []

    def slow(request):
        attempts.append(1)
        raise httpx.ReadTimeout("slow")
    client = KnowledgeClient("c1", "tok", agent="a", base_url="http://k", transport=httpx.MockTransport(slow))
    with pytest.raises(KnowledgeUnavailable):
        asyncio.run(client.search("fees"))
    assert len(attempts) == 1  # a retry only delays the caller's fixed line

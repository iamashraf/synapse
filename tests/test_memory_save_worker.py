"""The worker's hang-up save to the memory service: memory keeps calls of verified callers only, so its 403 "caller not
verified" is the policy working, not a failed save. Any other refusal is still an error."""
import asyncio
import logging
from types import SimpleNamespace

import httpx

from synapse.workers import common
from synapse.workers.common import MemoryClient, save_call_memory


def _save(monkeypatch, status, detail):
    rows = []
    monkeypatch.setattr(common, "audit_rows", lambda cid, agent, r, *a, **k: rows.extend(r))
    transport = httpx.MockTransport(lambda req: httpx.Response(status, json={"detail": detail}))
    memory = MemoryClient("c1", "tok", agent="voice", base_url="http://memory", transport=transport)
    session = SimpleNamespace(history=SimpleNamespace(messages=lambda: [SimpleNamespace(role="user", text_content="hi")]))
    asyncio.run(save_call_memory(session, memory))
    return rows


def test_an_unverified_call_is_not_saved_and_is_no_error(monkeypatch, caplog):
    with caplog.at_level(logging.INFO, logger=common.log.name):
        rows = _save(monkeypatch, 403, "caller not verified")
    assert rows == []
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_any_other_refusal_is_still_an_error(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger=common.log.name):
        rows = _save(monkeypatch, 403, "call refused")
    assert rows == [("memory.save", "error", "memory_transcript")]
    assert any("transcript not saved" in r.getMessage() for r in caplog.records)

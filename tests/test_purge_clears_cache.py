"""A purge clears the consumer's answer cache before it is acknowledged: the same question asked again inside the cache's 60 s reaches the provider."""
import asyncio

import httpx
import pytest
from purge_fakes import PurgeFake
from purge_harness import PurgeHarness
from test_ground_evidence import ASK, answer, item
from test_knowledge_documents import READ, TOKEN, State

from synapse.knowledge.app import create_app
from synapse.knowledge.ground import router as gr
from synapse.knowledge.ground.client import GroundClient
from synapse.knowledge.ground.config import Route
from synapse.knowledge.settings import RetrievalSettings
from synapse.redteam.ground_fakes import count_words

DOC = "runbook-v1"
TEXT = "A wire costs twelve pounds."


class Reply:
    """A provider that counts its searches and answers with whatever `body` is now."""

    def __init__(self, name, body):
        self.body, self.calls = body, 0
        self.provider = gr.RemoteProvider(name, GroundClient("http://x.local", "t", transport=httpx.MockTransport(self.handle)), judges=True)

    def handle(self, request):
        if request.url.path == "/v1/capabilities":
            return httpx.Response(200, json={"contract": "0.1.0", "provider": {"name": "x", "version": "1"}, "provenance": "quotable", "tags": ["fees"],
                                             "limits": {"max_query_chars": 300}})
        self.calls += 1
        return httpx.Response(200, json=self.body)


@pytest.fixture
def svc(tmp_path):
    fake = PurgeFake()
    h = PurgeHarness(tmp_path, fake)
    h.approve(DOC, body=TEXT)
    h.commit([DOC])
    a, b = Reply("a", answer(item(TEXT, doc=DOC))), Reply("b", answer(item(TEXT, doc=DOC)))
    ground = gr.GroundRouter({"a": a.provider, "b": b.provider}, [Route(name="r", tags=["fees"], primary="a"), Route(name="general", primary="b")], verify="log")
    create_app(ground, count_words, callstate=State(), read_token=READ, write_token=TOKEN, docstore=h.store, sync=h.engine, purge=h.purge)
    yield h, ground, a, b
    h.close()
    fake.close()


def search(ground, ask=ASK):
    return asyncio.run(ground.search(ask, 3.0))


def purge(h):
    h.withdraw(DOC)
    h.commit([DOC])
    h.purge.request(DOC, "pr-00000001", "retention", "owner", "aud-1")


def test_the_same_question_after_a_purge_is_not_served_from_the_cache(svc):
    h, ground, a, _ = svc
    assert search(ground).by == "a" and search(ground).by == "cache" and a.calls == 1
    a.body = answer(status="none")   # what the provider says once the document is gone
    purge(h)
    assert not ground._cache
    served = search(ground)
    assert served.by == "a" and served.result.status == "not_in_context" and a.calls == 2


def test_another_providers_answers_are_cleared_too_the_cache_is_not_kept_per_provider(svc):
    h, ground, a, b = svc
    search(ground)
    search(ground, gr.Ask("what else", "unverified", None, "shared", RetrievalSettings(), ""))
    assert {k[0] for k in ground._cache} == {"a", "b"}
    purge(h)
    assert not ground._cache

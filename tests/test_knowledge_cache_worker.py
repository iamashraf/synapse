"""The worker asks for and serves a cached answer only on a turn with no caller data and no tool result."""
from livekit.agents import llm
from test_knowledge_agents import Q, SWIFT, SWIFT_P, FakeKnowledge, kharness

from synapse.workers.base import INSTRUCTIONS_ID
from synapse.workers.knowledge import cacheable

CACHED = {**SWIFT, "cached": {"spoken": "A SWIFT payment costs £15.", "cited": [SWIFT_P["passage_id"]]}}


def ctx(*items) -> llm.ChatContext:
    c = llm.ChatContext.empty()
    c.items.append(llm.ChatMessage(id=INSTRUCTIONS_ID, role="system", content=["base"]))
    c.items.extend(items)
    c.add_message(role="user", content=Q, id="q")
    return c


def test_only_a_clean_first_question_is_cacheable():
    at = lambda c: len(c.items) - 1
    msg = lambda role, text: llm.ChatMessage(role=role, content=[text])
    assert cacheable(ctx(), at(ctx()), "base", "base", Q)
    for c in (ctx(msg("user", "my name is Priya")), ctx(msg("system", "The caller is now verified")),
              ctx(llm.FunctionCallOutput(call_id="1", name="get_balance", output="£4,210", is_error=False))):
        assert not cacheable(c, at(c), "base", "base", Q)
    assert not cacheable(ctx(), 1, "base plus caller facts", "base", Q)


def test_a_hit_is_spoken_without_the_model_and_marked(tmp_path):
    h = kharness(tmp_path, knowledge=FakeKnowledge({Q: CACHED}), responses=[])
    h.run(Q)
    assert b'"cache_key"' in h.knowledge.requests[0].content
    h.run("thank you")  # the next turn posts the record
    h.close()
    r = h.knowledge.records[0]
    assert (r["cache"], r["status"], r["spoken"], r["model_calls"], r["cache_key"]) == ("hit", "cited", "A SWIFT payment costs £15.", 0, None)

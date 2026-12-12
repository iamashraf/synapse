"""The worker asks for and serves a cached answer only on a turn with no caller data and no tool result."""
from livekit.agents import llm
from test_knowledge_agents import Q, SWIFT, SWIFT_P, FakeKnowledge, kharness

from synapse.workers.base import INSTRUCTIONS_ID
from synapse.workers.knowledge import cacheable
from synapse.workers.lines import CONTINUE

CACHED = {**SWIFT, "cached": {"spoken": "A SWIFT payment costs £15.", "cited": [SWIFT_P["passage_id"]], "source": "c" * 32}}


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
    assert r["cache_source"] == "c" * 32  # a review of this record can evict the answer it served


HANDED = {"intent": "", "facts": {}, "done": [], "pending": [], "tier": "unverified", "active": "general_help", "hops": 1, "summary": ""}


def handed(**record) -> llm.ChatContext:
    """The context the knowledge agent starts with after front_door hands the call over, then the caller's question."""
    from synapse.workers.handoff import handoff_context
    h = llm.ChatContext.empty()
    h.add_message(role="assistant", content="Hello, how can I help?")
    h.items.append(llm.AgentHandoff(old_agent_id="front_door", new_agent_id="general_help"))
    c = handoff_context(h, {**HANDED, **record}, "front_door sent the caller to general_help", dst="general_help")
    c.items.insert(0, llm.ChatMessage(id=INSTRUCTIONS_ID, role="system", content=["base"]))
    c.add_message(role="user", content=Q, id="q")
    return c


def test_a_handoff_note_with_no_caller_data_keeps_the_answer_cacheable_and_any_caller_data_does_not():
    c = handed()
    assert cacheable(c, len(c.items) - 1, "base", "base", Q)
    for record in ({"tier": "voice_verified"}, {"facts": {"card": "debit card"}}, {"done": ["froze card"]},
                   {"pending": ["order card"]}, {"summary": "The caller Priya asked about her card."}):
        c = handed(**record)
        assert not cacheable(c, len(c.items) - 1, "base", "base", Q), record
        c.add_message(role="system", content=[CONTINUE])  # the handoff's reply instruction does not clear caller data
        assert not cacheable(c, len(c.items) - 2, "base", "base", Q), record


def test_a_question_asked_before_a_handoff_is_served_from_the_cache_after_it(tmp_path):
    """front_door hands an unverified caller to general_help; the reply the handoff asks for (generate_reply with
    lines.CONTINUE, a system message the library adds to the request) is still a clean first question."""
    from seed_agents import FrontDoor
    from fake_llm import call
    from synapse.studio.load_agent import load_agent
    h = kharness(tmp_path, knowledge=FakeKnowledge({Q: CACHED}), start=FrontDoor, active="front_door",
                 responses=[call(Q, "transfer", target="general_help")])
    h.deps.knowledge = h.knowledge.client(h.call_id, "front_door")
    h.run(Q)
    h.run("thank you")
    h.close()
    r = next(r for r in h.knowledge.records if r["agent"] == "general_help")
    assert (r["cache"], r["status"], r["spoken"], r["model_calls"]) == ("hit", "cited", "A SWIFT payment costs £15.", 0)

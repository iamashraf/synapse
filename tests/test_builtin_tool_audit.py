"""end_call and search_knowledge write one tools.call audit row per call on the worker's chain, as connector tools do:
a closed outcome code and the tool as the resource, never the query or any caller text. Scripted model, no Claude."""
from fake_llm import call, say
from session_harness import harness
from test_knowledge_agents import Q, SWIFT, SWIFT_P, kharness, tool_out

from synapse.workers import closing, knowledge_client, knowledge_search

DONE = "That's all, thanks."


def capture(monkeypatch, module):
    rows = []
    monkeypatch.setattr(module, "audit_rows", lambda call_id, agent, r, resource=None: rows.extend((*x, resource) for x in r))
    return rows


def test_end_call_writes_an_ok_row(tmp_path, monkeypatch):
    rows = capture(monkeypatch, closing)
    h = harness(tmp_path, responses=[call(DONE, "end_call")])
    h.run(DONE)
    assert rows == [("tools.call", "success", "tool_ok", "tool:end_call")]


def test_an_end_call_refused_writes_a_denied_row(tmp_path, monkeypatch):
    rows = capture(monkeypatch, closing)
    h = harness(tmp_path, responses=[call(DONE, "end_call"), say(closing.REFUSED, "Anything else?")], channel="chat")
    h.run(DONE)
    assert rows == [("tools.call", "refused", "tool_denied", "tool:end_call")]


def test_a_search_writes_an_ok_row_without_the_query(tmp_path, monkeypatch):
    rows = capture(monkeypatch, knowledge_search)
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[call(Q, "search_knowledge", query=Q),
                                                            say(tool_out(SWIFT_P), "A SWIFT payment costs £15 [1].")])
    h.run(Q)
    assert rows == [("tools.call", "success", "tool_ok", "tool:search_knowledge")]
    assert Q not in repr(rows)


def test_an_empty_query_writes_bad_params(tmp_path, monkeypatch):
    rows = capture(monkeypatch, knowledge_search)
    h = kharness(tmp_path, knowledge={}, responses=[call(Q, "search_knowledge", query="   "), say(knowledge_search.EMPTY_QUERY, "Sorry?")])
    h.run(Q)
    assert rows == [("tools.call", "refused", "tool_bad_params", "tool:search_knowledge")]


def test_a_search_with_no_knowledge_service_writes_unavailable(tmp_path, monkeypatch):
    rows = capture(monkeypatch, knowledge_search)
    h = kharness(tmp_path, knowledge={Q: SWIFT}, responses=[call(Q, "search_knowledge", query="fee list")])
    plain = h.deps.knowledge.search

    async def down(q, **kw):
        if q == "fee list":
            raise knowledge_client.KnowledgeUnavailable("down")
        return await plain(q, **kw)
    h.deps.knowledge.search = down
    h.run(Q)
    assert rows == [("tools.call", "error", "tool_unavailable", "tool:search_knowledge")]

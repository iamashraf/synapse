"""Owner decision 2026-12-06: a tool's result leaves for Langfuse only when its ToolSpec (or, for a connector tool, the owner's
connector file) says data_class public. A customer-data tool, an unknown tool and a result with no tool name are withheld, wherever the result rides: the tool
span (lk.pii.function_tool.output, gen_ai.tool.call.result) and the next model request's history (gen_ai.input.messages,
lk.pii.chat_ctx)."""
import json

from fake_llm import call, say
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from session_harness import harness
from test_trace_masking import CardsWithNumber, cards_out, exported_text, provider  # noqa: F401 (provider is a fixture)

from synapse.tracing import WITHHELD, MaskingExporter
from synapse.workers.lost_card import LostCard

OUT = "lk.pii.function_tool.output"
RESULT = "gen_ai.tool.call.result"


def exported(attrs: dict) -> dict:
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with p.get_tracer("t").start_as_current_span("function_tool", attributes=attrs):
        pass
    return dict(inner.get_finished_spans()[0].attributes)


def tool_span(name: str | None) -> dict:
    return exported({**({"lk.function_tool.name": name} if name else {}), OUT: "cards: debit, active", RESULT: '"cards: debit, active"'})


def test_a_customer_data_tool_result_is_withheld():
    got = tool_span("list_cards")
    assert got[OUT] == WITHHELD and got[RESULT] == WITHHELD and got["lk.function_tool.name"] == "list_cards"


def test_a_public_tool_result_is_kept():
    got = tool_span("search_knowledge")
    assert got[OUT] == "cards: debit, active" and "cards: debit" in got[RESULT]


def test_unknown_control_and_nameless_tools_are_withheld():
    for name in ("step_refused", "transfer", "lookup_crm", "made_up", None):
        got = tool_span(name)
        assert got[OUT] == WITHHELD and got[RESULT] == WITHHELD, name


def test_history_keeps_text_and_public_results_and_withholds_the_rest():
    messages = [
        {"role": "user", "parts": [{"type": "text", "content": "what are my cards and the fee?"}]},
        {"role": "assistant", "parts": [{"type": "tool_call", "id": "c1", "name": "list_cards", "arguments": {}},
                                        {"type": "tool_call", "id": "c2", "name": "search_knowledge", "arguments": {"query": "fee"}}]},
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "c1", "response": "debit, active"},  # no name: from c1
                                   {"type": "tool_call_response", "id": "c2", "name": "search_knowledge", "response": "fee is low"},
                                   {"type": "tool_call_response", "id": "c9", "response": "orphan"}]}]  # no call: unknown
    got = json.loads(exported({"gen_ai.input.messages": json.dumps(messages)})["gen_ai.input.messages"])
    assert got[0]["parts"][0]["content"] == "what are my cards and the fee?"
    assert [p["response"] for p in got[2]["parts"]] == [WITHHELD, "fee is low", WITHHELD]
    assert got[1]["parts"][1]["arguments"] == {"query": "fee"}  # arguments follow the transcript policy, unchanged here


def test_chat_ctx_withholds_customer_results():
    ctx = {"items": [{"type": "message", "role": "user", "content": ["my cards"]},
                     {"type": "function_call", "call_id": "c1", "name": "list_cards", "arguments": "{}"},
                     {"type": "function_call_output", "call_id": "c1", "name": "", "output": "debit, active", "is_error": False},
                     {"type": "function_call_output", "call_id": "c2", "name": "search_knowledge", "output": "fee is low", "is_error": False}]}
    got = json.loads(exported({"lk.pii.chat_ctx": json.dumps(ctx)})["lk.pii.chat_ctx"])
    assert got["items"][0]["content"] == ["my cards"]
    assert [i["output"] for i in got["items"][2:]] == [WITHHELD, "fee is low"]


def test_history_that_does_not_parse_but_holds_a_result_is_withheld_whole():
    cut = '[{"role": "tool", "parts": [{"type": "tool_call_response", "id": "c1", "response": "debit, act'
    assert exported({"gen_ai.input.messages": cut})["gen_ai.input.messages"] == WITHHELD
    plain = '[{"role": "user", "parts": [{"type": "text", "content": "hi'  # no result in it: masked as text, as before
    assert exported({"gen_ai.input.messages": plain})["gen_ai.input.messages"] != WITHHELD


def test_a_real_turn_exports_no_cards_result(tmp_path, provider):  # noqa: F811
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True, client=CardsWithNumber("plus"),
                responses=[call("my cards please", "list_cards"), say(cards_out("plus"), "You have one debit card.")])
    h.run("my cards please")
    provider.force_flush()
    text = exported_text(provider.inner.get_finished_spans())
    assert "my cards please" in text and "You have one debit card." in text  # content still exported
    assert "card-1: debit plus" not in text and WITHHELD in text


def test_a_connector_tool_result_is_kept_only_while_its_connector_is_declared_public(tmp_path, monkeypatch):
    # the owner's data_class is the classification: a tool's connector never changes (the console has no re-point and no
    # delete), and the worker, the one process that runs the tool, tells the exporter from the owner's file at each offer
    from synapse.workers import connector_tools
    from test_connector_tools import move, setup
    assert tool_span("lookup_crm")[OUT] == WITHHELD  # nothing offered yet: unknown
    (tmp_path / "pub").mkdir()
    (tmp_path / "cust").mkdir()
    w, env = setup(tmp_path / "pub", monkeypatch, percent=100, data_class="public", min_tier="unverified")
    move(env, "approve", "canary", "activate")
    assert [t.id for t in connector_tools.offered(connector_tools.runtime("c1", None), "c1")] == ["lookup_crm"]
    assert tool_span("lookup_crm")[OUT] == "cards: debit, active"
    w, env = setup(tmp_path / "cust", monkeypatch, percent=100)  # the same name on a customer-data connector
    move(env, "approve", "canary", "activate")
    connector_tools.offered(connector_tools.runtime("c1", None), "c1")
    assert tool_span("lookup_crm")[OUT] == WITHHELD

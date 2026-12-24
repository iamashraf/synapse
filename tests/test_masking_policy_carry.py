"""A deployment's caller-data policy (its own cues and id words) reaches the stored and traced text of its calls, not only the
worker's screen: the call-state transcript, the answer record and the trace export each mask with the call's policy words."""
import logging
from types import SimpleNamespace

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from synapse import tracing
from synapse.callstate.studiopin import call_vocab
from synapse.callstate.transcript import add_line, update_line
from synapse.guard.vocab import compile_vocab, default_policy
from synapse.workers.common import remember_policy

# an invented class of caller data: a loyalty number, cued by its own words
LOYALTY = {**default_policy(), "cues": [*default_policy()["cues"], "loyalty number"], "id_words": [*default_policy()["id_words"], "loyalty"]}
VOCAB = compile_vocab(LOYALTY)
SAID = "my loyalty number is 482"
MASKED = "my loyalty number is [number withheld]"


def pinned_call(policy, active="a"):
    return {"id": "c1", "record": SimpleNamespace(active=active),
            "flow": {"studio": {"agents": {"a": {"sensitivity": {"policy": policy}}}}}}


def test_the_fixture_is_masked_only_under_the_deployment_policy():
    assert add_line([], "caller", SAID, 0, "t", call_id="d0")["text"] == SAID  # the default leaves a three digit run
    assert add_line([], "caller", SAID, 0, "t", call_id="d1", vocab=VOCAB)["text"] == MASKED


def test_call_state_resolves_the_pinned_policy_of_the_call():
    assert call_vocab(pinned_call(LOYALTY)) == VOCAB
    assert call_vocab(pinned_call(LOYALTY, active="not_pinned")) == VOCAB  # every pin of a call carries the one policy
    assert call_vocab(pinned_call(None)) is None
    assert call_vocab({"id": "c2", "record": SimpleNamespace(active="a")}) is None


def test_an_unresolvable_policy_falls_back_to_the_default_and_says_so(caplog):
    with caplog.at_level(logging.ERROR):
        assert call_vocab(pinned_call({"cues": "not a policy"})) is None
    assert any("default" in r.getMessage() and r.levelno == logging.ERROR for r in caplog.records)


def test_a_stored_line_and_its_update_use_the_call_policy():
    lines = []
    add_line(lines, "caller", "my loyalty", 0, "t", final=False, call_id="t1", vocab=VOCAB)
    assert update_line(lines, 0, SAID, True, call_id="t1", vocab=VOCAB) == "updated"
    assert lines[0]["text"] == MASKED


def test_the_transcript_route_masks_with_the_call_policy():
    from test_callstate_transcript_routes import WORKER, make, post
    client, call = make()
    call.update(pinned_call(LOYALTY), id="c1")
    assert post(client, {"who": "caller", "text": SAID, "seq": 0}).status_code == 204
    assert call["transcript"][0]["text"] == MASKED


def test_an_inbound_chat_row_uses_the_call_policy(tmp_path):
    from test_callstate_chat_inbound import chat_call
    from test_callstate_store import make_app
    app = make_app(tmp_path)
    call = chat_call(app)
    app.state.calls[call["call_id"]].update({"flow": pinned_call(LOYALTY)["flow"]})
    app.state.store.add_inbound_chat(call["call_id"], SAID)
    assert app.state.store.conn.execute("SELECT text FROM chat_inbound").fetchone()[0] == MASKED


def test_two_call_state_calls_each_mask_with_their_own_policy(tmp_path):
    from test_callstate_chat_inbound import chat_call
    from test_callstate_store import make_app
    app = make_app(tmp_path)
    pinned, plain = chat_call(app), chat_call(app)
    app.state.calls[pinned["call_id"]].update({"flow": pinned_call(LOYALTY)["flow"]})
    for c in (pinned, plain, pinned):
        app.state.store.add_inbound_chat(c["call_id"], SAID)
    rows = app.state.store.conn.execute("SELECT call_id, text FROM chat_inbound ORDER BY id").fetchall()
    assert rows == [(pinned["call_id"], MASKED), (plain["call_id"], SAID), (pinned["call_id"], MASKED)]


def test_the_worker_screen_masks_with_the_remembered_policy():
    from synapse.guard import mask_display
    from synapse.workers.common import call_vocab as worker_vocab
    deps = SimpleNamespace(call_id="w1")
    remember_policy(deps, "standard", (), VOCAB, "v9")
    assert mask_display(SAID, vocab=worker_vocab(deps)) == MASKED
    remember_policy(SimpleNamespace(), "standard", (), VOCAB, "v9")  # a stand-in deps with no call id: kept off the trace map
    assert "" not in tracing._CALL_VOCAB


def test_the_answer_record_masks_the_question_with_the_call_policy(tmp_path):
    from fake_llm import say as llm_say
    from test_knowledge_agents import SWIFT, kharness
    from test_knowledge_no_answer import Scripted, record
    q = f"{SAID}, how much is a SWIFT payment"
    h = kharness(tmp_path, knowledge={q: SWIFT}, llm=Scripted(["ok"], [llm_say(q, "A SWIFT payment costs fifteen pounds.")]))
    h.session.current_agent.vocab = VOCAB  # the agent's pinned policy, remembered for the call at its turn
    h.run(q)
    assert "482" not in record(h)["question"] and "loyalty number is [number withheld]" in record(h)["question"]


def _export(spans_by_call):
    """Every span through one MaskingExporter.export call: the calls share a batch, as under the BatchSpanProcessor."""
    raw, inner = InMemorySpanExporter(), InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(raw))
    t = p.get_tracer("t")
    for cid, text in spans_by_call:
        with t.start_as_current_span("s", attributes={"langfuse.session.id": cid, "lk.user_input": text}):
            pass
    tracing.MaskingExporter(inner).export(raw.get_finished_spans())
    assert tracing._VOCAB.get() is None  # the exporter leaves no call's words behind
    return {s.attributes["langfuse.session.id"]: s.attributes["lk.user_input"] for s in inner.get_finished_spans()}


def test_the_trace_export_masks_with_each_call_policy_and_two_calls_do_not_share_one():
    remember_policy(SimpleNamespace(call_id="ta"), "standard", (), VOCAB, "v9")
    remember_policy(SimpleNamespace(call_id="tb"), "standard", (), None, "")
    got = _export([("ta", SAID), ("tb", SAID), ("tc", SAID)])  # tc: a call this process holds no policy for
    assert got == {"ta": MASKED, "tb": SAID, "tc": SAID}


def test_a_json_key_the_policy_names_withholds_every_number_under_it():
    remember_policy(SimpleNamespace(call_id="tj"), "standard", (), VOCAB, "v9")
    got = _export([("tj", '{"loyalty number": 482}'), ("tk", '{"loyalty number": 482}')])
    assert "482" not in got["tj"] and "482" in got["tk"]


# a pinned policy may add words but never drops the default's: the carried sinks mask at least as much as the default
_D = default_policy()
DROPPED = {**_D, "cues": [c for c in _D["cues"] if c != "access code"], "id_words": [w for w in _D["id_words"] if w != "ref"]}
CUED = "ask for the access code. it is 482"
CUED_MASKED = "ask for the access code. it is [number withheld]"


def test_a_policy_that_drops_a_default_word_still_masks_it_in_the_transcript():
    v = compile_vocab(DROPPED)
    assert add_line([], "caller", CUED, 0, "t", call_id="f0", vocab=v)["text"] == CUED_MASKED
    assert call_vocab(pinned_call(DROPPED)).id_word.search("my ref")
    from synapse.guard import mask_display
    assert mask_display("my ref 2019 ok", years=True, vocab=v) == mask_display("my ref 2019 ok", years=True)


def test_a_policy_that_drops_a_default_word_still_masks_it_in_the_answer_record(tmp_path):
    from fake_llm import say as llm_say
    from test_knowledge_agents import SWIFT, kharness
    from test_knowledge_no_answer import Scripted, record
    q = f"{CUED}, how much is a SWIFT payment"
    h = kharness(tmp_path, knowledge={q: SWIFT}, llm=Scripted(["ok"], [llm_say(q, "A SWIFT payment costs fifteen pounds.")]))
    h.session.current_agent.vocab = compile_vocab(DROPPED)
    h.run(q)
    assert "482" not in record(h)["question"]


def test_a_policy_that_drops_a_default_word_still_masks_it_in_the_trace_export():
    remember_policy(SimpleNamespace(call_id="td"), "standard", (), compile_vocab(DROPPED), "v9")
    assert _export([("td", CUED)]) == {"td": CUED_MASKED}


def test_the_default_policy_carries_unchanged():
    assert compile_vocab(_D).cue.pattern == compile_vocab({**_D}).cue.pattern
    assert add_line([], "caller", CUED, 0, "t", call_id="f1")["text"] == CUED_MASKED

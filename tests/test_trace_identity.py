"""Caller identity never reaches Langfuse readable: the names and contact details a call holds (its verified record, its tools'
results, a name its caller gave after a cue) and the shapes of a name, email, phone, postcode, date of birth and address are
masked on export with fixed tokens. Export only: what is spoken and stored is unchanged. Every string here is synthetic."""
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

from synapse import otel, tracing
from synapse.guard import identity
from synapse.guard.masks import mask_all
from synapse.tracing import WITHHELD, MaskingExporter, mask_text, note_call_identity, note_result_identity

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "identity_lines.json").read_text())
CID = "ab" * 16
KNOWN = [("name", "Marta Lindqvist"), ("phone", "+44 7700 900101"), ("email", "marta.l@example.org")]
# every planted form: name parts, initials, phone variants, the email and its local part, postcode, dob forms, holder, a cued name
PLANTED = ["Marta", "Lindqvist", "M. Lindqvist", "07700 900101", "07700-900-101", "7700900101", "900101", "900 101",
           "marta.l@example.org", "marta.l", "SW1A 1AA", "SW1A", "14/03/1985", "1985-03-14", "Acacia", "Osei"]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.delenv(tracing.IDENTITY_FLAG, raising=False)
    tracing._CALL_IDENT.clear()
    tracing._EVICTED.clear()
    tracing._ENDING.clear()
    tracing._ident_off_warned.clear()
    yield
    tracing._CALL_IDENT.clear()
    tracing._EVICTED.clear()


def in_call(text: str, call_id: str = CID) -> str:
    token = tracing._IDENT_CALL.set(call_id)
    try:
        return mask_text(text)
    finally:
        tracing._IDENT_CALL.reset(token)


def export(*spans) -> list:
    """Each (name, attributes, events, status text) through the real MaskingExporter, as one call's spans."""
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    tracer = p.get_tracer("t")
    for name, attrs, events, status in spans:
        with tracer.start_as_current_span(name, attributes={"langfuse.session.id": CID, **attrs}) as s:
            for ename, eattrs in events:
                s.add_event(ename, eattrs)
            if status:
                s.set_status(Status(StatusCode.ERROR, status))
    return inner.get_finished_spans()


def dump(spans) -> str:
    """Everything a span leaves with: keys and values of attributes and events, event names, status text."""
    return json.dumps([{"name": s.name, "attrs": dict(s.attributes or {}), "status": s.status.description,
                        "events": [{"name": e.name, "attrs": dict(e.attributes or {})} for e in s.events]} for s in spans], default=str)


# ---- the measurement -------------------------------------------------------------------------------------------

def measure():
    note_call_identity(CID, FIXTURE["known"])
    rows = {}
    for line in FIXTURE["lines"]:
        out = in_call(line["text"])
        r = rows.setdefault(line["kind"], {"lines": 0, "hit": 0, "total": 0, "missed": []})
        r["lines"] += 1
        if line["kind"] == "nearmiss":
            r["total"] += 1
            # a false mask: an identity token where there is no identity (the digit rules' own withholding is not counted here)
            if any(t in out for t in identity.TOKENS.values()):
                r["hit"] += 1
                r["missed"].append(out)
        else:
            r["total"] += len(line["secrets"])
            got = [s for s in line["secrets"] if s.lower() not in out.lower()]
            r["hit"] += len(got)
            if len(got) < len(line["secrets"]):
                r["missed"].append(out)
    return rows


def test_the_labelled_set_meets_its_floors():
    rows = measure()
    assert sum(r["lines"] for r in rows.values()) >= 40
    caught = sum(rows[k]["hit"] for k in ("known", "cue", "pattern")) / sum(rows[k]["total"] for k in ("known", "cue", "pattern"))
    false_mask = rows["nearmiss"]["hit"] / rows["nearmiss"]["total"]
    uncued = rows["uncued"]["hit"] / rows["uncued"]["total"]
    print(f"catch {caught:.3f} false-mask {false_mask:.3f} uncued {uncued:.3f} {json.dumps(rows, indent=1)}")
    assert rows["known"]["hit"] == rows["known"]["total"]  # every known form of the call's own identity
    assert caught >= 0.97
    assert false_mask <= 0.20  # the known false masks: a place or brand after "this is", "it is", "calling from"
    assert rows["uncued"]["lines"] >= 5 and uncued < 1  # reported, not a floor: with no detector an unknown name with no cue stays readable


# ---- a whole call through the real exporter ---------------------------------------------------------------------

def test_a_full_call_trace_exports_none_of_the_planted_identity():
    note_call_identity(CID, KNOWN)  # call-state's verified record: the name and the registered contact
    # the worker's CRM lookup as the model saw it: the holder, the postcode, the date of birth and the address join the call's mask
    note_result_identity(CID, json.dumps({"profile": {"account_holder": "MARTA LINDQVIST", "postcode": "SW1A 1AA", "dob": "14/03/1985",
                                                      "address": "12 Acacia Avenue"}}))
    history = json.dumps([
        {"role": "system", "parts": [{"type": "text", "content": "Help the caller."}]},
        {"role": "user", "name": "Marta Lindqvist", "parts": [{"type": "text", "content": "hi, my name is Daniel Osei, M. Lindqvist's partner"}]},
        {"role": "assistant", "parts": [{"type": "tool_call", "id": "t1", "name": "search_knowledge",
                                         "arguments": json.dumps({"query": "card for marta lindqvist", "email": "marta.l@example.org"})}]},
        {"role": "tool", "parts": [{"type": "tool_call_response", "id": "t1", "name": "search_knowledge",
                                    "response": "Osei, your card ships to SW1A 1AA"}]}])
    spans = export(
        ("llm_request", {"gen_ai.request.model": "m", "gen_ai.input.messages": history,
                         "gen_ai.output.messages": json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": "Thanks Marta, and Osei too."}]}])},
         [("user_input", {"lk.pii.user_transcript": "ring 07700-900-101 or +44 (0)7700 900101, born 14/03/1985"})], "failed for marta.l"),
        ("function_tool", {"lk.function_tool.name": "search_knowledge",
                           "lk.pii.function_tool.arguments": json.dumps({"Marta Lindqvist": "key", "phone": "0044 7700 900 101"}),
                           "lk.pii.function_tool.output": "Lindqvist asked about 12 Acacia Avenue, dob 1985-03-14"}, [], None),
        ("agent_turn", {"lk.participant_id": "caller-marta", "lk.pii.user_input": "this is Osei again, 7700900101"},
         [("marta lindqvist joined", {})], None))
    text = dump(spans)
    leaked = [p for p in PLANTED if p.lower() in text.lower()]
    assert not leaked, (leaked, text)
    for token in ("[name]", "[phone]", "[email]"):
        assert token in text


def test_a_name_caught_after_a_cue_is_masked_in_the_calls_later_spans():
    token = tracing._CALLER_TEXT.set(True)  # the caller said it
    try:
        assert "Osei" not in in_call("my name is Daniel Osei")
    finally:
        tracing._CALLER_TEXT.reset(token)
    assert in_call("thanks Osei, and Daniel") == "thanks [name], and [name]"
    assert in_call("thanks Osei", call_id="cd" * 16) == "thanks Osei"  # another call learned nothing


def test_tokens_are_fixed_and_never_carry_the_length():
    note_call_identity(CID, [("name", "Al Bo"), ("name", "Bartholomew Featherstonehaugh"), ("email", "a@b.io"),
                             ("email", "a.very.long.local.part@example.org")])
    assert in_call("Al Bo and Bartholomew Featherstonehaugh") == "[name] and [name]"
    assert in_call("a@b.io a.very.long.local.part@example.org") == "[email] [email]"


def test_known_parts_respect_token_edges_and_short_or_common_parts():
    note_call_identity(CID, [("name", "Ana Demo"), ("name", "Bo Lee")])
    assert in_call("Ana Demo booked a demo with Ana") == "[name] booked a demo with [name]"
    assert in_call("Banana and Bob") == "Banana and Bob"  # inside a word or a longer name: no match
    assert in_call("Bo Lee and Lee") == "[name] and [name]"


# ---- fail closed -------------------------------------------------------------------------------------------------

def test_an_unreadable_identity_source_withholds_the_calls_caller_text(monkeypatch):
    monkeypatch.setattr(identity, "identity_fields", lambda _: (_ for _ in ()).throw(RuntimeError("boom")))
    note_result_identity(CID, '{"name": "Marta Lindqvist"}')
    (span,) = export(("llm_request", {"lk.pii.user_input": "this is Marta", "lk.participant_id": "caller-marta"}, [], "Marta failed"))
    assert span.attributes["lk.pii.user_input"] == WITHHELD
    assert span.attributes["lk.participant_id"] == WITHHELD
    assert span.attributes["langfuse.session.id"] == CID  # the call keeps its session in Langfuse
    assert "Marta" not in dump([span])


def test_a_none_source_marks_the_call_broken():
    note_call_identity(CID, None)
    (span,) = export(("x", {"lk.pii.user_input": "hello"}, [], None))
    assert span.attributes["lk.pii.user_input"] == WITHHELD


def test_a_mask_that_raises_never_exports_the_raw_value(monkeypatch):
    monkeypatch.setattr(identity, "mask_identity", lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
    (span,) = export(("x", {"lk.pii.user_input": "my name is Daniel Osei"}, [], None))
    assert span.attributes["lk.pii.user_input"] == WITHHELD
    rec = SimpleNamespace(log_record=SimpleNamespace(body="my name is Daniel Osei", attributes={}, context=None,
                                                     trace_id=0, span_id=0, trace_flags=0))
    otel.MaskLogs().on_emit(rec)
    assert rec.log_record.body == "[withheld]"


def test_a_span_with_no_call_uses_every_calls_identity_and_the_patterns():
    note_call_identity(CID, KNOWN[:1])
    assert mask_text("Lindqvist, my name is Daniel Osei") == "[name], my name is [name]"


def test_an_exported_span_with_no_call_uses_every_calls_identity():
    note_call_identity(CID, KNOWN[:1])
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with p.get_tracer("t").start_as_current_span("x", attributes={"lk.pii.user_input": "Lindqvist called"}):
        pass
    assert inner.get_finished_spans()[0].attributes["lk.pii.user_input"] == "[name] called"


@pytest.mark.parametrize("text", ["M. " * 30 + "q", "Lindqvist " + "M. " * 30 + "q", "my name is " + "a " * 2000, "1 " * 2000,
                                  "Mr " * 500, "this is " + "Ab " * 1000, "born on " + "3rd of March " * 200, "+" + "4 " * 1000])
def test_hostile_text_is_masked_in_linear_time(text):
    import time
    note_call_identity(CID, [("name", "Marta Lindqvist"), ("name", "J. Smith")] + KNOWN[1:])
    start = time.perf_counter()
    in_call(text)
    assert time.perf_counter() - start < 0.2  # the export thread holds the GIL beside live audio


def test_the_log_masker_masks_identity():
    note_call_identity(CID, KNOWN[:1])
    assert otel.mask_log("lookup for Marta Lindqvist on +44 7700 900101") == "lookup for [name] on [phone]"


# ---- the flag ----------------------------------------------------------------------------------------------------

def test_the_flag_off_keeps_names_and_warns_at_start_and_once_per_call(monkeypatch, caplog):
    monkeypatch.setenv(tracing.IDENTITY_FLAG, "0")
    note_call_identity(CID, KNOWN[:1])
    with caplog.at_level(logging.WARNING, logger="synapse.tracing"):
        tracing._provider("t", tracing.ALWAYS_ON, InMemorySpanExporter())
        spans = export(("x", {"lk.pii.user_input": "Marta here"}, [], None), ("y", {"lk.pii.user_input": "Marta again"}, [], None))
    assert [s.attributes["lk.pii.user_input"] for s in spans] == ["Marta here", "Marta again"]
    warned = [r for r in caplog.records if tracing.IDENTITY_FLAG in r.getMessage()]
    assert len(warned) == 2 and all(r.levelno == logging.WARNING for r in warned)  # one at start, one for the call


@pytest.mark.parametrize("value", ["1", "", "false", "off", "no"])
def test_only_zero_turns_the_mask_off(monkeypatch, value):
    monkeypatch.setenv(tracing.IDENTITY_FLAG, value)
    assert tracing.identity_masking()


def test_the_compose_default_is_on():
    compose = (Path(__file__).parent.parent / "deploy" / "compose.yaml").read_text()
    assert "SYNAPSE_TRACE_MASK_IDENTITY: $" "{SYNAPSE_TRACE_MASK_IDENTITY:-1}" in compose


# ---- the live path is unchanged ---------------------------------------------------------------------------------

def test_the_live_masks_do_not_mask_names():
    said = "my name is Daniel Osei"
    assert mask_all(said) == said  # the transcript store and speech use mask_all: no name rule there


def test_a_tool_result_given_to_the_model_is_unchanged_and_only_noted_for_export():
    from synapse.workers.common import safe_tool_result, screened_result
    raw = json.dumps({"name": "Daniel Osei", "segment": "standard"})
    deps = SimpleNamespace(call_id=CID, screen_policy=None)
    assert screened_result(deps, raw) == safe_tool_result(raw)
    assert in_call("hello Daniel") == "hello [name]"


def test_call_state_notes_the_verified_customer(tmp_path):
    from test_callstate_policy import FakeDispatcher, make_chain, mk, page, verify
    from synapse.callstate.app import create_app
    c = page(create_app(dispatcher=FakeDispatcher(), audit_path=str(tmp_path / "audit.jsonl"), audit_chain=make_chain(tmp_path)))
    call = mk(c)
    assert verify(c, call).status_code == 200
    assert in_call("Marta here on 07700 900101", call_id=call["call_id"]) == "[name] here on [phone]"

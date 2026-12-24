import re

import pytest
from fake_llm import call, say
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from session_harness import harness

from livekit.agents.telemetry import set_tracer_provider
from livekit.agents.telemetry import tracer as lk_tracer
from synapse.tracing import LF_INPUT, LF_OUTPUT, MaskingExporter, mask_text
from synapse.guard import quote_untrusted
from session_harness import LostCard

NUMBERS = ("40118823", "4011 8823", "4011-8823", "four zero one one eight eight two three",
           "four oh one one, eight eight two three")
CARD = ("4111111111111234", "4111 1111 1111 1234", "4111-1111-1111-1234",
        "four one one one one one one one one one one one one two three four")


class CardsWithNumber:
    def __init__(self, said: str):
        self.said = said

    def set_agent(self, label: str) -> None:
        pass

    async def get_record(self):
        return {"tier": "strong_verified"}

    async def list_cards(self):
        return {"cards": [{"card": "card-1", "kind": f"debit {self.said}", "last4": "1111", "status": "active"}]}

    async def aclose(self):
        pass


def cards_out(said: str) -> str:
    return quote_untrusted(f"card-1: debit {said} card ending 1111, active", "tool_result")


def exported_text(spans) -> str:
    parts = []
    for s in spans:
        parts += [s.name, s.status.description or ""]
        parts += [str(v) for v in (s.attributes or {}).values()]
        parts += [str(v) for e in s.events for v in (e.attributes or {}).values()]
    return "\n".join(parts)


@pytest.fixture
def provider():
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    set_tracer_provider(p, allow_pii=True)
    p.inner = inner
    yield p
    lk_tracer.set_provider(trace.NoOpTracerProvider())


@pytest.mark.parametrize("said", NUMBERS)
def test_tool_result_reply_and_caller_turn_export_masked(tmp_path, provider, said):
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True, client=CardsWithNumber(said),
                responses=[call(f"my account is {said}", "list_cards"),
                           say(cards_out(said), f"Your account number is {said}.")])
    h.run(f"my account is {said}")
    provider.force_flush()
    text = exported_text(provider.inner.get_finished_spans())
    assert "my account is" in text
    assert all(n not in text for n in NUMBERS)


@pytest.mark.parametrize("number", CARD[:1])
def test_unspaced_card_digits_are_withheld_whole(number):
    assert mask_text(f"card {number} now") == "card [number withheld] now"


@pytest.mark.parametrize("number", CARD[1:3])
def test_spaced_and_dashed_digits_are_withheld_whole(number):
    assert mask_text(f"card {number} now") == "card [number withheld] now"


def test_spoken_card_number_is_withheld_whole():
    assert mask_text(f"card {CARD[3]} now") == "card [number withheld] now"


@pytest.mark.parametrize("text", ["code 12", "step one two", "call me in 2 days about 3 cards", "ten", "one two three"])
def test_short_runs_survive(text):
    assert mask_text(text) == text


@pytest.mark.parametrize("text,masked", [
    ("debit card ending 1111, active", "debit card ending [number withheld], active"),
    ("the card ending one one one one.", "the card ending [number withheld]."),
    ("ending one, one two-three", "ending [number withheld]"),
])
def test_card_last_four_after_ending_is_masked_in_both_forms(text, masked):
    assert mask_text(text) == masked


@pytest.mark.parametrize("text", ["on 13 November at 11", "step one two", "ending soon, one two three", "ending 12 units"])
def test_other_numbers_and_words_near_ending_survive(text):
    assert mask_text(text) == text


def test_the_cards_data_and_a_read_back_export_without_the_last_four(tmp_path, provider):
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True,
                responses=[say("which cards do I have?", "Your debit card ending one one one one is active.")])
    h.run("which cards do I have?")
    provider.force_flush()
    text = exported_text(provider.inner.get_finished_spans())
    assert "debit card" in text and "Your debit card ending" in text
    assert not re.search(r"ending (1111|2222|one one one one|two two two two)", text)


PIN_AND_CARD_FORMS = ["sure, 4821", "it is 4821", "my pin is four eight two one", "my pin is 4, 8, 2, 1.", "pin: 48 21",
                      "my PIN is forty-eight twenty-one", "4–8–2–1", "4—8—2—1", "4821.",
                      "4111, 1111, 1111, 1111", "4111.1111.1111.1111", "card ending 1111", "your card ending in 1234",
                      "the pin is oh four double five", "passcode: nine eight seven six five",
                      "double four double four double four double four", "pin is four eight two one five six seven",
                      "my pin is 4 8 2 1"]


@pytest.mark.parametrize("text", PIN_AND_CARD_FORMS)
def test_exported_text_keeps_no_pin_and_no_card_digits(text):
    out = mask_text(text)
    assert not re.search(r"\d{4}|\d[ ,.–—-]+\d[ ,.–—-]+\d", out), out
    words = r"(?i)\b(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|forty|double)\b"
    assert len(re.findall(words, out)) < 2, out
    assert "[" in out


CALL_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def export_one(attrs=None, event_attrs=None, status_text=None):
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with p.get_tracer("t").start_as_current_span("s", attributes=attrs or {}) as span:
        if event_attrs:
            span.add_event("e", event_attrs)
    p.force_flush()
    return inner.get_finished_spans()[0]


def test_a_pin_under_an_unknown_attribute_key_is_masked():
    s = export_one({"some.custom.key": "my pin is four eight two one", "x_notes": "it is 4821"},
                   {"some.event.field": "sure, 4821"})
    assert "four eight" not in str(s.attributes) and "4821" not in str(s.attributes)
    assert "4821" not in str(s.events[0].attributes)


def test_non_content_keys_pass_unchanged_and_the_call_id_is_not_rewritten():
    attrs = {"langfuse.session.id": CALL_ID, "gen_ai.conversation.id": CALL_ID, "langfuse.observation.metadata.agent": "lost_card",
             "gen_ai.request.model": "claude-haiku-5-5", "synapse.knowledge.passages": "fees-cards#3,fees-intl#2",
             "synapse.knowledge.call_id": CALL_ID, "synapse.turn.e2e_latency": 12345.6, "gen_ai.usage.input_tokens": 12345}
    assert {k: v for k, v in export_one(attrs).attributes.items() if k not in (LF_INPUT, LF_OUTPUT)} == attrs


@pytest.mark.parametrize("val", ["4821", "12345.6"])
def test_digit_only_string_on_an_unlisted_synapse_key_stays_masked(val):
    assert val not in str(export_one({"synapse.some.unlisted_ms": val}).attributes)


def test_exception_text_is_always_masked():
    s = export_one(event_attrs={"exception.message": "bad pin 4821", "exception.stacktrace": "pin is four eight two one"})
    assert "4821" not in str(s.events[0].attributes) and "four eight" not in str(s.events[0].attributes)


def test_dates_in_exported_content_are_withheld_by_policy():
    assert "2026-11-13" not in mask_text("the card was frozen on 2026-11-13")


@pytest.mark.parametrize("text", ["4111 1111 1111 1111", "four one one one one one one one one one one one one one one one",
                                  "my pin is four eight two one", "debit card ending 1111", "ending one one one one"])
def test_card_pin_and_last_four_forms_are_masked_in_attributes_too(text):
    out = str(export_one({"gen_ai.input.messages": f"user said {text} ok"}).attributes)
    assert not re.search(r"\d{4}|four eight|one one one", out)


import json as _json  # noqa: E402
from opentelemetry.trace import Status, StatusCode  # noqa: E402


def leaked(out: str) -> bool:
    text = _json.dumps(out) if not isinstance(out, str) else out
    plain = text
    for _ in range(3):
        if "\\u" in plain or "\\n" in plain or "\\t" in plain:
            plain = plain.encode().decode("unicode_escape", errors="ignore")
    return bool(re.search(r"[4４][^0-9a-z]{0,8}[8８][^0-9a-z]{0,8}[2２][^0-9a-z]{0,8}[1１]", plain)
                or re.search(r"(?i)four\W+eight\W+two\W+one", plain))


JSON_PINS = ["4 8 2 1", "4\n8\n2\n1", "4–8–2–1", "4​8​2​1", "４８２１",
             "four\neight\ntwo\none", "4\t8\t2\t1", "4821"]


@pytest.mark.parametrize("key", ["lk.pii.chat_ctx", "gen_ai.input.messages", "gen_ai.output.messages", "gen_ai.tool.call.arguments"])
@pytest.mark.parametrize("pin", JSON_PINS)
def test_a_pin_inside_json_text_is_masked(key, pin):
    chat = _json.dumps([{"role": "user", "content": [f"my pin is {pin} thanks"]}, {"role": "assistant", "content": "ok"}])
    nested = _json.dumps({"arguments": _json.dumps({"note": f"pin {pin}"})})
    for value in (chat, nested):
        out = export_one({key: value}).attributes[key]
        assert not leaked(out), out
        assert _json.loads(out)


def test_list_and_bytes_values_under_content_keys_are_masked():
    s = export_one({"some.key": ["my pin is 4821", "ok"], "other.key": b"pin 4821"})
    assert "4821" not in str(s.attributes)


def test_status_description_is_masked():
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    with p.get_tracer("t").start_as_current_span("s") as span:
        span.set_status(Status(StatusCode.ERROR, "failed for pin 4821"))
    assert "4821" not in inner.get_finished_spans()[0].status.description


@pytest.mark.parametrize("key", ["lk.user_text", "lk.something.else", "synapse", "synapsex.text", "gen_ai.usagex"])
def test_the_allowlist_prefixes_do_not_match_near_keys(key):
    assert "4821" not in str(export_one({key: "pin 4821"}).attributes)


@pytest.mark.parametrize("value", [
    _json.dumps({"name": "request_freeze", "arguments": {"card": 1111}}),
    _json.dumps({"digits": [4, 8, 2, 1]}), _json.dumps({"pin": [0, 4, 8, 2, 1, 9]}),
    _json.dumps({"4821": "x"}), _json.dumps({"card": 4111111111111111}), _json.dumps([{"pin": 4821.0}]),
    _json.dumps(_json.dumps({"arguments": {"last4": 1111}})), _json.dumps({"card": ["4", "8", "2", "1"]}),
    _json.dumps({"card": [48, 21]}), _json.dumps({"card": [4, "8", 2, "1"]}), _json.dumps({"card": [[4, 8], [2, 1]]}),
    _json.dumps({"card": ["48", "21"]})])
def test_json_numbers_digit_arrays_and_keys_are_masked(value):
    out = export_one({"gen_ai.tool.call.arguments": value}).attributes["gen_ai.tool.call.arguments"]
    assert not re.search(r"\d{4}|\b4\W+8\W+2\W+1\b", out), out
    assert _json.loads(out) is not None


@pytest.mark.parametrize("value", [
    '{"role": "user", "content": "pin 4\\u00a08\\u00a02\\u00a01"} trailing', '{"content": "pin 4\\n8\\n2\\n1"}{"b": 1}',
    '{"content": "pin 4\\u20138\\u20132\\u20131", "cut', '{"a": "x"}\n{"content": "pin 4\\n8\\n2\\n1"}'])
def test_json_that_does_not_parse_still_has_its_escapes_read_before_masking(value):
    out = export_one({"lk.pii.chat_ctx": value}).attributes["lk.pii.chat_ctx"]
    assert not leaked(out), out


def test_deeply_nested_json_does_not_break_the_export():
    deep = "[" * 10000 + '"pin 4821"' + "]" * 10000
    out = export_one({"lk.pii.chat_ctx": deep}).attributes["lk.pii.chat_ctx"]
    assert "4821" not in out


def test_a_pin_escaped_twice_is_masked():
    inner = _json.dumps({"content": "pin 4\u00a08\u00a02\u00a01 and 4\n8\n2\n1"})
    out = export_one({"gen_ai.input.messages": _json.dumps({"arguments": inner})}).attributes["gen_ai.input.messages"]
    assert not leaked(out) and "[number withheld]" in _json.dumps(out)


def test_a_masking_error_withholds_that_one_value_and_keeps_the_rest(monkeypatch):
    import synapse.tracing as tracing
    real = tracing.mask_text
    monkeypatch.setattr(tracing, "mask_text", lambda t: (_ for _ in ()).throw(RuntimeError("boom")) if "BOOM" in t else real(t))
    s = export_one({"lk.pii.chat_ctx": "BOOM pin 4821", "gen_ai.input.messages": "pin 4821"})
    assert s.attributes["lk.pii.chat_ctx"] == tracing.WITHHELD and "4821" not in s.attributes["gen_ai.input.messages"]


from tests.test_guard import SECRETS  # noqa: E402  (the same planted tokens as the display masker)


@pytest.mark.parametrize("text,fragment", SECRETS)
def test_tokens_and_keys_are_withheld_by_mask_text_and_in_exported_attributes(text, fragment):
    assert fragment not in mask_text(text)
    out = export_one({"gen_ai.input.messages": _json.dumps([{"role": "user", "content": text}])}).attributes
    assert fragment not in str(out)


def test_the_call_id_attribute_is_untouched_but_the_same_id_in_content_is_withheld():
    s = export_one({"langfuse.session.id": CALL_ID, "gen_ai.input.messages": f"the call is {CALL_ID}"})
    assert s.attributes["langfuse.session.id"] == CALL_ID and CALL_ID not in s.attributes["gen_ai.input.messages"]


@pytest.mark.parametrize("value", [
    {"cvv": "482"}, {"pin": 482}, {"otp": "482"}, {"security_code": "482"}, {"securityCode": 482}, {"card": {"cvv2": 482}},
    {"pin": [4, 8, 2]}, {"verification-code": ["4", "8", "2"]}, {"items": [{"pin": "four eight two"}]}, {"PIN": "4 8 2"}])
def test_a_json_key_is_the_cue_for_its_value(value):
    out = export_one({"gen_ai.tool.call.arguments": _json.dumps(value)}).attributes["gen_ai.tool.call.arguments"]
    assert "[number withheld]" in out and not re.search(r"482|\b4\b|four|eight", out), out
    assert _json.loads(out) is not None


@pytest.mark.parametrize("value", [{"count": 482}, {"step": 2, "items": 3}, {"spin": 482}, {"pin": "wrong"}, {"note": "press 1"}])
def test_json_values_under_other_keys_keep_short_numbers(value):
    out = export_one({"gen_ai.tool.call.arguments": _json.dumps(value)}).attributes["gen_ai.tool.call.arguments"]
    assert _json.loads(out) == value


def test_pre_guard_livekit_attributes_user_transcript_and_chat_ctx_export_masked():
    chat = _json.dumps([{"role": "user", "content": ["my pin is 4821 and card 4111 1111 1111 1111"]},
                        {"role": "user", "content": ["I lost my card"]}])
    s = export_one({"lk.pii.user_transcript": "my pin is 4821 and card 4111 1111 1111 1111", "lk.pii.chat_ctx": chat})
    for k in ("lk.pii.user_transcript", "lk.pii.chat_ctx"):
        assert not re.search(r"4821|4111", s.attributes[k]), s.attributes[k]
    assert "I lost my card" in s.attributes["lk.pii.chat_ctx"]
    assert export_one({"lk.pii.user_transcript": "I lost my card"}).attributes["lk.pii.user_transcript"] == "I lost my card"


def _export_spans(spans):
    from synapse.tracing import trace_cues
    trace_cues.d.clear()
    inner = InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(MaskingExporter(inner)))
    for cid, attrs in spans:
        with p.get_tracer("t").start_as_current_span("s", attributes={"langfuse.session.id": cid, **attrs}):
            pass
    p.force_flush()
    return [dict(s.attributes) for s in inner.get_finished_spans()]


def test_pin_in_pieces_after_an_agent_cue_is_masked_in_exported_attributes():
    out = _export_spans([(CALL_ID, {"gen_ai.output.messages": "please say your PIN"}),
                         (CALL_ID, {"x.note": "four eight"}), (CALL_ID, {"x.note": "two one"})])
    assert "PIN" in out[0]["gen_ai.output.messages"]
    assert not re.search(r"four|eight|two|one", out[1]["x.note"] + out[2]["x.note"]), out


def test_pieces_without_a_cue_or_on_another_call_are_not_over_masked():
    other = "0" * 32
    out = _export_spans([(CALL_ID, {"gen_ai.output.messages": "your PIN"}), (other, {"x.note": "four eight"}),
                         ("1" * 32, {"x.note": "two one"})])
    assert "four" in out[1]["x.note"] and "two" in out[2]["x.note"]


def test_integer_on_an_unlisted_key_is_checked():
    s = export_one({"x_notes": 4821, "gen_ai.usage.input_tokens": 4821, "synapse.outcome": "refused"})
    assert "4821" not in str(s.attributes["x_notes"])
    assert s.attributes["gen_ai.usage.input_tokens"] == 4821


@pytest.mark.parametrize("key", ["synapse.some.free_text", "synapse.call.note", "synapse.observer.error"])
def test_free_text_under_the_removed_synapse_prefix_is_masked(key):
    assert "four eight two one" not in str(export_one({key: "my pin is four eight two one"}).attributes)


def test_listed_synapse_keys_still_export_as_written():
    attrs = {"synapse.outcome": "refused", "synapse.refusal_reason": "not_verified", "synapse.knowledge.tag": "fees",
             "synapse.knowledge.gate_score": 0.5, "synapse.llm_fallback": "a->b"}
    assert {k: v for k, v in export_one(attrs).attributes.items() if k not in (LF_INPUT, LF_OUTPUT)} == attrs


def test_the_eou_chat_context_attribute_is_masked():
    ctx = _json.dumps([{"role": "user", "content": "my pin is 4821, four eight two one"}])
    s = export_one({"lk.pii.chat_ctx": ctx, "lk.eou.probability": 0.9})
    assert "4821" not in str(s.attributes) and "four eight" not in str(s.attributes)
    assert s.attributes["lk.eou.probability"] == 0.9


def _batch_export(spans, order=lambda s: s):
    from synapse.tracing import trace_cues
    trace_cues.d.clear()
    raw, out = InMemorySpanExporter(), InMemorySpanExporter()
    p = TracerProvider()
    p.add_span_processor(SimpleSpanProcessor(raw))
    for attrs in spans:
        with p.get_tracer("t").start_as_current_span("s", attributes=attrs):
            pass
    MaskingExporter(out).export(order(list(raw.get_finished_spans())))
    return {s.attributes["x.n"]: dict(s.attributes) for s in out.get_finished_spans() if "x.n" in s.attributes}


def test_a_batch_handed_over_out_of_start_order_still_reads_the_cue_first():
    ids = {"langfuse.session.id": CALL_ID}
    out = _batch_export([{**ids, "gen_ai.output.messages": "please say your PIN"}, {**ids, "x.n": "p", "x.note": "four eight"}],
                        order=lambda s: s[::-1])
    assert not re.search(r"four|eight", out["p"]["x.note"]), out


def test_the_conversation_id_is_the_call_id_when_there_is_no_session_id():
    ids = {"gen_ai.conversation.id": CALL_ID}
    out = _batch_export([{**ids, "gen_ai.output.messages": "please say your PIN"}, {**ids, "x.n": "p", "x.note": "four eight"}])
    assert not re.search(r"four|eight", out["p"]["x.note"]), out


def test_livekit_latency_timings_export_as_written_but_content_stays_masked():
    timings = {"lk.end_of_turn_delay": 1.234, "lk.transcription_delay": 0.456, "lk.on_user_turn_completed_delay": 0.789,
               "lk.response.ttfb": 0.321}
    s = export_one({**timings, "lk.user_input": "my pin is 4821, four eight two one"})
    assert all(s.attributes[k] == v for k, v in timings.items())
    assert "4821" not in str(s.attributes["lk.user_input"])


KNOWLEDGE_NUMBERS = {"synapse.knowledge.stage_first_token_ms": 12345, "synapse.knowledge.stage_search_sent_ms": -1200,
                     "synapse.knowledge.first_text_ms": 4321, "synapse.knowledge.total_ms": 98765, "synapse.knowledge.provider_ms": 4123.5,
                     "synapse.knowledge.tokens_cache_read": 31000, "synapse.knowledge.searches": 2, "synapse.knowledge.dropped": 1,
                     "synapse.knowledge.end_of_turn_wait_ms": 1234567, "synapse.knowledge.ack_at_ms": 800, "synapse.knowledge.early_kept": True}


def test_knowledge_timings_and_counts_stay_readable():
    assert {k: v for k, v in export_one(KNOWLEDGE_NUMBERS).attributes.items() if k in KNOWLEDGE_NUMBERS} == KNOWLEDGE_NUMBERS


def test_a_number_under_an_unlisted_key_stays_masked_even_beside_a_listed_one():
    attrs = export_one({**KNOWLEDGE_NUMBERS, "synapse.knowledge.account": 12345678, "synapse.ops": 12345678, "x.stage_a_ms": 12345}).attributes
    assert all(str(n) not in str(attrs[k]) for k, n in (("synapse.knowledge.account", 12345678), ("synapse.ops", 12345678), ("x.stage_a_ms", 12345)))


@pytest.mark.parametrize("key", ["synapse.some.unlisted_s", "synapse.knowledge.unlisted_ms", "synapse.knowledge.end_of_turn_wait_s", "synapse.knowledge.ack_at"])
def test_an_unlisted_timing_key_with_a_card_length_value_stays_masked(key):
    assert "4929123456781234" not in str(export_one({key: 4929123456781234}).attributes)


@pytest.mark.parametrize("key", ["synapse.knowledge.total_ms", "synapse.knowledge.searches", "synapse.knowledge.stage_end_ms"])
def test_a_string_under_a_listed_numeric_key_stays_masked(key):
    assert "4821" not in str(export_one({key: "sort code 4821"}).attributes)


def test_caller_numbers_in_content_stay_masked_beside_readable_timings():
    s = export_one({**KNOWLEDGE_NUMBERS, "lk.pii.user_input": "my sort code is 12 34 56 and card 4929123456781234"})
    assert "4929123456781234" not in str(s.attributes) and "12 34 56" not in str(s.attributes)
    assert s.attributes["synapse.knowledge.total_ms"] == 98765

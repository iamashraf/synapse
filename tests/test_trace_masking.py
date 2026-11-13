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
from synapse.tracing import MaskingExporter, mask_text
from synapse.guard import quote_untrusted
from synapse.workers.lost_card import LostCard

# every written form of the same 8-digit account number, and a 16-digit card number in three forms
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
        return {"tier": "verified"}

    async def list_cards(self):
        return {"cards": [{"card": "card-1", "kind": f"debit {self.said}", "last4": "1111", "status": "active"}]}

    async def aclose(self):
        pass


def cards_out(said: str) -> str:  # the exact list_cards tool output for CardsWithNumber(said)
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
    set_tracer_provider(p, allow_pii=True)  # as the worker does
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
    assert "my account is" in text  # content still exported
    assert all(n not in text for n in NUMBERS)


@pytest.mark.parametrize("number", CARD[:1])
def test_unspaced_digits_keep_only_the_last_four(number):
    assert mask_text(f"card {number} now") == "card " + "*" * 12 + "1234 now"


@pytest.mark.parametrize("number", CARD[1:3])
def test_spaced_and_dashed_digits_are_masked_and_the_last_four_stay(number):
    out = mask_text(f"card {number} now")
    assert "4111" not in out and "1111" not in out and out.endswith("1234 now")


def test_spoken_card_number_keeps_the_last_four_words():
    assert mask_text(f"card {CARD[3]} now") == "card [number masked] one two three four now"


@pytest.mark.parametrize("text", ["code 1234", "pin one two three four people", "ten twenty",
                                  "one two three four five six seven"])
def test_short_runs_survive(text):
    assert mask_text(text) == text


@pytest.mark.parametrize("text,masked", [
    ("debit card ending 1111, active", "debit card ending [last four masked], active"),
    ("the card ending one one one one.", "the card ending [last four masked]."),
    ("ending one, one two-three", "ending [last four masked]"),
])
def test_card_last_four_after_ending_is_masked_in_both_forms(text, masked):
    assert mask_text(text) == masked


@pytest.mark.parametrize("text", ["on 13 November at 1111", "pin one two", "ending soon, one two three", "ending 12345 units"])
def test_other_numbers_and_words_near_ending_survive(text):
    assert mask_text(text) == text


def test_the_cards_note_and_a_read_back_export_without_the_last_four(tmp_path, provider):
    h = harness(tmp_path, start=LostCard, active="lost_card", verified=True,
                responses=[say("which cards do I have?", "Your debit card ending one one one one is active.")])
    h.run("which cards do I have?")
    provider.force_flush()
    text = exported_text(provider.inner.get_finished_spans())
    assert "debit card" in text and "Your debit card ending" in text  # content still exported
    assert not re.search(r"ending (1111|2222|one one one one|two two two two)", text)

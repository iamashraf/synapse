"""The sentence-buffered output check: what the voice agent says passes it, what code says does not."""
import asyncio
import logging
import re
import time

import pytest
from fake_llm import Response, call, say
from session_harness import lost_card_harness

from livekit.agents import FlushSentinel, llm
from synapse.workers.defined_agent import DefinedAgent
from synapse.workers import base, lines
from synapse.workers.lines import FILTER_APOLOGY
from session_harness import LostCard
from synapse.guard import quote_untrusted
from synapse.guard.profile import MaxSentencesCheck, TopicCheck
from synapse.workers.output import MAX_HOLD_CHARS, FirstClause, MaskCheck, SentenceBuffer, TeamNames, checked_text, unspoken_tail


async def agen(items):
    for i in items:
        yield i


def text_chunk(s):
    return llm.ChatChunk(id="c1", delta=llm.ChoiceDelta(role="assistant", content=s))


def tool_chunk(name):
    return llm.ChatChunk(id="c1", delta=llm.ChoiceDelta(role="assistant", tool_calls=[
        llm.FunctionToolCall(name=name, arguments="{}", call_id="t1")]))


def usage_chunk():
    return llm.ChatChunk(id="c1", usage=llm.CompletionUsage(completion_tokens=3, prompt_tokens=5, total_tokens=8))


def describe(out):
    d = []
    for o in out:
        if isinstance(o, str):
            d.append("text:" + o)
        elif isinstance(o, FlushSentinel):
            d.append("flush")
        elif o.usage:
            d.append("usage")
        elif o.delta and o.delta.tool_calls:
            d.append("tool:" + o.delta.tool_calls[0].name)
        else:
            d.append("chunk")
    return d


def collect(stream):
    async def go():
        return [x async for x in stream]
    return asyncio.run(go())


class Boom:
    def __init__(self, text=""):
        self.text = text

    def push(self, s):
        raise ValueError(self.text)

    def finish(self):
        return []


class FailOnSecond:
    n = 0

    def push(self, s):
        self.n += 1
        if self.n == 2:
            raise RuntimeError("detail")
        return [s]

    def finish(self):
        return []


class Spy:
    def __init__(self):
        self.seen = []

    def push(self, s):
        self.seen.append(s)
        return [s]

    def finish(self):
        return []


class HoldAll:
    def __init__(self, replacement):
        self.replacement = replacement

    def push(self, s):
        return []

    def finish(self):
        return [self.replacement]


class UpstreamDown(Exception):
    pass


async def raising_agen(exc):
    yield "x"
    raise exc


class Closable:
    closed = False

    def __init__(self, items):
        self.items = items

    def __aiter__(self):
        self._it = agen(self.items)
        return self

    def __anext__(self):
        return self._it.__anext__()

    async def aclose(self):
        self.closed = True


def test_buffer_releases_whole_sentences():
    b = SentenceBuffer()
    assert b.feed("Your bal") == [] and b.feed("ance is £5. Anyth") == ["Your balance is £5. "]
    assert b.feed("ing else?") == [] and b.flush() == "Anything else?"


def test_decimal_point_is_not_a_boundary():
    assert SentenceBuffer().feed("It's £4.50 today") == []


def test_number_split_across_chunks_is_masked():
    out = collect(checked_text(agen(["Your account is 4011", "8823. Thanks."]), [MaskCheck()]))
    assert "".join(out) == "Your account is ending eight eight two three. Thanks."


def test_long_run_released_without_splitting_digits():
    out = collect(checked_text(agen(["a " * 195 + "4011 8823 5521 9900 more words"]), [MaskCheck()]))
    assert len(out) >= 2 and "4011" not in "".join(out) and "ending nine nine zero zero" in "".join(out)
    words = "a " * 180 + "four zero one one eight eight two three nine nine more words"
    out = collect(checked_text(agen([words]), [MaskCheck()]))
    assert "four zero one one" not in "".join(out) and "ending two three nine nine" in "".join(out)


def test_a_long_reply_is_released_before_the_end():
    b = SentenceBuffer()
    assert b.feed("word " * (MAX_HOLD_CHARS // 5 + 20))


def test_tool_call_passes_after_held_text():
    out = collect(checked_text(agen([text_chunk("Let me check"), tool_chunk("get_balance"), usage_chunk()]), [MaskCheck()]))
    assert describe(out) == ["text:Let me check", "tool:get_balance", "usage"]
    assert out[1].delta.content is None and out[1].id == "c1"


ANNOUNCE = "Sure. I'll pass you to our lost card team."


@pytest.mark.parametrize("tool, spoken", [("transfer", ["text:Sure. "]), ("list_cards", ["text:Sure. ", "text:I'll pass you to our lost card team."])])
def test_text_still_held_at_a_transfer_call_is_dropped_and_at_any_other_tool_released(tool, spoken):
    spy = Spy()
    out = collect(checked_text(agen([text_chunk(ANNOUNCE), tool_chunk(tool), usage_chunk()]), [spy]))
    assert describe(out) == [*spoken, "tool:" + tool, "usage"]
    assert spy.seen == ["Sure. ", "I'll pass you to our lost card team."]  # the checks still see every sentence


def test_an_answer_held_at_a_transfer_call_is_spoken():
    out = collect(checked_text(agen([text_chunk("Your card is frozen."), tool_chunk("transfer")]), [MaskCheck()]))
    assert describe(out) == ["text:Your card is frozen.", "tool:transfer"]


@pytest.mark.parametrize("held", ["Have a great day.", "Thanks for the feedback, goodbye.", "Glad I could help", "Thanks, I'm glad that helped."])
def test_a_goodbye_held_at_an_end_call_is_dropped_and_a_sentence_already_released_is_spoken(held):
    """closing speaks the feedback question or the goodbye: the model's own goodbye would be a second one."""
    spy = Spy()
    out = collect(checked_text(agen([text_chunk("Glad I could help. " + held), tool_chunk("end_call")]), [spy]))
    assert describe(out) == ["text:Glad I could help. ", "tool:end_call"] and spy.seen[-1] == held
    assert unspoken_tail("Glad I could help. " + held, "end_call") == held


@pytest.mark.parametrize("tool", ["end_call", "list_cards"])
def test_an_answer_held_at_an_end_call_and_a_goodbye_at_any_other_tool_are_spoken(tool):
    text = "Your card is frozen." if tool == "end_call" else "Have a great day."
    assert describe(collect(checked_text(agen([text_chunk(text), tool_chunk(tool)]), [MaskCheck()]))) == [f"text:{text}", f"tool:{tool}"]
    assert unspoken_tail(text, tool) == ""


def test_a_live_announcement_is_dropped_whole_with_first_clause_release_on():
    """From the n10 load runs: its first clause went to the voice before the sentence ended, and the transfer waited
    2.2 s at the median for that speech. The sentence now stays whole until the call, so all of it is dropped."""
    live = "That's a general question, so I'll pass you to our general help team."
    words = [text_chunk(w) for w in re.split(r"(?= )", live)]  # streamed word by word, as the model does
    out = collect(checked_text(agen([*words, tool_chunk("transfer")]), [MaskCheck(), FirstClause(lambda: True)]))
    assert describe(out) == ["tool:transfer"]


TWO = "I'll pass you to our general help team. Hold on a moment."


@pytest.mark.parametrize("tool, spoken", [
    ("transfer", ["text:Your card is frozen. "]),  # from the announcement on, nothing: the caller is leaving
    ("list_cards", ["text:Your card is frozen. ", "text:I'll pass you to our general help team. ", "text:Hold on a moment."]),
    (None, ["text:Your card is frozen. ", "text:I'll pass you to our general help team. ", "text:Hold on a moment."])])
def test_an_announcement_that_ended_its_sentence_is_held_to_the_end_of_the_step(tool, spoken):
    """A whole announcing sentence used to be spoken at once, before the transfer call that follows it was seen."""
    spy = Spy()
    chunks = [text_chunk("Your card is frozen. "), text_chunk(TWO), *([tool_chunk(tool)] if tool else []), usage_chunk()]
    out = collect(checked_text(agen(chunks), [spy]))
    assert describe(out) == [*spoken, *([f"tool:{tool}"] if tool else []), "usage"]
    assert spy.seen == ["Your card is frozen. ", "I'll pass you to our general help team. ", "Hold on a moment."]
    assert unspoken_tail("Your card is frozen. " + TWO, tool or "list_cards") == (TWO if tool == "transfer" else "")


def test_an_announcement_is_not_released_before_its_step_ends():
    async def run():
        it = checked_text(agen([text_chunk("Sure. I'll pass you over. "), text_chunk("One moment."), usage_chunk()]), [MaskCheck()])
        first = await it.__anext__()
        rest = [x async for x in it]
        return first, rest
    first, rest = asyncio.run(run())
    assert first == "Sure. " and describe(rest) == ["text:I'll pass you over. ", "text:One moment.", "usage"]


def test_a_transfer_alone_passes_and_a_reply_with_no_tool_keeps_its_text():
    assert describe(collect(checked_text(agen([tool_chunk("transfer")]), [MaskCheck()]))) == ["tool:transfer"]
    assert describe(collect(checked_text(agen([text_chunk(ANNOUNCE), usage_chunk()]), [MaskCheck()]))) == [
        "text:Sure. ", "text:I'll pass you to our lost card team.", "usage"]


def test_flush_sentinel_releases_then_passes():
    out = collect(checked_text(agen(["Hold on", FlushSentinel(), "Done."]), [MaskCheck()]))
    assert out[0] == "Hold on" and isinstance(out[1], FlushSentinel)


def test_error_on_first_sentence_speaks_only_apology(caplog):
    caplog.set_level(logging.WARNING)
    out = collect(checked_text(agen(["Hello there. More."]), [Boom("secret detail")]))
    assert out == [FILTER_APOLOGY] and "secret detail" not in caplog.text and "ValueError" in caplog.text


def test_error_after_release_drops_rest_and_apologises_once():
    up = Closable(["One. Two. Three."])
    out = collect(checked_text(up, [FailOnSecond()]))
    assert out == ["One. ", FILTER_APOLOGY] and up.closed


def test_a_failed_check_is_reported_once_and_a_clean_reply_never():
    hits = []
    collect(checked_text(agen(["One. Two. Three."]), [FailOnSecond()], on_filtered=lambda: hits.append(1)))
    collect(checked_text(agen(["One. Two."]), [MaskCheck()], on_filtered=lambda: hits.append(2)))
    assert hits == [1]


def test_a_forced_check_error_is_counted_for_the_turn(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [MaskCheck(), Boom("x")])
    h = lost_card_harness(tmp_path, responses=[say("hi", "Hello there.")])
    h.run("hi")
    assert h.deps.failures.take()["output_filtered"] == 1


def test_upstream_error_propagates():
    with pytest.raises(UpstreamDown):
        collect(checked_text(raising_agen(UpstreamDown()), [MaskCheck()]))


def test_checks_run_in_order_mask_first():
    spy = Spy()
    collect(checked_text(agen(["Acct 40118823. "]), [MaskCheck(), spy]))
    assert spy.seen == ["Acct ending eight eight two three. "]


def test_later_check_can_hold_and_replace():
    out = collect(checked_text(agen(["A. B."]), [MaskCheck(), HoldAll(replacement="Fixed refusal.")]))
    assert out == ["Fixed refusal."]


def test_checks_are_new_per_reply():
    a = LostCard()
    assert a.make_checks()[0] is not a.make_checks()[0]


def test_spoken_reply_and_history_are_masked(tmp_path):
    h = lost_card_harness(tmp_path, responses=[say("what's my number", "Your account number is 40118823.")])
    h.run("what's my number")
    assert "Your account number is ending eight eight two three." in h.assistant_texts()
    assert "40118823" not in " ".join(i.text_content or "" for i in h.session.history.items if i.type == "message")


def test_internal_id_never_spoken(tmp_path):
    h = lost_card_harness(tmp_path, responses=[say("which card", "Your card CARD-1001-A is active.")])
    h.run("which card")
    assert "Your card is active." in h.assistant_texts()


def test_forced_check_error_speaks_fixed_apology(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [MaskCheck(), Boom("x")])
    h = lost_card_harness(tmp_path, responses=[say("hi", "Hello there.")])
    h.run("hi")
    assert h.assistant_texts()[-1] == FILTER_APOLOGY


def test_fixed_trouble_line_is_not_checked(tmp_path, monkeypatch):
    """MODEL_TROUBLE is yielded by llm_node itself, outside the checks: a check that holds and replaces everything
    must not touch it."""
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [HoldAll("replaced")])
    monkeypatch.setattr(base, "FIRST_TOKEN_DEADLINE", 0.0)
    monkeypatch.setattr(base, "HANDOFF_FIRST_TOKEN_DEADLINE", 0.0)
    h = lost_card_harness(tmp_path, responses=[say("hi", "Hello there.")])
    h.run("hi")
    assert any(lines.MODEL_TROUBLE in t for t in h.assistant_texts())


def test_what_the_check_adds_to_time_to_first_audio():
    """The first sentence is held to its end, the boundary the text-to-speech waits for as well. Once the sentence's
    last token has arrived the check adds only its own processing time. Tokens arrive 20 ms apart."""
    tokens = ["Your ", "balance ", "is ", "five ", "hundred ", "pounds. ", "Anything ", "else?"]
    t = {}

    async def slow():
        t["first_token"] = time.perf_counter()
        for i, tok in enumerate(tokens):
            await asyncio.sleep(0.02)
            if i == 5:
                t["sentence_done"] = time.perf_counter()
            yield tok

    async def go():
        async for piece in checked_text(slow(), [MaskCheck()]):
            t["released"] = time.perf_counter()
            return piece

    assert asyncio.run(go()) == "Your balance is five hundred pounds. "
    overhead_ms = (t["released"] - t["sentence_done"]) * 1000
    hold_ms = (t["released"] - t["first_token"]) * 1000
    print(f"\noutput check: first sentence released {overhead_ms:.3f} ms after its last token; held {hold_ms:.0f} ms from the first token")
    assert overhead_ms < 5


class ToolSpy:
    def __init__(self):
        self.calls = []

    def push(self, s):
        self.calls.append("push:" + s)
        return [s]

    def tool_call(self):
        self.calls.append("tool_call")
        return ["AFTER-TOOL"]

    def finish(self):
        return []


def test_tool_call_hook_runs_after_flush_and_its_text_is_released_before_the_tool_chunk():
    spy = ToolSpy()
    out = collect(checked_text(agen(["Held text ", tool_chunk("search")]), [spy]))
    assert spy.calls == ["push:Held text ", "tool_call"]
    assert describe(out) == ["text:Held text ", "text:AFTER-TOOL", "tool:search"]


def test_checks_without_a_tool_call_method_are_unaffected():
    assert describe(collect(checked_text(agen(["Held ", tool_chunk("t")]), [Spy()]))) == ["text:Held ", "tool:t"]


def test_the_caller_hears_a_team_title_never_its_id(monkeypatch):
    from synapse.workers import pinned
    monkeypatch.setattr(pinned, "_built", {n: ("sha", object()) for n in ("lost_card", "general_help")})
    monkeypatch.setattr(pinned, "_titles", {"lost_card": "Cards", "general_help": "General help"})
    check = TeamNames(pinned.team_titles())
    assert check.push("Cards fall under our lost_card team, or general_help. ") == ["Cards fall under our Cards team, or General help. "]
    assert check.push("You lost a card? ") == ["You lost a card? "] and check.finish() == []


LIST_OUTPUT = quote_untrusted("card-1: debit card ending 1111, active\ncard-2: credit card ending 2222, active", "tool_result")


def _tool_round(text: str):
    """Round 1 speaks `text` and calls list_cards; the reply after the tool output is round 2, a new llm_node call."""
    return Response("my cards", content=text, tool_calls=call("my cards", "list_cards").tool_calls)


def test_sentence_cap_holds_across_a_tool_round(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [MaskCheck(), MaxSentencesCheck(2)])
    h = lost_card_harness(tmp_path, responses=[_tool_round("One. Two. "), say(LIST_OUTPUT, "Three. Four.")])
    h.run("my cards")
    spoken = " ".join(h.assistant_texts())
    assert "One." in spoken and "Two." in spoken and "Three" not in spoken and "Four" not in spoken


def test_cap_remainder_carries_into_the_tool_round(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [MaskCheck(), MaxSentencesCheck(2)])
    h = lost_card_harness(tmp_path, responses=[_tool_round("One. "), say(LIST_OUTPUT, "Two. Three.")])
    h.run("my cards")
    spoken = " ".join(h.assistant_texts())
    assert "One." in spoken and "Two." in spoken and "Three" not in spoken


def test_a_topic_refusal_stays_refused_after_a_tool_round(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks",
                        lambda self: [MaskCheck(), TopicCheck(["investment_advice"], "I can't advise on that.")])
    h = lost_card_harness(tmp_path, responses=[_tool_round("Buy some stocks. "), say(LIST_OUTPUT, "You have two cards.")])
    h.run("my cards")
    spoken = " ".join(h.assistant_texts())
    assert "I can't advise on that." in spoken and "stocks" not in spoken and "two cards" not in spoken


def test_each_new_reply_gets_fresh_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(DefinedAgent, "make_checks", lambda self: [MaskCheck(), MaxSentencesCheck(1)])
    h = lost_card_harness(tmp_path, responses=[say("hi", "Hello. Extra."), say("again", "Hi again. More.")])
    h.run("hi")
    h.run("again")
    spoken = " ".join(h.assistant_texts())
    assert "Hello." in spoken and "Hi again." in spoken and "Extra" not in spoken and "More" not in spoken

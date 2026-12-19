"""SPEECH_FIRST_CHUNK_CHARS: the first sentence of a reply is cut once and early; nothing else changes."""
import asyncio
import os

import pytest

from synapse.workers import fixed_audio as fa
from synapse.workers import lines

LONG = "I can help you with your card today, including blocking it, ordering a replacement, or checking recent activity."


@pytest.fixture(autouse=True)
def env(monkeypatch):
    for n in ("SPEECH_STREAM_TTS", "SPEECH_MIN_SENTENCE_LEN", "SPEECH_FIRST_CHUNK_CHARS"):
        monkeypatch.delenv(n, raising=False)
    fa.fixed_keys.cache_clear()
    yield
    fa.fixed_keys.cache_clear()


def run(text, n=50, pieces=None):
    """Tokens the tokenizer stream emits when `text` is pushed in `pieces`-sized steps (default: all at once)."""
    asyncio.set_event_loop(asyncio.new_event_loop())
    tok = fa._first_chunk_class()(n, retain_format=True)
    st = tok.stream()
    step = pieces or len(text)
    for i in range(0, len(text), step):
        st.push_text(text[i:i + step])
    st.end_input()
    out = []
    while True:
        try:
            out.append(st._event_ch.recv_nowait().token)
        except Exception:
            return [t.strip() for t in out]


def test_defaults_on_at_40_zero_turns_it_off_and_validated(monkeypatch):
    assert fa.first_chunk_chars() == fa.FIRST_CHUNK_DEFAULT == 40
    monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", "")
    assert fa.first_chunk_chars() == 40
    monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", "0")
    assert fa.first_chunk_chars() == 0
    monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", "50")
    assert fa.first_chunk_chars() == 50
    for bad in ("5", "abc", "-1", "500"):
        monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", bad)
        with pytest.raises(ValueError, match="SPEECH_FIRST_CHUNK_CHARS"):
            fa.first_chunk_chars()


def test_long_sentence_is_cut_at_the_first_clause_after_half_n():
    k = fa.first_cut(LONG, 50)
    assert LONG[:k] == "I can help you with your card today, including blocking it,"[:k] and LONG[:k].endswith(",")
    assert len(LONG[:k]) >= 25


def test_streamed_text_emits_head_early_then_the_rest():
    out = run(LONG, pieces=7)
    assert out[0].endswith(",") and " ".join(out) == LONG and len(out) == 2


def test_short_sentences_are_untouched():
    for t in ("Sure, I can do that.", "Thanks for calling. How can I help you today?"):
        assert fa.first_cut("Sure, I can do that.", 50) is None
        assert run(t) == [t]


def test_only_the_first_sentence_is_cut():
    out = run(LONG + " " + LONG)
    assert out[0].endswith(",") and out[1:] == [LONG[len(out[0]) + 1:], LONG]


@pytest.mark.parametrize("text", [
    "Your available balance on the account ending in 1,200.55 dollars and 40 cents is shown above for you now",
    "Please read out the digits one at a time starting with the first four of your card number 4 5 6 7 8 9 and so on",
    "I have noted that Mr. Smith and Dr. Jones asked about the savings account fees on the statement you received",
    "Your card number is ****1234 and the masked value is [REDACTED PII] so nothing more is read aloud to you here",
])
def test_no_cut_inside_numbers_abbreviations_or_masks(text):
    k = fa.first_cut(text, 40)
    if k is not None:
        head, rest = text[:k], text[k:]
        assert head.count("[") == head.count("]") and "*" not in head[-12:] + rest[:12]
        assert not head.rstrip().split()[-1].rstrip(",")[-1:].isdigit() and not rest.split()[0][:1].isdigit()
        assert not head.rstrip().endswith(("Mr.", "Dr.")) and "Mr" not in head.split()[-1]


@pytest.mark.parametrize("text", [
    "The reference text I was given says the lounge allowance is for Premier Current Account holders, and it names no other card.",
    "The airport lounge access is 6 visits a year for the account holder, and the guests pay a fee at the door.",
])
def test_a_late_comma_does_not_win_the_head_is_cut_at_a_word_within_reach(text):
    late = text.index(",") + 1
    k = fa.first_cut(text, 60)
    assert k is not None and 60 <= k < late and text[k] == " "
    assert k >= 20 and not text[:k].rstrip()[-1:].isdigit() and not text[k:].split()[0][:1].isdigit()


def test_a_comma_inside_the_window_still_wins_and_one_past_n_does_not():
    t = "Your card is blocked now, and a new one will reach you in about five working days by post."
    assert fa.first_cut(t, 40) == t.index(",") + 1
    assert fa.first_cut(t, 44) == t.index(",") + 1
    late = "I will look into the recent charges on your account right now, and then tell you what I see."
    assert fa.first_cut(late, 30) != late.index(",") + 1


def test_word_boundary_fallback_when_no_clause():
    t = "I would be glad to look into the recent charges on your savings account for you right away today"
    k = fa.first_cut(t, 50)
    assert k is not None and 50 <= k < len(t) and t[k] == " "


def test_a_fixed_sentence_is_never_cut():
    fixed = max(fa.sentences(), key=len)
    assert fixed in fa.fixed_keys().values()
    monkey = fa.first_chunk_chars  # noqa: F841
    assert run(fixed, n=20) == [fixed]
    assert run(fixed, n=20, pieces=5) == [fixed]


def test_keys_of_fixed_lines_are_unchanged(monkeypatch):
    before = dict(fa.fixed_keys())
    fa.fixed_keys.cache_clear()
    monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", "30")
    assert fa.fixed_keys() == before and fa.sentences() == tuple(dict.fromkeys(before.values()))


def test_non_ascii_text_is_kept_whole_or_cut_losslessly():
    t = "Je peux vous aider avec votre carte aujourd'hui, y compris la bloquer, la remplacer, ou vérifier l'activité récente."
    out = run(t)
    assert " ".join(out) == t
    zh = "我可以帮助您处理银行卡问题包括挂失补发以及查询最近的交易记录和账户余额信息还有其他相关服务内容"
    assert fa.first_cut(zh, 50) is None and run(zh) == [zh]


def test_a_fixed_prefix_arriving_token_by_token_stays_whole():
    fixed = max(fa.sentences(), key=len)
    assert run(fixed, n=20, pieces=1) == [fixed]
    assert run(fixed, n=20, pieces=3) == [fixed]


REPLY = ("I'm sorry to hear your card is missing, and I can freeze it for you right now so nobody else can use it "
         "while we sort out a replacement. Shall I go ahead?")
MASKED = ("I can see the card ending [number withheld] and the card ****1234 on your account, so tell me which one "
          "you would like me to freeze for you today.")
PER_CHAR = 0.036


def speak(text: str, first: str | None) -> tuple[float, list[str]]:
    """Seconds from the reply's first token to its first audio frame, and the text of every synthesis request, through
    the library's StreamAdapter with the session's tokenizer and a voice whose synthesis takes PER_CHAR a character.
    The text arrives in model-sized pieces, as the checked reply does."""
    import time

    import virtual_clock
    from fake_audio import FakeTTS
    from livekit.agents import tts as tts_lib

    class SlowVoice(FakeTTS):
        def synthesize(self, text, *, conn_options=None):
            stream = super().synthesize(text)
            run = stream._run

            async def slow(emitter):
                await asyncio.sleep(len(text) * PER_CHAR)
                await run(emitter)
            stream._run = slow
            return stream

    if first is not None:
        os.environ["SPEECH_FIRST_CHUNK_CHARS"] = first

    async def go():
        voice = SlowVoice(seconds=0.05)
        adapter = tts_lib.StreamAdapter(tts=voice, sentence_tokenizer=fa.sentence_tokenizer())
        start = time.monotonic()
        first_audio = None
        async with adapter.stream() as stream:
            for i in range(0, len(text), 6):
                stream.push_text(text[i:i + 6])
            stream.end_input()
            async for _ in stream:
                first_audio = first_audio or time.monotonic() - start
        return first_audio, voice.requests
    try:
        return virtual_clock.run(go())
    finally:
        os.environ.pop("SPEECH_FIRST_CHUNK_CHARS", None)


def test_the_default_first_chunk_brings_the_first_audio_forward_with_the_text_exact():
    whole, asked_whole = speak(REPLY, "0")
    cut, asked_cut = speak(REPLY, None)
    assert len(asked_whole[0]) > 120 and len(asked_cut[0]) <= 60
    assert asked_cut[0].strip() == "I'm sorry to hear your card is missing,"
    assert whole - cut > 2.5 and cut < 1.6
    assert " ".join(s.strip() for s in asked_cut[:2]) == REPLY.split(" Shall")[0]


def test_a_masked_value_is_never_split_by_the_first_chunk():
    _, asked = speak(MASKED, "70")
    assert len(asked) >= 2 and " ".join(" ".join(asked).split()) == MASKED
    assert any("[number withheld]" in a for a in asked) and any("****1234" in a for a in asked)


def _digits_kept(text: str, asked: list[str]) -> None:
    """No request ends or starts on a spoken number word: the digits or amount are in one request."""
    assert " ".join(" ".join(asked).split()) == " ".join(text.split())
    for a, b in zip(asked, asked[1:]):
        if a.rstrip()[-1] in ".!?":
            continue
        assert not ({a.split()[-1].strip(",.").lower(), b.split()[0].strip(",.").lower()} & fa._NUMBER_WORDS), (a, b)


def test_spoken_masked_digits_are_never_split():
    from synapse.guard import mask_speech
    for raw in ("I can see the card 4111111111111111 on your account and the savings account under your name too.",
                "Your card number 4111 1111 1111 1234 is the one I would freeze for you if you say yes to me now."):
        spoken = mask_speech(raw)
        assert "ending" in spoken
        for n in ("40", "50", "60", "80"):
            _, asked = speak(spoken, n)
            _digits_kept(spoken, asked)


def test_an_amount_in_words_is_never_cut_at_any_length():
    s = "I'll open a dispute for the one thousand two hundred pounds and fifty pence payment to the shop today."
    for n in range(20, 101):
        if (k := fa.first_cut(s, n)) is not None:
            _digits_kept(s, [s[:k], s[k:]])


@pytest.mark.parametrize("line", [
    lines.readback("debit", "1111"), lines.readback("credit", "4821"), lines.order_readback("debit", "1111"),
    lines.order_readback("credit", "4821"), lines.order_done("debit", "1111"),
    lines.dispute_readback("one thousand two hundred pounds and fifty pence", "Amazon Marketplace", "the twenty first of November"),
    lines.dispute_readback("forty two pounds", "Tesco Superstore", "the third of December"),
])
def test_code_read_backs_keep_their_digits_and_amounts_whole(line):
    for pieces in (None, 1, 5):
        out = run(line, n=60, pieces=pieces)
        _digits_kept(line, out)
    _, asked = speak(line, None)
    _digits_kept(line, asked)


def test_chunks_joined_equal_the_original_over_random_streams():
    import random
    rng = random.Random(1234)
    words = ["card", "balance", "1,200.55", "Dr.", "Smith", "[redacted]", "****1234", "4", "5", "now,", "and", "é", "please;",
             "today:", "-", "100%", "you", "the", "account."]
    for _ in range(150):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(5, 45)))
        out = run(text, n=rng.choice([20, 40, 50, 80]), pieces=rng.choice([1, 2, 3, 7, 1000]))
        assert " ".join(" ".join(out).split()) == " ".join(text.split()), text


@pytest.mark.parametrize("text", [
    "Our service centres are open Monday to Friday from 9am to 5pm and Saturday 9am to noon.",
    "Our service centres are open Monday to Friday 9am to 5pm Saturday 9am to 1pm and closed on Sunday.",
    "Our service centres are open Monday to Friday between 9am and 5pm and Saturday 9am to noon and are closed on "
    "Sundays and public holidays throughout the year except where a branch notice says otherwise.",
])
def test_refused_first_boundary_falls_back_to_an_earlier_word_boundary(text):
    k = fa.first_cut(text, 60)
    assert k is not None and 30 <= k < 60 and text[k] == " "
    assert not text[:k].split()[-1][0].isdigit() and not text[k:].split()[0][0].isdigit()


def test_refused_cut_beside_figures_everywhere_still_refuses():
    t = "Your balance is 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25 26 27 28 29 30 31 32 dollars"
    assert fa.first_cut(t, 60) is None


def test_short_text_unchanged_by_the_backward_fallback():
    assert fa.first_cut("Open Monday to Friday 9am to 5pm and Saturday 9am to noon.", 60) is None

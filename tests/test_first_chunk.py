"""SPEECH_FIRST_CHUNK_CHARS: the first sentence of a reply is cut once and early; nothing else changes."""
import asyncio

import pytest

from synapse.workers import fixed_audio as fa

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


def test_defaults_off_and_validated(monkeypatch):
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


def test_word_boundary_fallback_when_no_clause():
    t = "I would be glad to look into the recent charges on your savings account for you right away today"
    k = fa.first_cut(t, 50)
    assert k is not None and 50 <= k < len(t) and t[k] == " "


def test_a_fixed_sentence_is_never_cut():
    fixed = max(fa.sentences(), key=len)
    assert fixed in fa.fixed_keys().values()
    monkey = fa.first_chunk_chars  # noqa: F841
    assert run(fixed, n=20) == [fixed]  # whole, so its cached audio is used
    assert run(fixed, n=20, pieces=5) == [fixed]


def test_keys_of_fixed_lines_are_unchanged(monkeypatch):
    before = dict(fa.fixed_keys())
    fa.fixed_keys.cache_clear()
    monkeypatch.setenv("SPEECH_FIRST_CHUNK_CHARS", "30")
    assert fa.fixed_keys() == before and fa.sentences() == tuple(before.values())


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


def test_chunks_joined_equal_the_original_over_random_streams():
    import random
    rng = random.Random(1234)
    words = ["card", "balance", "1,200.55", "Dr.", "Smith", "[redacted]", "****1234", "4", "5", "now,", "and", "é", "please;",
             "today:", "-", "100%", "you", "the", "account."]
    for _ in range(150):
        text = " ".join(rng.choice(words) for _ in range(rng.randint(5, 45)))
        out = run(text, n=rng.choice([20, 40, 50, 80]), pieces=rng.choice([1, 2, 3, 7, 1000]))
        assert " ".join(" ".join(out).split()) == " ".join(text.split()), text

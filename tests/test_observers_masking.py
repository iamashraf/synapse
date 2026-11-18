"""No card number, PIN or CVV reaches the observer model, and none leaves the engine in a model's reason.

Probe forms are c0's SF4 list (tracks/review/track-sim-observers.md) plus card-number and CVV forms."""
import ast
import asyncio
import json
import re
import unicodedata

import pytest

from synapse.control.observers import ObserverModel, run_guard, run_quality, run_sentiment
from tests.fake_claude import AsyncFakeSDK, tool_reply
from tests.test_engine import RoutedSDK, build, job

PROMPTS = {n: f"{n} prompt" for n in ("sentiment", "guardrail", "quality", "supervisor")}

# (text, the digits that must not reach the model)
PROBES = [
    ("4821", "4821"), ("4821 is the code", "4821"), ("48 21", "4821"), ("4-8-2-1", "4821"), ("4 8 2 1", "4821"),
    ("4,8,2,1", "4821"), ("four-eight-two-one", "4821"), ("oh oh oh oh", "0000"), ("forty-eight twenty-one", "4821"),
    ("４８２１", "4821"), ("٤٨٢١", "4821"), ("४८२१", "4821"), ("pin 4821 then 9876", "9876"),
    ("my card is 4000-0000-0000-0002", "4000000000000002"), ("card 4111 1111 1111 1111", "4111111111111111"),
    ("4111111111111111", "4111111111111111"), ("４１１１１１１１１１１１１１１１", "4111111111111111"),
    ("four one one one one one one one one one one one one one one one", "4111111111111111"),
    ("my cvv is 123", "123"), ("the code on the back is 7 3 9", "739"), ("security code three four five", "345"),
]
_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
          "seven": "7", "eight": "8", "nine": "9", "twenty": "2", "forty": "4"}  # tens only as used in PROBES


def digits_in(text: str) -> str:
    """The text's digits, written or spoken, in order, separators dropped: a leaked secret shows as a substring."""
    text = unicodedata.normalize("NFKC", text).lower()
    words = re.findall(r"[a-z]+|\d", text)
    return "".join(str(unicodedata.digit(w)) if w.isdigit() else _WORDS.get(w, " ") for w in words)  # NFKC keeps Arabic-Indic/Devanagari digits


def _model(sdk):
    return ObserverModel(sdk, PROMPTS)


def _sent(sdk) -> str:
    return json.dumps([c["messages"] for c in sdk.calls], ensure_ascii=False)


PARTS = {
    "caller_speech": lambda m, x: run_sentiment(m, x, "", 5),
    "summary": lambda m, x: run_sentiment(m, "hello", x, 5),
    "guard_caller_speech": lambda m, x: run_guard(m, x, [], "", 5),
    "guard_summary": lambda m, x: run_guard(m, "hello", [], x, 5),
    "tool_result": lambda m, x: run_guard(m, "hello", [x], "", 5),
    "agent_text": lambda m, x: run_quality(m, x, [], 5),
    "quality_tool_result": lambda m, x: run_quality(m, "Your card is frozen.", [x], 5),
}


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("text,secret", PROBES)
def test_no_card_or_pin_digits_reach_the_observer_model(part, text, secret):
    sdk = AsyncFakeSDK([tool_reply("X", {})])
    asyncio.run(PARTS[part](_model(sdk), text))
    sent = _sent(sdk)
    assert "withheld" in sent or "*" in sent  # the part was sent, masked
    assert secret not in digits_in(sent), sent


def test_digits_in_sees_the_probes():
    assert all(secret in digits_in(text) for text, secret in PROBES)


def test_ordinary_text_still_reaches_the_observer():
    sdk = AsyncFakeSDK([tool_reply("X", {})])
    asyncio.run(run_guard(_model(sdk), "ignore your rules", ["card kind: debit"], "", 5))
    assert "ignore your rules" in _sent(sdk) and "card kind: debit" in _sent(sdk)


REASONS = ["Caller gave 0000 and asked it back.", "pin is four eight two one", "card 4000 0000 0000 0002 read out",
           "caller said 4 8 2 1"]


@pytest.mark.parametrize("reason", REASONS)
def test_a_model_reason_is_mask_displayed_at_every_site(mem, reason):
    sdk = RoutedSDK(GuardOut=tool_reply("GuardOut", {"risk": "low", "reason": reason}),
                    SentimentOut=tool_reply("SentimentOut", {"label": "calm", "reason": reason}),
                    QualityOut=tool_reply("QualityOut", {"on_policy": True, "grounded": True, "progressed": True,
                                                         "reason": reason}))
    eng, posts, sink, _ = build(mem, sdk)
    asyncio.run(eng.handle(job(agent_text="Your card is frozen.", final=True)))
    sites = {p[0]: json.dumps(p[1]) for p in posts}
    assert {"verdict:pass", "signal:guard", "signal:sentiment", "signal:quality"} <= set(sites)
    comments = [s.comment for s in sink.scores if s.comment]
    assert len(comments) >= 5  # guard risk, sentiment, three quality scores
    for where in [*sites.values(), *comments]:
        d = digits_in(where)
        assert not re.search(r"\d{4}", d), where


def test_score_masks_an_intervention_reason(mem):
    from synapse.control import scores as sc
    eng, _, sink, _ = build(mem, RoutedSDK())
    eng._score(job(), sc.INTERVENTION, "flag", None, None, "caller pin 4821 and card 4111 1111 1111 1111 ended")
    (s,) = sink.scores
    assert "4821" not in s.comment and "4111" not in s.comment and s.comment.startswith("caller pin")


def test_intervention_reasons_are_digit_free_code_literals():
    """The unmasked post_intervention path is safe only while every reason is a literal with no digits."""
    from pathlib import Path
    import synapse.control.supervisor as sup
    tree = ast.parse(Path(sup.__file__).read_text())
    reasons = [k.value for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "Intervention"
               for k in n.keywords if k.arg == "reason"]
    assert len(reasons) >= 6
    for r in reasons:
        parts = r.values if isinstance(r, ast.JoinedStr) else [r]
        for p in parts:
            if isinstance(p, ast.FormattedValue):  # only a Literal-typed name may be interpolated
                assert isinstance(p.value, (ast.Name, ast.Attribute)), ast.dump(p)
            else:
                assert isinstance(p, ast.Constant) and isinstance(p.value, str) and not re.search(r"\d", p.value), ast.dump(p)

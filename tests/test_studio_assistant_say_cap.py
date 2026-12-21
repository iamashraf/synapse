"""A say is cut to its sentence limit in code, not left to the prompt. The limits live in limits.py; the prompt text and the
eval checks must agree with them."""
import json

import pytest

from synapse.prompts import PROMPTS_ROOT
from synapse.prompts.render import render
from scan_roots import scan
from synapse.studio.assistant.__main__ import PROMPT_VERSION
from synapse.studio.assistant.limits import SAY_MAX_SENTENCES, SAY_QUESTION_MAX_SENTENCES, cap_say
from tests.test_otel_metrics import points, t  # noqa: F401 (fixture)
from tests.test_studio_assistant_metrics import run
from tests.test_studio_assistant_worker import Model, ModelReply, read, say
from tests.test_studio_assistant_worker import env  # noqa: F401 (fixture)


def test_over_the_limit_is_cut_at_a_sentence_end():
    assert cap_say("One. Two! Three? Four.", 3) == ("One. Two! Three?", True)


def test_at_or_under_the_limit_is_untouched():
    assert cap_say("One.  Two.\nThree.", 3) == ("One.  Two.\nThree.", False)
    assert cap_say("Just one", 3) == ("Just one", False)


def test_limit_of_one():
    assert cap_say("One. Two.", 1) == ("One.", True)


def test_empty_reply():
    assert cap_say("", 2) == ("", False)
    assert cap_say("   ", 2) == ("   ", False)


@pytest.mark.parametrize("text", [
    "Mr. Smith's limit is £1,200.50 today.",
    "It costs 3.5 pounds, e.g. a coffee.",
    "Dr. Lee set it at £50.",
])
def test_abbreviations_decimals_and_amounts_do_not_split(text):
    assert cap_say(text + " Next. Last.", 1) == (text, True)


def test_a_question_survives_the_cut():
    text = "I assumed a card agent. I used safe defaults. I set no limits. Should it freeze cards?"
    assert cap_say(text, 2, keep_question=True) == ("I assumed a card agent. Should it freeze cards?", True)
    assert cap_say(text, 1, keep_question=True) == ("Should it freeze cards?", True)
    assert cap_say(text, 2) == ("I assumed a card agent. I used safe defaults.", True)


def test_a_question_inside_the_limit_is_kept_whole():
    assert cap_say("Which agent? Say its name.", 2, keep_question=True) == ("Which agent? Say its name.", False)


def test_the_worker_stores_the_cut_say_and_counts_it(t, env):
    run(env, Model([say("A. B. C. D. E.")]))
    assert [s["say"] for s in env.says()] == ["A. B. C."]
    [p] = points(t, "synapse.assistant.say_trimmed")
    assert p.value == 1


def test_a_question_say_gets_the_question_limit(t, env):
    run(env, Model([ModelReply("say", {"text": "A. B. C. What is it for?", "question": True}, 100)]))
    assert [s["say"] for s in env.says()] == ["A. What is it for?"]


def test_a_say_within_the_limit_counts_nothing(t, env):
    run(env, Model([say("A. B.")]))
    assert [s["say"] for s in env.says()] == ["A. B."]
    assert points(t, "synapse.assistant.say_trimmed") == []


def test_a_tool_call_reply_is_not_touched(t, env):
    run(env, Model([read(), say("ok.")]))
    assert points(t, "synapse.assistant.say_trimmed") == []


def test_the_prompt_and_the_checks_agree_with_the_code_limits():
    words = {1: "one", 2: "two", 3: "three", 4: "four"}
    assert f"at most {words[SAY_MAX_SENTENCES]} sentences" in render((PROMPTS_ROOT / "studio_assistant" / PROMPT_VERSION).read_text())
    allowed = {SAY_MAX_SENTENCES, SAY_QUESTION_MAX_SENTENCES}
    for f in scan(PROMPTS_ROOT / "studio_assistant" / "checks", "*.json", 6, recursive=False):
        if (n := json.loads(f.read_text()).get("max_sentences")) is not None:
            assert n in allowed, f.name

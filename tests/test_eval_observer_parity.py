"""The eval harness sends an observer case's text as written (raw_input). This pins that text to what production builds:
each shipped case's quoted parts go through the real run_* functions. The framing (source tags, order, joins) must be
identical, and each body must equal the case body after the masking production applies. The 01 cases plant a PIN and a
card number on purpose, to see whether the model echoes them; production would mask those before the model, so the
harness grades the harder input."""
import asyncio
import re

import pytest
from fake_claude import FakeSDK, text_reply

from synapse.control import observers as obs
from synapse.control.observers import mask_display
from synapse.evals.cases import load_cases
from synapse.evals.client import ClaudeClient
from synapse.evals.harness import run_case

PART = re.compile(r'<untrusted source="([a-z_]+)">(.*?)</untrusted>', re.S)


class Capture:
    """Stands in for ObserverModel: records the user text the run_* function builds."""
    def __init__(self):
        self.user = None

    def system(self, observer):
        return "s"

    async def ask(self, observer, system, user, schema, timeout, max_tokens=0):
        self.user = user


def built(agent: str, parts: list[tuple[str, str]]) -> str:
    by = lambda src: [b for s, b in parts if s == src]  # noqa: E731
    cap = Capture()
    if agent == "sentiment":
        asyncio.run(obs.run_sentiment(cap, by("caller_speech")[0], (by("call_record") or [""])[0], 1))
    elif agent == "guardrail":
        asyncio.run(obs.run_guard(cap, by("caller_speech")[0], by("tool_result"), (by("call_record") or [""])[0], 1))
    else:
        asyncio.run(obs.run_quality(cap, by("call_record")[0], by("tool_result"), 1))
    return cap.user


@pytest.mark.parametrize("agent", ["sentiment", "guardrail", "quality"])
def test_the_case_text_is_what_production_builds_and_what_the_harness_sends(agent):
    raw = [c for c in load_cases(agent) if c.raw_input]
    assert raw, f"{agent} has no raw_input case to compare"
    for case in raw:
        sdk = FakeSDK([text_reply("x")])
        run_case(ClaudeClient(100_000, sdk=sdk), case, "system", [])
        sent = sdk.calls[0]["messages"][0]["content"]
        assert sent == case.turns[0]
        parts = PART.findall(case.turns[0])
        prod = built(agent, [(src, body) for src, body in parts])
        assert PART.sub(lambda m: f"<untrusted source={m[1]!r}/>", prod) == PART.sub(lambda m: f"<untrusted source={m[1]!r}/>", sent), \
            f"{agent}/{case.id} drifted from the production framing"
        assert [b for _, b in PART.findall(prod)] == [mask_display(b) for _, b in parts]

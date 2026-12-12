import pytest

from synapse.guard.topics import hit


@pytest.mark.parametrize("text", ["I share a house with my sister", "my shares of the bill", "is that legal tender", "legally my name is Sam", "he shares it to buy food"])
def test_an_ordinary_line_is_not_a_blocked_topic(text):
    assert not hit(text, ["investment_advice", "legal_advice"])


@pytest.mark.parametrize("text,topic", [("should I buy shares in it", "investment_advice"), ("the share price fell", "investment_advice"), ("which shares should I buy", "investment_advice"),
                                        ("I need legal advice", "legal_advice"), ("I want to sue them", "legal_advice")])
def test_the_real_ask_still_hits(text, topic):
    assert hit(text, [topic])

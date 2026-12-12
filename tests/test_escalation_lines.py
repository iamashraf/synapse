import re

import pytest

from synapse.escalation.model import LINE_KEYS
from synapse.workers import escalation_lines as lines

ESCALATION_EXPECTED = [
    ("queued", "I'll get a member of our team for you. It may take a minute or two."),
    ("reassure", "Thanks for waiting. You're still in the queue for the team."),
    ("nobody", "There's no one on the team free right now, so I'll keep helping you myself."),
    ("outside_hours", "Our team isn't available at the moment, so I'll keep helping you myself."),
    ("timeout", "I'm sorry, the team is still busy. I'll carry on helping you, and you can ask again at any time."),
    ("accepted", "Thanks for waiting. I'm putting you through to {display_name} now."),
    ("back_to_ai", "Hi, it's the assistant again. Let me pick up from here."),
    ("transferred", "I'm passing you to another team. It may take a minute or two."),
    ("holding", "One moment, please. I'm checking who on the team is free to take your call."),
    ("escalation_limit", "I can't ask the team again just now, so I'll keep helping you myself. You can also start a chat or call back later."),
]


def test_transferred_line_is_plain_continuity():
    assert lines.escalation_line("transferred") == "I'm passing you to another team. It may take a minute or two."


@pytest.mark.parametrize("key,text", ESCALATION_EXPECTED)
def test_line_text_is_exactly_the_console_text(key, text):
    assert lines.ESCALATION[key] == text


def test_line_keys_equal_the_call_state_key_set():
    assert set(lines.ESCALATION) == set(LINE_KEYS)


def test_unknown_key_gives_none():
    assert lines.escalation_line("nope") is None


def test_accepted_line_uses_a_safe_display_name_only():
    assert "putting you through to Sam now" in lines.escalation_line("accepted", "Sam")
    for bad in ("Sam<script>", "A" * 41, None):
        assert "to a colleague now" in lines.escalation_line("accepted", bad)


def test_no_line_has_an_em_dash_or_a_placeholder_left_over():
    for key in LINE_KEYS:
        out = lines.escalation_line(key, "Sam")
        assert "—" not in out and not re.search(r"[{}]", out)

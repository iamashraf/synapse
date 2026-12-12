import re

import pytest

from synapse.escalation.model import LINE_KEYS
from synapse.workers import escalation_lines as lines

ESCALATION_EXPECTED = [
    ("queued", "I'll get a member of our team for you. It may take a minute or two."),
    ("reassure", "Thanks for waiting. You're still in the queue for the team."),
    ("nobody", "Nobody on the team is free right now, so I'll keep helping you. What do you need?"),
    ("outside_hours", "Our team isn't available right now, so I'll keep helping you. What do you need?"),
    ("timeout", "Sorry, the team is still busy. I'll keep helping you. What do you need?"),
    ("accepted", "Thanks for waiting. I'm putting you through to {display_name} now."),
    ("back_to_ai", "Hi, it's the assistant again. Let me pick up from here."),
    ("transferred", "I'm passing you to another team. It may take a minute or two."),
    ("holding", "Just a moment, please. I'm checking who on the team is free to take your call."),
    ("escalation_limit", "I can't ask the team again just now. Would you like me to keep helping, or would you rather call back later?"),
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


def test_shared_md_is_unchanged_and_the_judgment_rules_live_in_the_composer():
    from pathlib import Path
    from synapse.studio.compose import CLOSING, FROZEN_LIBRARY
    shared = (Path(__file__).parent.parent / "prompts" / "shared.md").read_text()
    assert "End every turn" not in shared and "judgment" not in shared
    block = FROZEN_LIBRARY["conversation_judgment"]
    assert "conversation_judgment" in CLOSING
    assert "Never promise a callback" in block and "Do not ask a question when the caller says goodbye" in block
    assert "plain words what is happening" in block and "Never end by asking whether they need anything else" in block
    assert "end every turn" not in block.lower()


def test_dead_end_and_error_lines_carry_a_next_step_and_the_rest_are_statements():
    from synapse.workers import lines as w
    offers = [*(lines.ESCALATION[k] for k in lines.DEAD_ENDS), w.UNAVAILABLE, w.HOP_LIMIT, w.TRANSFER_NOT_POSSIBLE,
              w.FREEZE_FAILED, w.CHANGE_FAILED, w.ESCALATION_FAILED]
    assert all(t.endswith("?") for t in offers), [t for t in offers if not t.endswith("?")]
    statements = [w.CHANGE_DONE, w.FREEZE_ALREADY, w.ORDER_ALREADY, w.ESCALATION_NOTED, w.KNOWLEDGE_DOWN, w.ACK_LINE,
                  lines.ESCALATION["accepted"], lines.ESCALATION["reassure"]]
    assert not any(t.endswith("?") for t in statements), [t for t in statements if t.endswith("?")]


def test_greeting_asks_how_it_can_help():
    from synapse.workers import lines as w
    assert w.GREETING == "Hello, how can I help you today?"

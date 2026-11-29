"""A voice caller is told exactly how to verify on the page: the Enter PIN button, then Send PIN. Chat wording is unchanged."""
from synapse.workers import lines
from synapse.workers import verify

HOW = ("Tap Enter PIN on the page, then type your customer ID, your card's last four digits and your PIN, "
       "press Send PIN, then tell me when you're done. Don't say them aloud.")


def test_voice_keypad_entry_line_is_concrete():
    assert lines.KEYPAD_ENTRY == "First I need to check who you are. " + HOW


def test_voice_failed_line_points_at_the_same_steps():
    assert lines.VOICE_FAILED == "I couldn't verify you by voice. " + HOW


def test_chat_keypad_entry_is_unchanged():
    assert lines.CHAT.KEYPAD_ENTRY == ("First I need to check who you are. Please enter your details on the on-screen keypad, "
                                       "then tell me when you're done.")


def test_voice_tool_result_tells_the_model_what_to_say_and_never_to_ask_aloud():
    assert verify._NOT_VERIFIED_VOICE == (
        "not verified: use the keypad on the page. Tell the caller: tap Enter PIN, type the customer ID, the last four "
        "digits of the card and the PIN, press Send PIN, then say done. Never ask for them aloud.")
    # the chat gate's result: a pure chat has no keypad, so it never sends the caller to one
    assert "use the keypad" not in verify._NOT_VERIFIED and "try again here in the chat" in verify._NOT_VERIFIED


def test_voice_lines_pass_the_naturalness_length_limits():
    from synapse.evals import naturalness as n
    for text in (lines.KEYPAD_ENTRY, lines.VOICE_FAILED):
        assert len(text.split()) <= n.MAX_WORDS and len(n._sentences(text)) <= n.MAX_SENTENCES

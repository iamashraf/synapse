"""A bank's published number, printed in a public passage the reply cited, reaches the caller; a caller's number never does."""
from synapse.callstate.transcript import add_line, mask, view
from synapse.guard import mask_display, mask_keeping_numbers, mask_speech, public_numbers
from synapse.workers.output import MaskCheck

PASSAGE = ("The main phone number for general enquiries is 020 7946 0100, open Monday to Friday 8am to 8pm.\n"
           "| Calling from abroad | +44 20 7946 0100 | Same hours |\nWrite to PO Box 0000. We reply within 5 working days.")
REPLY = "Our general enquiries number is 020 7946 0100, open 8am to 8pm."


def test_public_numbers_are_the_phone_length_runs_a_passage_prints():
    assert public_numbers([PASSAGE]) == ["020 7946 0100", "+44 20 7946 0100"]  # "0000" and "5" are too short to keep


def test_a_kept_number_passes_the_display_and_speech_maskers():
    keep = public_numbers([PASSAGE])
    assert mask_keeping_numbers(REPLY, keep) == REPLY
    assert mask_keeping_numbers(REPLY, keep, mask_speech) == REPLY
    assert "[number withheld]" in mask_display(REPLY) and "ending" in mask_speech(REPLY)  # no keep list: masked as before


def test_a_caller_number_on_the_same_line_is_still_masked():
    keep = public_numbers([PASSAGE])
    for secret in ("4111 1111 1111 1234", "4111111111111234", "4821", "40118823"):
        out = mask_keeping_numbers(f"Call 020 7946 0100 about {secret}.", keep)
        assert "020 7946 0100" in out and secret not in out and "[number withheld]" in out


def test_a_kept_number_joined_to_more_digits_is_masked_whole():
    keep = public_numbers([PASSAGE])
    for text in ("Card 020 7946 0100 4821 is yours.", "Ref 9020 7946 0100."):
        assert "7946" not in mask_keeping_numbers(text, keep)


def test_only_phone_length_values_are_kept():
    for short in ("4821", "1234 5678 1234 5678", "0000"):  # a PIN, a card number (16 digits), a short code
        assert short not in mask_keeping_numbers(f"It is {short}.", [short])


def test_mask_check_keeps_the_reply_numbers_only():
    assert MaskCheck(lambda: public_numbers([PASSAGE])).push(REPLY) == [REPLY]
    assert MaskCheck().push(REPLY) == [mask_speech(REPLY)]
    assert "4111" not in MaskCheck(lambda: public_numbers([PASSAGE])).push("Card 4111 1111 1111 1234, call 020 7946 0100.")[0]


def test_callstate_keeps_the_grounding_public_number_when_stored_and_read():
    lines = []
    g = {"status": "answered", "sources": [], "public": ["020 7946 0100"]}
    line = add_line(lines, "agent", REPLY + " Your card 4111 1111 1111 1234.", 1, "2026-01-01T00:00:00Z", grounding=g)
    assert "020 7946 0100" in line["text"] and "4111" not in line["text"]
    assert "020 7946 0100" in view(lines)[0]["text"]
    assert "020 7946 0100" not in add_line([], "agent", REPLY, 1, "2026-01-01T00:00:00Z")["text"]  # no grounding: masked
    assert "020 7946 0100" not in mask(REPLY, final=False, keep=["020 7946 0100"])  # a line still being spoken: every run masked


def test_the_worker_lists_only_numbers_it_said_from_a_cited_public_passage():
    from synapse.workers.knowledge import Grounding
    g = object.__new__(Grounding)
    g._gate = 0.9
    pub = {"passage_id": "c#1", "document": "c", "heading_path": "Contact", "effective_date": "2026-01-01", "audience": "public", "text": PASSAGE}
    hidden = {**pub, "passage_id": "v#1", "audience": "verified", "text": "Premier line 020 7946 0150."}
    out = g._grounding("cited", ["c#1", "v#1"], [pub, hidden], {}, REPLY + " Premier is 020 7946 0150.")
    assert out["public"] == ["020 7946 0100"]  # not the verified passage's number, not the abroad number it did not say
    assert "public" not in g._grounding("cited", ["v#1"], [hidden], {}, "Premier is 020 7946 0150.")


def test_the_record_keeps_a_published_number_from_any_public_passage_the_reply_was_shown():
    from synapse.workers.knowledge_record import Recording
    shown = [{"audience": "public", "text": "Call us on 020 7946 0100."}, {"audience": "verified", "text": "Your own line is 020 7946 0199."}]
    assert Recording._published(shown) == ["020 7946 0100"]  # a verified passage's number is never kept
    assert Recording._published([]) == []


def test_a_published_number_passes_in_any_written_form_of_the_same_number():
    keep = public_numbers([PASSAGE])
    for form in ("020 7946 0100", "0207 946 0100", "02079460100", "020-7946-0100", "+44 20 7946 0100", "+442079460100"):
        assert mask_keeping_numbers(f"Call us on {form}.", keep) == f"Call us on {form}.", form


def test_the_allow_list_is_exact_never_a_phone_pattern():
    keep = public_numbers([PASSAGE])
    for other in ("020 7946 0199", "0207 946 0199", "+44 20 7946 0199", "07700 900123", "+44 7700 900123"):
        assert "946" not in mask_keeping_numbers(f"Call {other}.", keep) and "900" not in mask_keeping_numbers(f"Call {other}.", keep), other
    assert "7946" not in mask_keeping_numbers("Call 020 7946 0100.", [])  # no keep list: nothing passes
    assert "4821" not in mask_keeping_numbers("Call 020 7946 0100 4821.", keep)  # a digit joined on: not the whole number


def test_only_an_agent_line_keeps_a_number_when_the_lines_are_mixed():
    keep = public_numbers([PASSAGE])
    out = mask_keeping_numbers("Caller: 020 7946 0100\nAgent: call 0207 946 0100", keep, agent_only="Agent:")
    assert out.split("\n")[0] == "Caller: [number withheld]" and out.endswith("Agent: call 0207 946 0100")

import pytest

from synapse.callstate.transcript import add_line, view
from synapse.console.masking import mask_text
from synapse.guard import mask_display
from synapse.guard.fixed_lines import FIXED
from synapse.workers import lines

V = lines.CHAT.VERIFY


@pytest.mark.parametrize("line", [V.ASK_DOB, V.ASK_CODE, V.ID_RETRY])
def test_fixed_lines_read_as_written_in_every_layer(line):
    assert line in FIXED
    assert mask_text(line) == line == mask_display(line, "c1")
    rows: list[dict] = []
    add_line(rows, "agent", line, 0, "2026-11-29T10:00:00Z", call_id="c1")
    assert rows[0]["text"] == line and view(rows)[0]["text"] == line


def test_caller_secrets_and_edited_lines_stay_masked():
    assert "[number withheld]" in mask_text("my date of birth is 3 June 1975")
    assert "482913" not in mask_text("482913")
    assert "[number withheld]" in mask_text(V.ASK_DOB + " 14 March 1988")  # only a whole-text match is exempt
    rows: list[dict] = []
    add_line(rows, "agent", V.ASK_DOB, 0, "2026-11-29T10:00:00Z", call_id="c2")  # the cue still opens the strict window
    add_line(rows, "caller", "4 8 2", 1, "2026-11-29T10:00:01Z", call_id="c2")
    assert "4 8 2" not in rows[1]["text"]


def test_card_lines_reach_the_transcript_with_the_digits_withheld():
    # e2e/tests/lost-card.spec.mjs and one-session.spec.mjs match these exact texts; which card it was they read from the audit
    for line, masked in ((lines.readback("debit", "1111"), "I'll freeze your debit card ending [number withheld]. Shall I go ahead?"),
                         (lines.frozen_line("debit", "4821"), "Done. Your debit card ending [number withheld] is now frozen.")):
        rows: list[dict] = []
        add_line(rows, "agent", line, 0, "2026-11-29T10:00:00Z", call_id="c3")
        assert rows[0]["text"] == view(rows)[0]["text"] == mask_text(rows[0]["text"]) == masked


def _code_lines():
    return sorted({*lines.fixed_lines(), *(v for v in vars(V).values() if isinstance(v, str)),
                   lines.CHAT.KEYPAD_ENTRY, lines.CHAT.MODEL_TROUBLE, lines.CHAT.MODEL_CLOSING})


@pytest.mark.parametrize("cue", [None, "Please type your PIN."])  # a live cue makes every number word strict
@pytest.mark.parametrize("line", _code_lines())
def test_every_code_owned_line_reads_as_written(line, cue):
    # "your card's last four digits", "about ten seconds", "a minute or two", "One moment" are wording, not caller data
    call = f"c9-{abs(hash((line, cue)))}"  # its own call: the cue window counts lines per call
    rows: list[dict] = []
    if cue:
        add_line(rows, "agent", cue, 0, "2026-11-29T10:00:00Z", call_id=call)
    add_line(rows, "agent", line, 1, "2026-11-29T10:00:01Z", call_id=call)
    assert mask_text(line) == line == rows[-1]["text"] == view(rows)[-1]["text"]


def test_the_keypad_line_exemption_is_whole_text_only():
    assert "[number withheld]" in mask_text("my card's last four digits are four eight two one")
    assert "4821" not in mask_text(lines.KEYPAD_ENTRY + " 4821")
    assert "four" not in mask_display("last four digits 4821", "c10").replace("[number withheld]", "")

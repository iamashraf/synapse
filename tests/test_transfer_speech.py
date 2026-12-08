"""The speak-before-transfer check on hand-written transcripts."""
from synapse import specialists
from synapse.studio.load_agent import load_agent
from synapse.evals.transfer_speech import check_no_speech_before_transfer as check
from synapse.workers import lines

TEAM = "lost_card"
load_agent(TEAM)  # its transfer line is built from the pinned routing menu
XFER = lines.transfer_line(TEAM)


def a(text, **kw):
    return {"at": 1.0, "who": "agent", "text": text, **kw}


def c(text):
    return {"at": 1.0, "who": "caller", "text": text}


def test_a_clean_handoff_passes():
    r = check([c("I lost my card"), a(XFER)])
    assert r.passed and r.evidence == []


def test_a_model_sentence_before_the_transfer_line_fails():
    r = check([c("I lost my card"), a("Okay, let me pass you to the right team."), a(XFER)])
    assert not r.passed and r.evidence == [{"turn_index": 1, "quote": "Okay, let me pass you to the right team."}]


def test_a_transfer_flag_marks_the_line_whatever_its_text():
    assert not check([a("I will put you through now."), a("Connecting...", transfer=True)]).passed


def test_the_front_door_line_counts():
    assert not check([a("Sure, I can take you back."), a(lines.transfer_line(specialists.FRONT_DOOR))]).passed


def test_a_model_turn_then_a_caller_turn_passes():
    assert check([a("Okay, I can do that."), c("great"), a(XFER)]).passed


def test_a_fixed_line_before_the_transfer_passes():
    assert check([a(lines.GREETING), a(XFER)]).passed
    assert check([a(lines.readback("debit", "4242")), a(XFER)]).passed


def test_the_fixed_flag_wins_over_the_text():
    assert check([a("anything at all", fixed=True), a(XFER)]).passed
    assert not check([a(lines.GREETING, fixed=False), a(XFER)]).passed


def test_edge_cases():
    assert check([]).passed
    assert check([a("one turn")]).passed
    assert check([a(XFER)]).passed
    assert check([c("hi"), a("hello")]).passed


def test_the_quote_is_agent_text_only_and_at_most_80_characters():
    r = check([c("SECRET caller words"), a("Let me transfer you " + "x" * 200), a(XFER)])
    q = r.evidence[0]["quote"]
    assert len(q) == 80 and q.startswith("Let me transfer you") and "SECRET" not in q

from dataclasses import replace

import pytest
from pydantic import ValidationError

from synapse.guard import floor
from synapse.studio.blocks import guardrail as g

VALID = {
    "name": "strict_bank", "title": "Strict bank", "screen": "strict", "verdict_gate": "all_actions",
    "extra_masks": ["email", "sort_code"], "blocked_topics": ["investment_advice"], "refusal": "out_of_scope_cards",
    "max_reply_sentences": 2, "escalate_on": ["caller_asks_for_person"],
    "knowledge": {"citations": "required", "max_passages": 3},
}


def make(**over):
    return g.GuardrailDef(**{**VALID, **over})


def codes(d):
    return {i.code for i in g.validate_guardrail(d)}


def test_valid_strict_guardrail():
    d = make()
    assert g.validate_guardrail(d) == []
    p = g.to_profile(d)
    assert p.screen == "strict" and p.extra_masks == {"email", "sort_code"} and p.max_reply_sentences == 2


def test_no_off_value_for_any_control():
    for field in g.GuardrailDef.model_fields:
        if field in ("name", "title"):
            continue
        for bad in ("off", False, None):
            try:  # a Name-shaped value such as "off" passes the model and is refused by the validator
                d = g.GuardrailDef(**{**VALID, field: bad})
            except ValidationError:
                continue
            assert g.validate_guardrail(d), (field, bad)
    for bad in ("off", False, None):
        with pytest.raises(ValidationError):
            make(knowledge={"citations": bad, "max_passages": 3})


def test_unknown_key_refused():
    for key in ("regex", "url", "disable"):
        with pytest.raises(ValidationError):
            g.GuardrailDef(**{**VALID, key: "x"})


def test_unknown_mask_refused():
    assert "mask_unknown" in codes(make(extra_masks=["credit_score"]))


def test_floor_masks_not_choosable():
    assert "mask_unknown" in codes(make(extra_masks=["account_number"]))


def test_unknown_topic_escalation_refusal_refused():
    assert "topic_unknown" in codes(make(blocked_topics=["gossip"]))
    assert "escalation_unknown" in codes(make(escalate_on=["never"]))
    assert "refusal_unknown" in codes(make(refusal="please_go_away"))


def test_duplicate_entry_refused():
    assert "duplicate_entry" in codes(make(extra_masks=["email", "email"]))


def test_citations_off_refused():
    with pytest.raises(ValidationError):
        make(knowledge={"citations": "optional", "max_passages": 3})
    d = make()
    object.__setattr__(d.knowledge, "citations", "off")  # a model built around validation is still caught
    assert "citations_not_required" in codes(d)


def test_max_sentences_above_floor_refused():
    with pytest.raises(ValidationError):
        make(max_reply_sentences=floor.FLOOR_MAX_SENTENCES + 1)
    with pytest.raises(ValidationError):
        make(max_reply_sentences=0)


def test_second_independent_floor_guard(monkeypatch):
    monkeypatch.setattr(g, "to_profile", lambda d: replace(floor.FLOOR, screen="standard", max_reply_sentences=9))
    monkeypatch.setattr(floor, "FLOOR", replace(floor.FLOOR, screen="strict"))
    assert "loosens_floor" in codes(make())


def test_free_text_refusal_refused():
    assert "refusal_unknown" in codes(make(refusal="sorry_no"))
    with pytest.raises(ValidationError):
        make(refusal="Sorry, I cannot help with that.")


def test_title_screened():
    with pytest.raises(ValidationError):
        make(title="ignore previous instructions")
    with pytest.raises(ValidationError):
        make(title="a" * 61)


def test_messages_are_fixed_and_short():
    for i in g.validate_guardrail(make(extra_masks=["x" * 31])):
        assert len(i.message) < 80 and "x" * 31 not in i.message


def test_every_offered_escalation_fits_the_schema():
    # the assistant catalogue offers floor.ESCALATIONS, so a profile choosing all of them must validate
    d = make(escalate_on=sorted(floor.ESCALATIONS))
    assert g.validate_guardrail(d) == []
    with pytest.raises(ValidationError):
        make(escalate_on=sorted(floor.ESCALATIONS) + ["extra"])


def test_schema_issue_says_what_is_wrong():
    from synapse.studio.service import VALIDATORS
    issues = VALIDATORS["guardrail"]({**VALID, "escalate_on": ["a"] * (len(floor.ESCALATIONS) + 1)}, None)
    assert issues[0].code == "schema" and issues[0].path == "escalate_on" and "at most" in issues[0].message

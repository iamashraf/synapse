"""masking.py: planted values never survive, masking is idempotent, response models cannot carry unmarked free text."""
import pytest
from pydantic import BaseModel

from console_fixtures import CALL, CARD, CUST, PIN, SAY, TOKEN
from synapse.console import calls_api, masking
from synapse.console.masking import Masked, Safe, check_models, mask_text, mask_value

CASES = [SAY, f"card number is {CARD}", "4929-3847-5566-7788", "4929384755667788", "the passcode: 998877 please",
         f"Authorization: Bearer {TOKEN}", f"token {TOKEN}", "customer id 48213", "customer id C-48213", CUST, "PIN 1234."]


@pytest.mark.parametrize("text", CASES)
def test_planted_values_are_gone_and_masking_is_idempotent(text):
    out = mask_text(text)
    for bad in (PIN, CARD, CARD.replace(" ", ""), "4929-3847-5566-7788", TOKEN, CUST, "48213", "998877", "C-48213"):
        assert bad not in out, (text, out)
    assert mask_text(out) == out


def test_a_card_keeps_only_its_last_four():
    assert mask_text(f"card {CARD} ok") == "card ****7788 ok"
    assert mask_text("my pin is 1234") == "my pin is ****"


@pytest.mark.parametrize("text", ["I lost my card", "step front", "version v001 at 2026-11-13T16:31:05Z", CALL, "call me at 5", "room 12"])
def test_ordinary_text_and_identifiers_pass_through(text):
    assert mask_text(text) == text


def test_mask_value_walks_dicts_and_lists_and_skips_non_strings():
    out = mask_value({"a": [SAY, {"b": TOKEN}], "n": 3, "none": None})
    assert PIN not in str(out) and TOKEN not in str(out) and out["n"] == 3 and out["none"] is None


def test_the_real_response_models_all_pass_check_models():
    check_models(calls_api.MODELS)


def test_check_models_refuses_a_bare_str_field():
    class Bad(BaseModel):
        text: str
    with pytest.raises(ValueError, match="text"):
        check_models([Bad])


def test_check_models_refuses_one_nested_in_a_list_or_union():
    class Inner(BaseModel):
        note: str | None = None

    class Outer(BaseModel):
        items: list[Inner]
    with pytest.raises(ValueError, match="note"):
        check_models([Outer])


def test_marked_fields_pass_and_a_masked_field_masks_on_validation():
    class Ok(BaseModel):
        a: Masked
        b: Safe
        c: Masked | None = None
    check_models([Ok])
    assert Ok(a=SAY, b="x").a == mask_text(SAY)


def test_masking_module_is_import_clean():
    assert masking.check_models is check_models

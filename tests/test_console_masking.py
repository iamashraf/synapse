"""masking.py: the house masker is the only masker, Safe fields are format-checked, response models cannot carry unmarked text."""
import json
import re
import unicodedata

import pytest
from pydantic import BaseModel

from console_fixtures import CALL, CARD, PIN, SAY
from synapse.console import calls_api, masking
from synapse.console.masking import Masked, Safe, check_models, mask_text, mask_value, safe

# the review's forms (fake values only)
SPOKEN = ["my pin is 4 8 2 1", "pin 4-8-2-1", "my pin is four eight two one", "card 4929\u00a03847\u00a05566\u00a07788",
          "card 4929.3847.5566.7788", "card 4929-3847-5566-7788",
          "card four nine two nine three eight four seven five five six six seven seven eight eight", "last four 7788",
          "pin 4\u200d8\u200d2\u200d1", "pin \uff14\uff18\uff12\uff11", "pin \u0664\u0668\u0662\u0661",
          "double four eight two", "oh four eight two one", SAY, f"card number is {CARD}", "customer id 48213"]
LEAK = re.compile(r"4821|4929|3847|5566|7788|four eight|four nine|48213|1234|\u0664\u0668")


def leaked(text: str) -> bool:
    return bool(LEAK.search(text)) or "4821" in re.sub(r"\D", "", unicodedata.normalize("NFKC", text))


@pytest.mark.parametrize("text", SPOKEN)
def test_the_house_chain_withholds_every_form_and_is_idempotent(text):
    out = mask_text(text)
    assert not leaked(out), out
    assert mask_text(out) == out


def test_mask_text_is_only_a_thin_wrapper_over_the_house_function():
    from synapse.guard import mask_display
    assert all(mask_text(t) == mask_display(t) for t in SPOKEN)
    src = open(masking.__file__).read()
    assert "_PIN" not in src and "_CARD" not in src and "_TOKEN" not in src and "_CUST" not in src  # no second masking regex set


@pytest.mark.parametrize("text", ["I lost my card", "step front", "room 12", "call me at 5", "lost_card", "unverified"])
def test_ordinary_text_passes_through(text):
    assert mask_text(text) == text


def test_mask_value_leaves_format_checked_keys_alone_and_masks_the_rest():
    d = {"id": CALL, "at": "2026-11-13T16:31:05Z", "text": "pin 1234", "list": ["pin 1234", {"x": "my pin is 4 8 2 1"}]}
    out = mask_value(d)
    assert out["id"] == CALL and out["at"] == d["at"] and not leaked(str(out))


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


def test_check_models_refuses_a_safe_field_without_a_pattern():
    class NoPattern(BaseModel):
        b: Safe
    with pytest.raises(ValueError, match="pattern"):
        check_models([NoPattern])


def test_marked_fields_pass_and_masked_fields_mask():
    class Ok(BaseModel):
        a: Masked
        b: safe(r"[a-z]+")
        c: Masked | None = None
    check_models([Ok])
    assert not leaked(Ok(a=SAY, b="x").a)


def test_a_strict_safe_field_rejects_and_a_lenient_one_nulls(caplog):
    class M(BaseModel):
        s: safe(r"\d{4}")
        l: safe(r"\d{4}", lenient=True)
    with pytest.raises(ValueError):
        M(s="PIN 4821", l="2026")
    m = M.model_validate({"s": "2026", "l": "PIN 4821"}, context={"call_id": CALL})
    assert m.l is None and m.s == "2026"
    logged = [r.message for r in caplog.records if "unsafe_field" in r.message]
    assert logged and CALL in logged[0] and "4821" not in logged[0]


def test_a_format_key_passes_only_when_it_matches_its_format():
    out = mask_value({"at": "my pin is four eight two one", "who": "Bearer abcdefghijkl1234", "id": "cust_48213",
                      "state": "pin 1234", "sha256": "x" * 5, "trace_id": "4 8 2 1", "started_at": {"x": 1}, "flag": "pin 1234",
                      "next": "my pin is 4 8 2 1", "can": ["calls.watch", "pin 1234", {"a": 1}], "step_entered_at": ["x"]})
    assert not leaked(str(out)) and "Bearer abcdefghijkl1234" not in str(out)
    assert out["id"] == "[customer]" and out["started_at"] is None and out["flag"] is None and out["step_entered_at"] is None
    assert out["can"] == ["calls.watch"]


def test_matching_format_values_pass_unchanged():
    d = {"id": CALL, "trace_id": None, "at": "2026-11-13T16:31:05Z", "state": "live", "who": "caller", "flag": None,
         "next": None, "can": ["calls.watch"], "sha256": "0" * 64, "trace_ref": "trace:" + CALL, "started_at": None}
    assert mask_value(d) == d


def test_a_hand_built_payload_cannot_bypass_the_models(tmp_path):
    from console_fixtures import calls_env
    from synapse.console.events import Event
    from synapse.console.calls_api import _sse
    hub = calls_env(tmp_path).app.state.hub
    bad = {"id": "pin 1234", "at": "my pin is four eight two one", "who": "Bearer abcdefghijkl1234", "step": "pin 1234"}
    hub.publish("call.step", bad)
    assert not leaked(json.dumps(hub.ring[0].data)) and "Bearer abcdefghijkl1234" not in json.dumps(hub.ring[0].data)
    framed = _sse(Event(9, "call.step", bad))
    assert not leaked(framed) and "Bearer abcdefghijkl1234" not in framed

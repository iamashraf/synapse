"""An id the system issued on this call may be spoken, when the policy opts its label in; nothing else the 4 to 7 digit speech rule withholds is let through."""
import logging
from types import SimpleNamespace

import pytest
from sensitivity_fixtures import ORDER, v2

from synapse.guard import mask_display, mask_keeping_numbers, mask_speech
from synapse.guard.vocab import compile_vocab, default_policy
from synapse.studio.blocks import sensitivity as s
from synapse.studio.blocks.common import dump, sha256_of
from synapse.studio.lifecycle import sensitivity_loosened
from synapse.workers import common
from synapse.workers.base import CallDeps

CASE = {**ORDER, "id": "case_ref", "title": "Case reference", "labels": ["case reference", "order number"], "speak_issued": True}


def policy(**over) -> dict:
    return {**default_policy(), "classes": [{**CASE, **over}]}


def deps(opt_in: bool = True):
    d = SimpleNamespace(issued=(), caller_runs=set(), screen_policy=("standard", (), compile_vocab(policy()) if opt_in else None, ""))
    return d


def say(d, text: str) -> str:
    return mask_speech(text, common.call_vocab(d), common.speakable_ids(d))


def test_a_tool_issued_reference_is_spoken_when_the_class_opts_in():
    d = deps()
    common.note_issued(d, '{"case reference": "4821", "status": "open"}')
    assert d.issued == ("4821",)
    assert say(d, "Please quote case reference 4821 when you call back.") == "Please quote case reference 4821 when you call back."
    assert say(d, "Order number 4821 is shipped.") == "Order number 4821 is shipped."


def test_the_same_digits_typed_or_said_by_the_caller_are_withheld():
    d = deps()
    common.note_issued(d, "case reference 4821")
    common.note_caller(d, "my reference is 4821")
    assert say(d, "Please quote case reference 4821.") == "Please quote case reference."
    e = deps()
    common.note_caller(e, "forty eight twenty one")  # said earlier, in words
    common.note_issued(e, "case reference 4821")
    assert say(e, "Please quote case reference 4821.") == "Please quote case reference."


def test_an_id_the_caller_says_after_the_tool_gave_it_is_withheld_from_then_on():
    d = deps()
    common.note_issued(d, "case reference 4821")
    assert "4821" in say(d, "Please quote case reference 4821.")
    common.note_caller(d, "is it 48 21?")
    assert "4821" not in say(d, "Please quote case reference 4821.")


def test_no_issued_id_is_spoken_while_a_cue_window_is_open_on_the_call():
    from synapse.guard import cue_state
    d = deps()
    d.call_id = "c-issued-window"
    common.note_issued(d, "case reference 4821")
    cue_state.step(d.call_id, "my pin is next")
    try:
        assert say(d, "Please quote case reference 4821.") == "Please quote case reference."
    finally:
        cue_state.end(d.call_id)
    assert "4821" in say(d, "Please quote case reference 4821.")


def test_a_run_the_tool_never_issued_is_withheld_even_under_an_opted_label():
    d = deps()
    common.note_issued(d, "case reference 4821")
    assert say(d, "Please quote case reference 9035.") == "Please quote case reference."


def test_a_card_number_in_a_reference_sentence_is_withheld():
    d = deps()
    common.note_issued(d, "case reference 4111111111111111")
    out = say(d, "Please quote case reference 4111111111111111.")
    assert "4111 1111" not in out and "4111111111111111" not in out
    assert out == mask_speech("Please quote case reference 4111111111111111.", common.call_vocab(d))  # as without the opt-in


@pytest.mark.parametrize("label", ["account number", "sort code", "card number", "pin", "cvv", "date of birth", "security code"])
def test_an_account_sort_card_pin_cvv_or_birth_label_is_never_exempt(label):
    v = compile_vocab(policy(labels=[label, "order number"]))
    assert not v.speak.search(label)  # the policy cannot even compile it in
    assert mask_speech(f"Your {label} 4821 is noted.", v, frozenset({"4821"})) == mask_speech(f"Your {label} 4821 is noted.", v)


def test_a_secret_cue_or_a_deny_word_in_the_sentence_closes_the_exemption():
    v, ids = compile_vocab(policy()), frozenset({"4821"})
    for text in ("Order number 4821 and your PIN are noted.", "Order number 4821 for the card on the account.", "Order number 4821, the verification code."):
        assert "4821" not in mask_speech(text, v, ids)


def test_with_no_opt_in_nothing_is_exempt_and_today_is_unchanged():
    d = deps(opt_in=False)
    common.note_issued(d, "order number 4821")
    assert d.issued == ()
    assert say(d, "Order number 4821 is shipped.") == "Order number is shipped."
    v = compile_vocab({**default_policy(), "classes": [{**CASE, "speak_issued": False}]})
    assert mask_speech("Order number 4821 is shipped.", v, frozenset({"4821"})) == "Order number is shipped."


def test_the_speech_check_reads_the_calls_issued_ids_at_check_time():
    from synapse.workers.output import MaskCheck
    d = deps()
    check = MaskCheck(vocab=lambda: common.call_vocab(d), issued=lambda: common.speakable_ids(d))
    assert check.push("Order number 4821 is shipped.") == ["Order number is shipped."]  # nothing issued yet
    common.note_issued(d, "order number 4821")
    assert check.push("Order number 4821 is shipped.") == ["Order number 4821 is shipped."]


def test_the_stored_forms_still_withhold_an_issued_id():
    assert "4821" not in mask_display("Order number 4821 is shipped.", vocab=compile_vocab(policy()))
    assert "4821" not in mask_keeping_numbers("Order number 4821 is shipped.", (), lambda t: mask_display(t, vocab=compile_vocab(policy())))


def test_the_issued_ids_are_bounded_and_the_oldest_go():
    d = deps()
    for n in range(40):
        common.note_issued(d, f"case reference {1000 + n}")
    assert len(d.issued) == common.ISSUED_MAX and d.issued[-1] == "1039" and "1000" not in d.issued


def test_a_caller_with_too_many_numbers_turns_the_exemption_off():
    d = deps()
    common.note_issued(d, "case reference 4821")
    for n in range(common.CALLER_RUNS_MAX + 2):
        common.note_caller(d, str(10000 + n))
    assert common.speakable_ids(d) == frozenset()


def test_callstate_deps_start_with_nothing_issued():
    assert CallDeps.__dataclass_fields__["issued"].default == () and CallDeps.__dataclass_fields__["caller_runs"].default_factory is set


# the policy block
def test_the_flag_is_off_by_default_and_a_policy_without_it_hashes_as_before():
    body = v2()
    assert "speak_issued" not in dump(s.SensitivityDef.model_validate(body))["classes"][0]
    assert sha256_of(s.SensitivityDef.model_validate(body)) == sha256_of(s.SensitivityDef.model_validate({**body, "classes": [{**ORDER, "speak_issued": False}]}))
    assert dump(s.SensitivityDef.model_validate(policy()))["classes"][0]["speak_issued"] is True


def test_no_shipped_policy_opts_in():
    import json
    from pathlib import Path
    for f in Path(__file__).resolve().parents[1].glob("seed/**/sensitivity/*.json"):
        assert not any(c.get("speak_issued") for c in json.loads(f.read_text()).get("classes", [])), f


def codes(p) -> set[str]:
    return {i.code for i in s.validate_sensitivity(s.SensitivityDef.model_validate(p))}


def test_the_gate_accepts_an_opt_in_on_an_identifier_and_refuses_the_rest():
    assert codes(policy()) == set()
    assert "speak_issued_inert" in codes(policy(model_view="mask", stored="mask"))
    assert "speak_issued_label" in codes(policy(labels=["account reference", "order number"]))


def test_switching_the_opt_in_on_is_a_loosening():
    off, on = v2(), {**v2(), "classes": [{**ORDER, "speak_issued": True}]}
    assert sensitivity_loosened(off, on) and not sensitivity_loosened(on, off)


def active(tmp_path, body):
    from synapse.studio.bundle import store_activeset
    from synapse.studio.store import Store
    store = Store(tmp_path / "s.db")
    v = store.add_version("sensitivity", "sensitivity", body, parent=None, locks=None, compiled_sha256=None, actor="adm-0101")
    store.set_state("sensitivity", "sensitivity", v.version, "active", None)
    return store_activeset(store)


def test_a_policy_that_fails_its_check_leaves_the_stricter_default_and_logs_an_error(tmp_path, caplog):
    with caplog.at_level(logging.ERROR, logger="synapse.studio.bundle"):
        assert active(tmp_path, policy(labels=["card number"])).sensitivity is None  # no policy: the code default, which speaks nothing issued
    assert "sensitivity policy sensitivity v001 refused" in caplog.text and "default policy applies" in caplog.text


def test_a_policy_check_that_raises_is_refused_the_same_way(tmp_path, caplog, monkeypatch):
    from synapse.studio import bundle
    monkeypatch.setattr(bundle, "validate_sensitivity", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    with caplog.at_level(logging.ERROR, logger="synapse.studio.bundle"):
        assert active(tmp_path, policy()).sensitivity is None
    assert "check_failed_RuntimeError" in caplog.text


def test_an_opt_in_policy_loads_and_a_kill_or_failed_live_view_takes_the_opt_in_away(tmp_path):
    from synapse.workers.pinned import Pinned, live_view
    a = active(tmp_path, policy())
    pol = a.sensitivity[1]
    p = Pinned(name="x", text="", grants=(), tags=(), menu=(), entry_tier="unverified", transfer_line="", connectors=(), guard=None,
               model_role="", speed=1.0, vocab=compile_vocab(pol.model_dump(mode="json")), policy=pol, policy_sha=a.sensitivity[0].sha256)
    assert live_view(p, {"active": {"sha256": a.sensitivity[0].sha256}})[1].speaks
    assert not live_view(p, {"kill": True})[1].speaks and not live_view(p, None)[1].speaks

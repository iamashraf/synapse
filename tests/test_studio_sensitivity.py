"""The sensitivity policy block: what the gate refuses, what counts as a loosening, and how it is built into the active set."""
import copy

import pytest
from sensitivity_fixtures import ORDER, v1, v2

from synapse.guard import sensitivity_baseline as baseline
from synapse.studio import lifecycle
from synapse.studio.blocks import sensitivity as s


def issues(body, active=None):
    return {i.code for i in s.validate_sensitivity(s.SensitivityDef.model_validate(body), active)}


def with_class(**kw):
    return {**v2(), "classes": [{**ORDER, **kw}]}


class Active:  # what the gate reads of the active set: the active policy and the tools that declare a class
    def __init__(self, policy=None, tools=()):
        self.sensitivity = None if policy is None else (None, s.SensitivityDef.model_validate(policy))
        self.tools = {t["name"]: (None, t["td"]) for t in tools}


def test_the_default_and_the_order_version_pass_the_gate():
    assert issues(v1()) == set() and issues(v2()) == set()


def test_the_name_is_fixed_so_there_is_one_policy_per_deployment():
    with pytest.raises(ValueError):
        s.SensitivityDef.model_validate({**v1(), "name": "other"})


@pytest.mark.parametrize("body, code", [
    ({**v1(), "classes": [{**ORDER, "id": "pin"}]}, "baseline_loosened"),
    ({**v1(), "classes": [{**ORDER, "id": "customer_id"}]}, "baseline_loosened"),
    ({**v1(), "classes": [{**ORDER, "id": "account_number", "kind": "identifier"}]}, "baseline_loosened"),
    ({**v1(), "classes": [{**ORDER, "id": "dob", "kind": "secret", "model_view": "pass_when_expected"}]}, "secret_passes"),
    ({**v1(), "classes": [{**ORDER, "id": "health", "kind": "personal", "labels": [], "shape": None, "model_view": "pass"}]}, "secret_passes"),
    (with_class(labels=["security number"]), "identifier_names_secret"),
    (with_class(labels=["order pin"]), "identifier_names_secret"),
    (with_class(title="Your card number"), "identifier_names_secret"),
    (with_class(id="date_of_birth_ref"), "identifier_names_secret"),
    (with_class(labels=["customer id"]), "identifier_names_secret"),
    (with_class(labels=["account number"]), "identifier_names_secret"),
    (with_class(shape={"prefix": "ORD-", "digits": [12, 16]}), "identifier_card_shape"),
    (with_class(shape={"prefix": "ORD-", "digits": [1, 2]}), "identifier_card_shape"),
    (with_class(labels=[]), "identifier_no_label"),
    (with_class(shape={"prefix": "ord", "digits": [4, 4]}), "shape_invalid"),
    (with_class(shape={"prefix": "ORD-", "digits": [5, 4]}), "shape_invalid"),
    (with_class(shape=None), "shape_invalid"),
    (with_class(labels=["Order (number)"]), "literal_invalid"),
    (with_class(labels=["x" * 41]), "literal_invalid"),
    ({**v1(), "cues": ["a.*b"]}, "literal_invalid"),
    ({**v1(), "date_context": ["since|from"]}, "literal_invalid"),
    (with_class(examples={"passes": ["ORD-48215"], "masks": []}), "examples_failed"),
    (with_class(examples={"passes": [], "masks": ["ORD-4821"]}), "examples_failed"),
])
def test_refused(body, code):
    assert code in issues(body)


@pytest.mark.parametrize("shape", [{"prefix": "", "digits": [4, 4]}, {"prefix": "", "digits": [3, 5]}, {"prefix": "", "digits": [6, 8]},
                                   {"prefix": "", "digits": [7, 11]}, {"prefix": "", "digits": [8, 8]}, {"prefix": "", "digits": [3, 3]}])
def test_a_bare_four_to_six_digit_shape_is_refused(shape):  # PIN confusion
    assert "identifier_pin_shaped" in issues(with_class(shape=shape, examples=None))


@pytest.mark.parametrize("prefix, code", [("C", "shape_invalid"), ("C-", "shape_invalid"), ("ACC-", "identifier_baseline_shape"),
                                          ("CARD-", "identifier_baseline_shape"), ("TXN-", "identifier_baseline_shape"), ("ORD", "shape_invalid")])
def test_a_prefix_must_be_two_letters_and_a_separator_and_never_a_baseline_id_shape(prefix, code):
    assert code in issues(with_class(shape={"prefix": prefix, "digits": [4, 4]}, examples=None))


def test_a_shape_that_matches_the_customer_id_is_refused():
    assert {"shape_invalid", "identifier_baseline_shape"} & issues(with_class(shape={"prefix": "C", "digits": [4, 4]}, examples=None))


def test_a_prefixed_four_digit_shape_is_allowed():
    assert issues(with_class(shape={"prefix": "ORD-", "digits": [4, 6]}, examples=None)) == set()


def test_the_gate_runs_a_sample_of_every_shape_whatever_the_author_wrote_as_examples():
    ok = with_class(examples=None)
    assert issues(ok) == set()


def test_a_policy_cannot_take_a_class_from_secret_to_identifier():
    active = Active({**v1(), "classes": [{"id": "health", "kind": "personal", "title": "Health", "labels": [], "shape": None,
                                          "model_view": "mask", "stored": "label"}]})
    body = {**v1(), "classes": [{**ORDER, "id": "health", "labels": ["health number"]}]}
    assert "kind_downgraded" in issues(body, active)
    assert "kind_downgraded" not in issues(body, None)


def test_a_class_an_active_tool_declares_cannot_go_or_change():
    td = type("TD", (), {"backend": "http", "http": type("H", (), {"params": [type("P", (), {"name": "order_ref", "sensitivity": "order_ref"})()]})()})()
    active = Active(v2(), [{"name": "orders_lookup", "td": td}])
    assert "class_in_use" in issues(v1(), active)
    assert "class_in_use" in issues(with_class(shape={"prefix": "ORD-", "digits": [5, 5]}, examples=None), active)
    assert "class_in_use" not in issues(v2(), active)


def test_the_baseline_cannot_be_reached_by_an_edit():
    assert baseline.CLASSES["pin"] == "secret" and "date_of_birth" in baseline.CLASSES
    v = s.compile_vocab(s.SensitivityDef.model_validate({**v1(), "cues": []}))
    assert v.cue.search("my pin is") and v.cue.search("cvv") and v.birth.search("born")  # nothing removed from the code


def test_the_numbers_cannot_go_below_the_code_floor():
    for bad in ({"min_digits": 5}, {"cue_window": {"lines": 3, "digit_lines": 12, "seconds": 30}}):
        with pytest.raises(ValueError):
            s.SensitivityDef.model_validate({**v1(), **bad})


def loosened(parent, body):
    return lifecycle.risk_of("sensitivity", parent, body) == "R1"


def test_a_loosening_is_marked_r1_and_a_tightening_or_the_first_version_is_not(monkeypatch):
    monkeypatch.setattr(lifecycle, "_table", lambda: {"sensitivity.edit": "R1"})  # the shipped table labels every type R0
    assert not loosened(None, v1())
    assert loosened(v1(), v2())  # a new identifier class passes numbers
    assert not loosened(v2(), v1())  # removing it only withholds more
    wider = with_class(shape={"prefix": "ORD-", "digits": [4, 6]})
    assert loosened(v2(), wider)
    assert loosened(v2(), with_class(labels=[*ORDER["labels"], "ref"]))
    assert not loosened(v2(), with_class(labels=ORDER["labels"][:1]))
    body = copy.deepcopy(v1())
    body["cues"].remove("access code")
    assert loosened(v1(), body)
    body = copy.deepcopy(v1())
    body["cues"].append("member number")
    assert not loosened(v1(), body)
    body = copy.deepcopy(v1())
    body["date_context"].append("since")
    body["date_context"].append("therefore")
    assert loosened(v1(), body)
    body = copy.deepcopy(v1())
    body["id_words"].remove("ref")
    assert loosened(v1(), body)
    body = copy.deepcopy(v1())
    body["cue_window"]["lines"] = 5
    assert not loosened(v1(), body)
    assert loosened(body, v1())


def test_the_slot_of_a_class_carries_its_labels_shape_and_prefix():
    c = s.SensitivityDef.model_validate(v2()).classes[0]
    slot = s.slot_of(c, "orders_lookup", "order_ref")
    assert (slot.cls, slot.prefix, slot.digits, slot.tool) == ("order_ref", "ORD-", (4, 4), "orders_lookup")
    assert slot.labels == ("order number", "order ref", "order reference")


def test_an_active_policy_reaches_the_active_set_and_a_bad_one_is_left_out(tmp_path):
    from synapse.studio.blocks.common import sha256_of
    from synapse.studio.bundle import store_activeset
    from synapse.studio.store import Store

    store = Store(tmp_path / "s.db")
    none = store_activeset(store)
    v = store.add_version("sensitivity", "sensitivity", v2(), parent=None, locks=None, compiled_sha256=None, actor="adm-0101")
    store.set_state("sensitivity", "sensitivity", v.version, "active", None)
    a = store_activeset(store)
    assert a.sensitivity and a.sensitivity[0].sha256 == sha256_of(a.sensitivity[1])  # the worker re-derives it from the pinned body
    assert a.sensitivity and a.sensitivity[1].classes[0].id == "order_ref" and a.sha256 != none.sha256 and none.sensitivity is None
    bad = {**v2(), "classes": [{**ORDER, "labels": ["card number"]}]}  # a version the gate would refuse: the reader drops it
    w = store.add_version("sensitivity", "sensitivity", bad, parent=v.version, locks=None, compiled_sha256=None, actor="adm-0101")
    store.set_state("sensitivity", "sensitivity", v.version, "retired", None)
    store.set_state("sensitivity", "sensitivity", w.version, "active", None)
    assert store_activeset(store).sensitivity is None


def test_removing_a_cue_or_id_word_is_reported_by_the_gate_not_silent():
    body = copy.deepcopy(v1())
    body["cues"].remove("access code")
    assert "cue_removed" in issues(body, Active(v1()))
    assert "cue_removed" in issues(body)  # no active policy: compared with the code default
    body = copy.deepcopy(v1())
    body["id_words"].remove("ref")
    assert "cue_removed" in issues(body, Active(v1()))
    body = copy.deepcopy(v1())
    body["cues"].append("member number")  # adding is a tightening
    assert "cue_removed" not in issues(body, Active(v1()))


def test_the_shipped_table_labels_a_sensitivity_edit_r1():
    assert lifecycle.risk_of("sensitivity", v1(), {**v1(), "cues": []}) == "R1"


@pytest.mark.parametrize("labels", [["number"], ["id"], ["ref"], ["code"]])
def test_a_bare_generic_label_is_refused(labels):
    assert "label_too_generic" in issues(with_class(labels=labels, examples=None))


def test_a_class_that_passes_needs_a_shape_and_a_label():
    public = {"id": "open_hours", "kind": "public", "title": "Opening hours", "labels": [], "shape": None, "model_view": "pass", "stored": "label"}
    assert "pass_without_detector" in issues({**v1(), "classes": [public]})
    assert "pass_without_detector" not in issues({**v1(), "classes": [{**public, "model_view": "mask"}]})


def issue_of(body, code):
    return next(i for i in s.validate_sensitivity(s.SensitivityDef.model_validate(body)) if i.code == code)


@pytest.mark.parametrize("kind", ["secret", "personal"])
def test_a_secret_class_that_passes_is_refused_naming_the_class_and_field(kind):
    body = with_class(id="health_no", kind=kind, model_view="pass", shape=None, labels=[], examples=None)
    i = issue_of(body, "secret_passes")
    assert "health_no" in i.message and i.path.endswith(".model_view")


def test_a_pass_class_that_opens_nothing_is_refused_naming_the_class_and_field():
    body = with_class(id="open_hours", kind="public", model_view="pass", examples=None)
    i = issue_of(body, "model_view_inert")
    assert "open_hours" in i.message and i.path.endswith(".model_view")


@pytest.mark.parametrize("model_view, stored", [("pass_when_expected", "mask"), ("mask", "label")])
def test_a_stored_form_the_engine_never_produces_is_refused_naming_the_class_and_field(model_view, stored):
    body = with_class(id="order_ref", model_view=model_view, stored=stored, examples=None)
    i = issue_of(body, "stored_unread")
    assert "order_ref" in i.message and i.path.endswith(".stored")


def test_a_policy_published_before_the_two_rules_loads_with_a_warning_and_a_new_publish_is_refused(caplog):
    inert = with_class(id="open_hours", kind="public", model_view="pass", examples=None)
    stale = with_class(id="order_ref", model_view="pass_when_expected", stored="mask", examples=None)
    for body, code, path in ((inert, "model_view_inert", "model_view"), (stale, "stored_unread", "stored")):
        policy = s.SensitivityDef.model_validate(body)
        assert code in {i.code for i in s.validate_sensitivity(policy)}
        caplog.clear()
        with caplog.at_level("WARNING"):
            assert code not in {i.code for i in s.validate_sensitivity(policy, load=True)}
        assert body["classes"][0]["id"] in caplog.text and path in caplog.text


def test_a_secret_that_passes_is_refused_at_load_too():
    body = with_class(id="health_no", kind="secret", model_view="pass", shape=None, labels=[], examples=None)
    assert "secret_passes" in {i.code for i in s.validate_sensitivity(s.SensitivityDef.model_validate(body), load=True)}


def test_the_shipped_default_and_seed_policies_still_load():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "seed" / "platform" / "sensitivity"
    files = sorted(root.glob("*.json"))
    assert len(files) >= 2, "the default and seed policies must be listed, or the loop below checks nothing"
    for f in files:
        assert issues(json.loads(f.read_text())) == set(), f.name


def test_lowering_min_digits_is_a_tightening_and_raising_it_a_loosening(monkeypatch):
    monkeypatch.setattr(lifecycle, "_table", lambda: {"sensitivity.edit": "R1"})
    assert not loosened({**v1(), "min_digits": 4}, {**v1(), "min_digits": 3})  # shorter runs are withheld: more is hidden
    assert loosened({**v1(), "min_digits": 3}, {**v1(), "min_digits": 4})
    assert not loosened({**v1(), "min_digits": 3}, {**v1(), "min_digits": 3})


def test_adding_a_date_context_word_is_refused_and_removing_one_is_not():
    body = copy.deepcopy(v1())
    body["date_context"].append("around")  # a year after it would read as a date: loosens
    assert "date_context_added" in issues(body, Active(v1()))
    assert "date_context_added" in issues(body)  # no active policy: compared with the code default
    body = copy.deepcopy(v1())
    body["date_context"].remove("since")
    assert "date_context_added" not in issues(body, Active(v1()))

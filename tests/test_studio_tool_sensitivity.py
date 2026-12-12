"""A tool param can declare that it takes a value of an identifier class; the gate holds the declaration to the active policy."""
import pytest
from sensitivity_fixtures import v1, v2

from synapse.studio import service
from synapse.studio.activeset import builtin_activeset
from synapse.studio.blocks import sensitivity as s
from synapse.studio.blocks import tool as t
from synapse.studio.blocks.common import dump, sha256_of
from synapse.studio.activeset import Locked

HTTP = {"app": "crm", "method": "GET", "path": "/customers/{customer_id}/orders/{order_ref}",
        "result": [{"name": "status", "type": "string", "data_class": "personal"}]}


def mk(params, name="orders_lookup"):
    return t.ToolDef(name=name, impl=name, backend="http", title="Order", http={**HTTP, "params": params},
                     config={"min_tier": "voice_verified", "max_calls": 3})


def codes(td, policy=None):
    a = builtin_activeset()
    if policy is not None:
        d = s.SensitivityDef.model_validate(policy)
        a = type(a)(**{**a.__dict__, "sensitivity": (Locked("sensitivity", "v001", sha256_of(d)), d)})
    return {i.code for i in service.VALIDATORS["tool"](dump(td), a)}


P = {"name": "order_ref", "type": "string", "pattern": "ORD-[0-9]{4}", "max_length": 8, "sensitivity": "order_ref"}


def test_a_param_that_declares_a_defined_identifier_class_passes():
    assert codes(mk([P]), v2()) == set()


def test_a_body_without_the_declaration_keeps_its_sha():
    td = mk([{"name": "order_ref", "type": "string"}])
    assert "sensitivity" not in dump(td)["http"]["params"][0]
    assert "sensitivity" in dump(mk([P]))["http"]["params"][0]


@pytest.mark.parametrize("policy, param", [
    (v1(), P),  # the class is not in the policy
    (v2(), {**P, "sensitivity": "pin"}),  # a baseline secret declared as an identifier
    (v2(), {**P, "sensitivity": "card_number"}),
    (v2(), {**P, "sensitivity": "date_of_birth"}),
])
def test_a_class_the_policy_does_not_define_as_an_identifier_is_refused(policy, param):
    assert "sensitivity_class_unknown" in codes(mk([param]), policy)


def test_a_class_the_policy_keeps_secret_is_refused():
    policy = {**v1(), "classes": [{"id": "health", "kind": "personal", "title": "Health", "labels": [], "shape": None,
                                   "model_view": "mask", "stored": "label"}]}
    assert "sensitivity_class_unknown" in codes(mk([{**P, "sensitivity": "health"}]), policy)


@pytest.mark.parametrize("params", [
    [{**P, "type": "integer"}],
    [P, {**P, "name": "other_ref"}],  # two declared params: the ask cannot tell which one it fills
])
def test_a_declaration_needs_one_string_param(params):
    assert "sensitivity_param_invalid" in codes(mk(params), v2())


@pytest.mark.parametrize("name", ["pin_code", "card_number", "customer_id_ref", "dob"])
def test_a_param_named_like_a_secret_cannot_declare_an_identifier(name):
    assert "param_names_secret" in codes(mk([{**P, "name": name}]), v2())


@pytest.mark.parametrize("change", [{"pattern": ""}, {"pattern": "[0-9]{4}"}, {"pattern": "ORD-[0-9]{4}|[0-9]{12}"}, {"max_length": 5}])
def test_a_param_whose_own_pattern_does_not_fit_the_class_shape_is_refused(change):
    assert "param_shape_mismatch" in codes(mk([{**P, **change}]), v2())


def test_a_param_description_reaches_the_model_schema_and_an_empty_one_leaves_the_dump_alone():
    plain = mk([{"name": "order_ref", "type": "string"}])
    assert "description" not in dump(plain)["http"]["params"][0]
    told = mk([{"name": "order_ref", "type": "string", "description": "The reference on the order email."}])
    assert dump(told)["http"]["params"][0]["description"] == "The reference on the order email."
    assert t.args_schema(told.http)["properties"]["order_ref"]["description"] == "The reference on the order email."
    assert "description" not in t.args_schema(plain.http)["properties"]["order_ref"]

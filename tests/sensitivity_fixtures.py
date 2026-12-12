"""Policy bodies the sensitivity tests share: the default (v001, no identifier class) and v002 with the order number."""
from synapse.guard.vocab import default_policy

ORDER = {"id": "order_ref", "kind": "identifier", "title": "Order number", "labels": ["order number", "order ref", "order reference"],
         "shape": {"prefix": "ORD-", "digits": [4, 4]}, "model_view": "pass_when_expected", "stored": "label",
         "examples": {"passes": ["ORD-4821", "o r d four eight two one"],
                      "masks": ["my pin is ORD-4821", "ORD-48215", "code ORD-4821", "four eight two one", "order 4821"]}}


def v1() -> dict:
    return default_policy()


def v2() -> dict:
    return {**v1(), "classes": [ORDER]}

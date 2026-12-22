import pytest

from synapse.knowledge.gates import MAX_TOKEN, _bearer_ok

TOKEN = b"t" * 32


@pytest.mark.parametrize("header,ok", [(b"Bearer " + TOKEN, True), (b"Bearer " + b"x" * 32, False), (TOKEN, False), (b"", False),
                                       (b"Bearer " + b"t" * (MAX_TOKEN + 1), False)])
def test_bearer_ok(header, ok):
    assert _bearer_ok({"headers": [(b"authorization", header)]}, TOKEN) is ok
    assert _bearer_ok({"headers": []}, TOKEN) is False

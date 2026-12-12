"""console-2 L12: a role the report does not know shows under its own name; a name that is not a safe one is skipped."""
import pytest

from test_console_cost import CALL, by_role, env, put, row  # noqa: F401  (env is a fixture)


def test_an_unknown_role_is_listed_after_the_known_ones_and_counts_in_the_total(env):
    put(env, row(voice=0.01, reviewer=0.002, **{"x.new-role_2": 0.001}))
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert [r["role"] for r in d["roles"]] == ["voice", "reviewer", "x.new-role_2"]
    assert d["total_usd"] == pytest.approx(0.013)


@pytest.mark.parametrize("bad", ["Reviewer", "my role", "a" * 41, "../x", "x\ny"])
def test_a_name_that_is_not_safe_is_skipped(env, bad):
    put(env, row(voice=0.01, **{bad: 5.0}))
    d = env.sup.get(f"/api/calls/{CALL}/cost").json()
    assert set(by_role(d)) == {"voice"} and d["total_usd"] == pytest.approx(0.01)

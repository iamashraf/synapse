"""observers: the check of the two environment settings."""
import pytest

from seed_fixtures import seed  # noqa: F401  the fixture


@pytest.mark.parametrize("env, code", [({}, 0), ({"OBSERVER_INTERVENTIONS": "coach,flag", "OBSERVER_SPEND_CAP_USD": "0.5"}, 0),
                                       ({"OBSERVER_INTERVENTIONS": "end"}, 3), ({"OBSERVER_SPEND_CAP_USD": "abc"}, 3),
                                       ({"OBSERVER_SPEND_CAP_USD": "-1"}, 3), ({"OBSERVER_SPEND_CAP_USD": "nan"}, 3)])
def test_observers_check_the_two_settings(seed, env, code):
    seed.env.update(env)
    assert seed("observers", "--check") == code
    assert seed("observers", "--dry-run") == 0 and seed("observers") == (1 if code else 0)


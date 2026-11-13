"""The authorisation seam: one function, default deny."""
import itertools

import pytest

from synapse.console.authz import ACTIONS, authorize, permissions
from synapse.console.users import User

TABLE = {
    "agent": {"calls.read"},
    "supervisor": {"calls.read", "calls.watch", "flows.read", "lines.read"},
    "admin": {"calls.read", "calls.watch", "flows.read", "lines.read", "flows.draft", "flows.publish", "lines.bind", "users.manage"},
}


@pytest.mark.parametrize("role,action", list(itertools.product(TABLE, sorted(ACTIONS))))
def test_every_cell(role, action):
    u = User(7, "x", role)
    d = authorize(u, action, {"owner_id": 7})
    assert d.allowed == (action in TABLE[role]), (role, action)
    assert d.reason


def test_permissions_come_from_the_same_table():
    for role, perms in TABLE.items():
        assert set(permissions(role)) == perms
    assert permissions("root") == []


def test_unknown_role_action_and_no_subject_deny():
    assert not authorize(User(1, "x", "root"), "calls.read").allowed
    assert not authorize(User(1, "x", "admin"), "nuke.all").allowed
    assert not authorize(None, "calls.read").allowed


def test_agent_reads_only_own_calls():
    a = User(1, "x", "agent")
    assert authorize(a, "calls.read", {"owner_id": 1}).allowed
    assert not authorize(a, "calls.read", {"owner_id": 2}).allowed
    assert not authorize(a, "calls.read").allowed  # no resource: deny
    assert authorize(User(2, "s", "supervisor"), "calls.read", {"owner_id": 1}).allowed

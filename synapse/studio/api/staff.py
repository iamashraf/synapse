"""The staff seam. GatewayStaff parses X-Synapse-Staff, trusted only from the mTLS peer `staff-gateway` (the console gateway
builds that header from the verified session, never from anything the browser sent). TestStaff does the same with a test
header and refuses to exist unless a test turned it on."""
import re
import time
from typing import Protocol

from fastapi import Request

from synapse.policy.model import Subject

GATEWAY = "staff-gateway"
HEADER = "x-synapse-staff"  # "user;role[,role...];stepup-unix-time", set by the gateway: every persona, the primary first
ROLE_TTL = 15 * 60  # the console's idle session limit: a role asserted longer ago than this is no longer known
TEST_HEADER = "x-test-staff"  # "user;role;stepup-unix-time" (stepup may be empty)
TEST_ENABLED = False  # tests set this; production code never does
_USER = re.compile(r"[a-z][a-z0-9_.-]{0,31}")
_ROLES = re.compile(r"[a-z_]{1,32}(,[a-z_]{1,32}){0,7}")


class StaffContext(Protocol):
    def subject(self, request: Request) -> Subject | None:
        """None gives 401. Only a request whose peer identity is staff-gateway may carry a staff subject."""


class GatewayStaff:
    header = HEADER

    def __init__(self, clock=time.monotonic) -> None:
        self._clock, self._seen = clock, {}

    def role(self, user: str) -> str | None:
        """The role the gateway last asserted for the user, within ROLE_TTL; None when unknown (the assistant tools refuse).
        shortcut: in memory and last-seen, so a demotion shows only at the next request or TTL; upgrade to a directory lookup."""
        got = self._seen.get(user)
        return got[0] if got and self._clock() - got[1] <= ROLE_TTL else None

    def subject(self, request: Request) -> Subject | None:
        if request.scope.get("state", {}).get("peer") != GATEWAY:
            return None
        parts = request.headers.get(self.header, "").split(";")
        if len(parts) != 3 or not _USER.fullmatch(parts[0]) or not _ROLES.fullmatch(parts[1]):
            return None
        try:
            stepup = float(parts[2]) if parts[2] else None
        except ValueError:
            return None
        roles = parts[1].split(",")
        self._seen[parts[0]] = (roles[0], self._clock())  # shortcut: the assistant acts as the primary persona only
        return Subject(GATEWAY, "internal", user=parts[0], role=roles[0], roles=frozenset(roles), stepup_at=stepup)


class TestStaff(GatewayStaff):
    __test__ = False  # not a pytest class
    header = TEST_HEADER

    def __init__(self) -> None:
        if not TEST_ENABLED:
            raise RuntimeError("TestStaff is for tests")
        super().__init__()

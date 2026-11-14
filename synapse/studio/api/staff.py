"""The staff seam. The real provider (piece 19) parses X-Synapse-Staff, trusted only from the peer `staff-gateway`.
Until it exists, TestStaff does the same with a test header and refuses to exist unless a test turned it on."""
import re
from typing import Protocol

from fastapi import Request

from synapse.policy.model import Subject

GATEWAY = "staff-gateway"
TEST_HEADER = "x-test-staff"  # "user;role;stepup-unix-time" (stepup may be empty)
TEST_ENABLED = False  # tests set this; production code never does
_USER = re.compile(r"[a-z][a-z0-9_.-]{0,31}")
_ROLE = re.compile(r"[a-z_]{1,32}")


class StaffContext(Protocol):
    def subject(self, request: Request) -> Subject | None:
        """None gives 401. Only a request whose peer identity is staff-gateway may carry a staff subject."""


class TestStaff:
    __test__ = False  # not a pytest class

    def __init__(self) -> None:
        if not TEST_ENABLED:
            raise RuntimeError("TestStaff is for tests")

    def subject(self, request: Request) -> Subject | None:
        if request.scope.get("state", {}).get("peer") != GATEWAY:
            return None
        parts = request.headers.get(TEST_HEADER, "").split(";")
        if len(parts) != 3 or not _USER.fullmatch(parts[0]) or not _ROLE.fullmatch(parts[1]):
            return None
        try:
            stepup = float(parts[2]) if parts[2] else None
        except ValueError:
            return None
        return Subject(GATEWAY, "internal", user=parts[0], role=parts[1], stepup_at=stepup)

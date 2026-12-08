"""An approval or rejection row of one candidate version. Owner ruling 2026-12-08: no change needs a second person. One
person who holds the permission releases after the gates pass, with a fresh step-up; an approval row is an optional record."""
from dataclasses import dataclass
from typing import Literal

Channel = Literal["browser", "shell"]


@dataclass(frozen=True)
class ApprovalRow:
    approver: str
    channel: Channel
    decision: Literal["approve", "reject"]
    at: float
    stepup_at: float | None
    version_sha: str
    gate_sha: str | None

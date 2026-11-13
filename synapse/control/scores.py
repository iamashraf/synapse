"""Langfuse scores the engine emits. Task 4 adds the queue that sends them (ScoreSink); here only the data."""
from dataclasses import dataclass

SENTIMENT = "observer.sentiment"
GUARD_RISK = "observer.guard_risk"
GUARD_VERDICT = "observer.guard_verdict"
QUALITY_ON_POLICY = "observer.quality.on_policy"
QUALITY_GROUNDED = "observer.quality.grounded"
QUALITY_PROGRESSED = "observer.quality.progressed"
INTERVENTION = "supervisor.intervention"


@dataclass(frozen=True)
class Score:
    name: str
    value: str | bool  # a str is a CATEGORICAL score, a bool a BOOLEAN one
    call_id: str
    turn: int
    trace_id: str | None
    observation_id: str | None
    comment: str = ""

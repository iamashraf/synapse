"""The scores the engine emits and the sink interface it puts them into.

The observer service sends its spans to Langfuse but not these scores: its signals carry the same readings to call-state,
which forwards them to Langfuse (synapse/callstate/scores.py), so a second path here would duplicate them."""
from dataclasses import dataclass
from typing import Protocol

SENTIMENT = "observer.sentiment"
GUARD_RISK = "observer.guard_risk"
GUARD_VERDICT = "observer.guard_verdict"
QUALITY_ON_POLICY = "observer.quality.on_policy"
QUALITY_GROUNDED = "observer.quality.grounded"
QUALITY_PROGRESSED = "observer.quality.progressed"
INTERVENTION = "supervisor.intervention"
REVIEW_QUALITY = "observer.review.quality"


@dataclass(frozen=True)
class Score:
    name: str
    value: str | bool  # a str is a CATEGORICAL score, a bool a BOOLEAN one
    call_id: str
    turn: int
    trace_id: str | None
    observation_id: str | None
    comment: str = ""


class ScoreSink(Protocol):
    def put(self, score: Score) -> None:
        """Never blocks and never raises: it runs on the turn path."""


class DropSink:
    """The observer service's sink: its readings reach Langfuse as signals through call-state, so the scores are dropped here."""

    def put(self, score: Score) -> None:
        pass

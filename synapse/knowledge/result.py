"""What a knowledge search returns, and the refusal gate's hard floor. No index, no model: every knowledge module may import it."""
from dataclasses import dataclass
from typing import Literal

from synapse.knowledge.passages import Passage

GATE_FLOOR: float = 0.65620157122612   # hard floor: below it the agent cannot confirm and offers a human, whatever is configured
GATE_THRESHOLD: float = GATE_FLOOR   # configurable above the floor only (see effective_threshold); it moves the low_confidence marker, it refuses nothing
LOW_CONFIDENCE_MARGIN = 0.05   # a pass this close to the gate offers the caller a human


def effective_threshold() -> float:
    return max(GATE_FLOOR, GATE_THRESHOLD)   # a configured value below the floor is ignored, never honoured


def configure_threshold(value: float) -> None:
    """Raise the gate above the floor. A value below it fails loudly at startup."""
    global GATE_THRESHOLD
    if not value >= GATE_FLOOR:
        raise ValueError(f"gate threshold {value!r} is below the hard floor {GATE_FLOOR}")
    GATE_THRESHOLD = value


@dataclass
class SearchResult:
    status: Literal["ok", "not_in_context"]
    gate_score: float
    passages: list[tuple[Passage, float]]

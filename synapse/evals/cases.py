"""Prompt-check case files: prompts/<agent>/checks/*.json, one behaviour each."""
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.prompts.registry import PROMPTS_ROOT, check_names

MAX_CASE_BYTES = 16_384


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    behaviour: str | None
    turns: list[str] = Field(min_length=1, max_length=6)
    tool_results: dict[str, str] = {}
    context: list[str] | None = None
    expected_refusal: str | None = None
    max_sentences: int | None = None
    max_words: int | None = None
    threshold: float = 0.8
    flaky: bool = False


def load_cases(agent: str, root: Path = PROMPTS_ROOT) -> list[Case]:
    check_names(agent)
    cases = []
    for path in sorted((root / agent / "checks").glob("*.json")):
        data = path.read_bytes()
        if len(data) > MAX_CASE_BYTES:
            raise ValueError(f"{path}: over {MAX_CASE_BYTES} bytes")
        try:
            cases.append(Case.model_validate_json(data))
        except ValidationError as e:
            raise ValueError(f"{path}: {e}") from None
    return cases

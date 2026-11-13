"""Prompt-check case files: prompts/<agent>/checks/*.json, one behaviour each."""
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from synapse.prompts.registry import PROMPTS_ROOT, check_names

MAX_CASE_BYTES = 16_384


class ExpectedCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, Any] = {}


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    behaviour: str | None
    turns: list[str] = Field(min_length=1, max_length=6)
    tool_results: dict[str, str] = {}
    # tools the session answers itself and then stops the model's turn: the model never gets a result back
    ends_turn: list[str] = []
    expect_call: ExpectedCall | None = None
    text_before_call: Literal["none", "any"] = "any"  # "none": the prompt says to say nothing before the call
    context: list[str] | None = None
    expected_refusal: str | None = None
    max_sentences: int | None = None
    max_words: int | None = None
    threshold: float = 0.8
    flaky: bool = False

    @field_validator("expected_refusal")
    @classmethod
    def _refusal_has_text(cls, v: str | None) -> str | None:
        if v is not None and not v.strip():  # an empty refusal would let an empty reply pass
            raise ValueError("expected_refusal must have text; leave it out when no refusal is expected")
        return v

    @model_validator(mode="after")
    def _turn_ending_rules(self) -> "Case":
        if both := set(self.ends_turn) & set(self.tool_results):
            raise ValueError(f"a turn-ending tool has no scripted result: {sorted(both)}")
        if self.expect_call and self.expect_call.name not in self.ends_turn:
            raise ValueError("expect_call must name a tool listed in ends_turn")
        if self.text_before_call == "none" and not self.expect_call:
            raise ValueError("text_before_call needs expect_call")
        return self


def _check_tools(agent: str, case: Case) -> None:
    from synapse.evals.harness import tool_schemas  # late: the harness imports this module

    tools = {t["name"]: set(t["input_schema"].get("properties", {})) for t in tool_schemas(agent)}
    for name in case.ends_turn:
        if name not in tools:
            raise ValueError(f"ends_turn names {name}, not a tool of {agent}")
    if case.expect_call and (bad := set(case.expect_call.arguments) - tools[case.expect_call.name]):
        raise ValueError(f"expect_call arguments {sorted(bad)} are not parameters of {case.expect_call.name}")


def load_cases(agent: str, root: Path = PROMPTS_ROOT) -> list[Case]:
    check_names(agent)
    cases = []
    for path in sorted((root / agent / "checks").glob("*.json")):
        data = path.read_bytes()
        if len(data) > MAX_CASE_BYTES:
            raise ValueError(f"{path}: over {MAX_CASE_BYTES} bytes")
        try:
            case = Case.model_validate_json(data)
            _check_tools(agent, case)
            cases.append(case)
        except ValueError as e:  # pydantic's ValidationError is one
            raise ValueError(f"{path}: {e}") from None
    return cases

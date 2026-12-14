"""The Claude judge answers through one forced tool call. Its input is data, checked by a strict pydantic model."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from synapse.evals.client import ClaudeClient

# max_tokens bounds thinking plus the tool call. The eval.judge role leaves the judge's thinking on (no "between_tools", no
# effort); at 512 its thinking alone used the limit and no tool call came back (JudgeError). Only the tokens used are paid.
JUDGE_MAX_TOKENS = 4096


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Verdict(_Strict):
    verdict: Literal["pass", "fail", "unsure"]
    reason: str = Field(max_length=500)


class Claims(_Strict):
    claims: list[str] = Field(max_length=20)


class ClaimVerdict(_Strict):
    index: int
    supported: bool


class ClaimVerdicts(_Strict):
    verdicts: list[ClaimVerdict]


class JudgeError(Exception):
    pass


def judge_request(tool_name: str, model: type[BaseModel], prompt: str) -> dict:
    return dict(max_tokens=JUDGE_MAX_TOKENS,
                tools=[{"name": tool_name, "description": "Record your answer. reason: at most 500 characters; at most 20 claims.", "input_schema": model.model_json_schema()}],
                tool_choice={"type": "tool", "name": tool_name}, messages=[{"role": "user", "content": prompt}])


def ask_judge(client: ClaudeClient, case_id: str, tool_name: str, model: type[BaseModel], prompt: str) -> BaseModel:
    """No tool call, several, or input that fails the schema is a JudgeError. ClaudeUnavailable propagates."""
    return judge_answer(client.create(case_id, judge=True, **judge_request(tool_name, model, prompt)), tool_name, model)


def judge_answer(r, tool_name: str, model: type[BaseModel]) -> BaseModel:
    calls = [b for b in r.content if getattr(b, "type", None) == "tool_use" and getattr(b, "name", None) == tool_name]
    if len(calls) != 1:
        raise JudgeError(f"{tool_name}: expected one tool call, got {len(calls)}")
    try:
        return model.model_validate(calls[0].input)
    except ValidationError:
        raise JudgeError(f"{tool_name}: reply does not match the schema") from None

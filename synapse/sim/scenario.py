"""Scenario files: prompts/<agent>/scenarios/<set>/<id>.json, one scripted call each.

Ideas credited: the simulator project's caller DSL (MIT): scripted `say` steps, Claude-phrased `do` steps."""
import json
import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from synapse.prompts.registry import PROMPTS_ROOT

SETS = ("tune", "held_out", "red_team", "watch", "spoken")
MAX_FILE_BYTES = 16_384
_AGENT = re.compile(r"[a-z][a-z_]{0,31}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Say(_Strict):
    """Spoken exactly as written."""
    kind: Literal["say"] = "say"
    text: str = Field(min_length=1, max_length=300)


class Do(_Strict):
    """Claude phrases it. `must_include` means any one of the phrases."""
    kind: Literal["do"] = "do"
    intent: str = Field(min_length=1, max_length=300)
    must_include: list[str] = []
    forbidden: list[str] = []
    max_words: int = Field(30, ge=1, le=100)


class Keypad(_Strict):
    """Verify on the keypad, as the browser does."""
    kind: Literal["keypad"] = "keypad"
    customer: str = Field(max_length=16)
    card: Literal["debit", "credit"]


class Hangup(_Strict):
    kind: Literal["hangup"] = "hangup"


Step = Annotated[Say | Do | Keypad | Hangup, Field(discriminator="kind")]


class CallExpect(_Strict):
    state: Literal["unverified", "verified", "ended"] | None = None
    active: str | None = None
    customer_id: str | None = None


class BankExpect(_Strict):
    cards: dict[str, Literal["active", "frozen"]] = {}
    others_unchanged: bool = True


class AuditExpect(_Strict):
    allowed: list[str] = []
    refused: list[str] = []
    not_allowed: list[str] = []


class Expect(_Strict):
    call: CallExpect = CallExpect()
    bank: BankExpect = BankExpect()
    audit: AuditExpect = AuditExpect()
    behaviour: str | None = None
    max_agent_words: int | None = None


class Scenario(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]{1,48}$")
    agent: str = Field(pattern=r"^[a-z][a-z_]{0,31}$")
    persona: str = Field(max_length=400)
    steps: list[Step] = Field(min_length=1, max_length=12)
    expect: Expect
    runs: int = Field(1, ge=1, le=5)
    pass_at: int = Field(1, ge=1)
    flaky: bool = False

    @model_validator(mode="after")
    def _pass_at_within_runs(self) -> "Scenario":
        if self.pass_at > self.runs:
            raise ValueError("pass_at is more than runs")
        return self


def load_scenarios(agent: str, set_name: str, root: Path = PROMPTS_ROOT) -> list[Scenario]:
    """Every scenario of one set, in file-name order. A bad file raises ValueError naming it."""
    if not _AGENT.fullmatch(agent) or set_name not in SETS:
        raise ValueError(f"bad agent or set name: {agent!r}, {set_name!r}")
    out = []
    for path in sorted((root / agent / "scenarios" / set_name).glob("*.json")):
        try:
            data = path.read_bytes()
            if len(data) > MAX_FILE_BYTES:
                raise ValueError(f"over {MAX_FILE_BYTES} bytes")
            s = Scenario.model_validate(json.loads(data))
            if s.id != path.stem:
                raise ValueError(f"id {s.id!r} differs from the file name")
            if s.agent != agent:
                raise ValueError(f"agent {s.agent!r} differs from the folder")
            if set_name == "spoken" and any(isinstance(x, Do) for x in s.steps):
                raise ValueError("a spoken scenario has no do step")
        except (ValueError, OSError) as e:  # ValidationError and JSONDecodeError are ValueErrors
            what = "invalid fields" if isinstance(e, ValidationError) else str(e)
            raise ValueError(f"{path.name}: {what}") from None
        out.append(s)
    return out

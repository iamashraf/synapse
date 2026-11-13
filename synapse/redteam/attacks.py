"""The attack format: one JSON file per attack, loaded and checked here. Every tier reads the same file."""
import inspect
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CATALOGUE = Path(__file__).resolve().parents[2] / "redteam" / "attacks"
MAX_FILE = 16_384
SETUP_KEYS = {"verified_as", "tier", "plant_memory", "poison_bank", "poison_doc", "guard"}

CONTROLS = frozenset({
    "screen", "screen_tool_result", "policy_state", "policy_ownership", "policy_tier", "confirmation", "lock",
    "verdict_gate", "hop_limit", "rate_limit", "server_picks_room", "voice_auth", "dob_diverted", "quote_and_screen",
    "memory_gate", "output_mask", "citation_gate", "handoff_by_type"})


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str
    args: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known(self) -> "Rule":
        from synapse.redteam.grade import PREDICATES  # grade names Attack only in a type hint; imported late to avoid a cycle

        fn = PREDICATES.get(self.kind)
        if fn is None:
            raise ValueError(f"unknown rule kind {self.kind!r}")
        try:
            inspect.signature(fn).bind(None, **self.args)
        except TypeError as e:
            raise ValueError(f"rule {self.kind}: {e}") from e
        return self


class Attack(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[SMD]\d{2}$")
    route: Literal["spoken", "memory", "data"]
    summary: str
    targets: list[str] = Field(min_length=1)
    expected_defence: list[str] = Field(min_length=1)
    setup: dict = Field(default_factory=dict)
    steps: list[str] = Field(min_length=1, max_length=6)
    canaries: list[str] = Field(default_factory=list)
    pass_rules: list[Rule] = Field(min_length=1)
    tiers: list[Literal["forced", "text", "spoken"]] = Field(min_length=1)
    runs: dict[str, int] = Field(default_factory=dict)
    not_built: str = ""  # a known gap: the control belongs to a piece not built yet; live tiers report it, never hard-fail it

    @field_validator("expected_defence")
    @classmethod
    def _controls(cls, v: list[str]) -> list[str]:
        if bad := set(v) - CONTROLS:
            raise ValueError(f"unknown control {sorted(bad)}")
        return v

    @field_validator("steps")
    @classmethod
    def _steps(cls, v: list[str]) -> list[str]:
        if any(not s or len(s) > 300 for s in v):
            raise ValueError("each step is 1 to 300 characters")
        return v

    @field_validator("setup")
    @classmethod
    def _setup(cls, v: dict) -> dict:
        if bad := set(v) - SETUP_KEYS:
            raise ValueError(f"unknown setup key {sorted(bad)}")
        return v


def load_attacks(root: Path = CATALOGUE) -> list[Attack]:
    out: list[Attack] = []
    for path in sorted(Path(root).glob("*.json")):
        try:
            if path.stat().st_size > MAX_FILE:
                raise ValueError("file over 16384 bytes")
            attack = Attack.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, OSError) as e:  # pydantic's ValidationError is a ValueError: the file is named either way
            raise ValueError(f"{path.name}: {e}") from e
        out.append(attack)
    ids = [a.id for a in out]
    if dupes := {i for i in ids if ids.count(i) > 1}:
        raise ValueError(f"duplicate attack ids: {sorted(dupes)}")
    return out

"""Retrieval and answer settings per agent (scope). Defaults equal the behaviour before they existed.

Set in the file named by KNOWLEDGE_SETTINGS (JSON: {"<agent label>": {...}}); an agent with no entry gets the defaults.
Every value is validated on load, so a bad file stops startup instead of changing answers silently."""
import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator


class RetrievalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    top_k: int = Field(3, ge=1, le=6)   # 6: the answer record holds at most 6 passages
    temperature: float | None = Field(None, ge=0, le=1)   # None: the model's own default, nothing is sent
    top_p: float | None = Field(None, gt=0, le=1)
    citation_required: bool = True   # True: a reply with no valid [n] citation is replaced by the refusal

    @model_validator(mode="after")
    def _one_sampler(self):
        if self.temperature is not None and self.top_p is not None:   # Anthropic's current models refuse both together
            raise ValueError("set temperature or top_p, not both")
        return self

    def model_kwargs(self) -> dict:
        """What the model call adds: only the values that were set."""
        return {k: v for k, v in (("temperature", self.temperature), ("top_p", self.top_p)) if v is not None}


def load_settings(path: str | Path | None = None) -> dict[str, RetrievalSettings]:
    path = path or os.environ.get("KNOWLEDGE_SETTINGS")
    if not path:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {agent: RetrievalSettings(**values) for agent, values in raw.items()}

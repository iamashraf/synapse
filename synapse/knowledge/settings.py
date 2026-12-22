"""Retrieval and answer settings per agent (scope).

Set in the file named by KNOWLEDGE_SETTINGS (JSON: {"<agent label>": {...}}); an agent with no entry gets the defaults.
Every value is validated on load, so a bad file stops startup instead of changing answers silently."""
import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.errlog import warn_limited
from synapse.knowledge.passages import SCOPE
from synapse.providers.config import load_config
from synapse.providers.registry import Providers


MAX_TOP_K = 6  # the answer record holds at most 6 passages; the agent's client accepts as many


# removed settings: citations were locked on; ranking, chunking and the answer cache belong to the grounding provider now
RETIRED_KEYS = frozenset({"citation_required", "method", "chunk_tokens", "chunk_overlap", "embedding", "answer_cache", "cache_similarity"})


class RetrievalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    top_k: int = Field(3, ge=1, le=MAX_TOP_K)
    temperature: float | None = Field(None, ge=0, le=1)   # None: the model's own default; sent only to a model that accepts it (sampling_offered)
    top_p: float | None = Field(None, gt=0, le=1)
    min_score: float | None = Field(None, ge=0, le=1)   # raises the refusal gate; below the service's floor it changes nothing

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_keys(cls, data):
        """A saved file written before a setting was removed still holds its key; any other unknown key is still an error."""
        return {k: v for k, v in data.items() if k not in RETIRED_KEYS} if isinstance(data, dict) else data

    @model_validator(mode="after")
    def _one_sampler(self):
        if self.temperature is not None and self.top_p is not None:   # one sampler at a time (older Claude refused both together)
            raise ValueError("set temperature or top_p, not both")
        return self

    def model_kwargs(self) -> dict:
        """What the model call adds: only the values that were set."""
        return {k: v for k, v in (("temperature", self.temperature), ("top_p", self.top_p)) if v is not None}


def sampling_offered() -> bool:
    """Whether temperature and top_p may be offered and sent: the model that speaks knowledge answers accepts them. That is
    the front door's voice entry and its fallbacks (one model serves every agent of a call). An unreadable providers file: no."""
    try:
        return Providers(load_config()).accepts_sampling("voice")
    except Exception as e:   # the console still starts; the fields are simply not offered
        warn_limited("providers file for sampling", e)
        return False


def load_settings(path: str | Path | None = None) -> dict[str, RetrievalSettings]:
    path = path or os.environ.get("KNOWLEDGE_SETTINGS")
    if not path:
        return {}
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if bad := [a for a in raw if not SCOPE.fullmatch(a)]:   # a typo would never match an agent and leave it on the defaults without a word
        raise ValueError(f"settings name no valid agent label: {sorted(bad)}")
    return {agent: RetrievalSettings(**values) for agent, values in raw.items()}

"""Retrieval and answer settings per agent (scope).

Set in the file named by KNOWLEDGE_SETTINGS (JSON: {"<agent label>": {...}}); an agent with no entry gets the defaults.
Every value is validated on load, so a bad file stops startup instead of changing answers silently."""
import json
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from synapse.errlog import warn_limited
from synapse.knowledge.passages import SCOPE
from synapse.providers.config import load_config
from synapse.providers.registry import Providers


DEFAULT_EMBEDDING = "bge-small-en-v1.5"


def models_root() -> Path:
    """The folder whose subfolders are embedding models (each: model.onnx and tokenizer.json, bge-style CLS pooling)."""
    own = os.environ.get("KNOWLEDGE_MODEL_DIR")
    return Path(own).parent if own else Path(__file__).resolve().parents[2] / "models"


def embedding_dir(name: str) -> Path:
    return Path(os.environ.get("KNOWLEDGE_MODEL_DIR") or models_root() / name) if name == DEFAULT_EMBEDDING else models_root() / name


def available_embeddings() -> list[str]:
    """The names a setting may hold: the default and every model folder that has its two files."""
    root = models_root()
    found = {d.name for d in root.iterdir() if (d / "model.onnx").is_file() and (d / "tokenizer.json").is_file()} if root.is_dir() else set()
    return sorted(found | {DEFAULT_EMBEDDING})


MAX_TOP_K = 6  # the answer record holds at most 6 passages; the agent's client accepts as many


RETIRED_KEYS = frozenset({"citation_required"})   # citations were locked on


class RetrievalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    top_k: int = Field(3, ge=1, le=MAX_TOP_K)
    temperature: float | None = Field(None, ge=0, le=1)   # None: the model's own default; sent only to a model that accepts it (sampling_offered)
    top_p: float | None = Field(None, gt=0, le=1)
    method: Literal["fused", "vector", "keyword"] = "fused"   # how passages are ranked; the refusal gate is the same for all
    min_score: float | None = Field(None, ge=0, le=1)   # raises the refusal gate; below the service's floor it changes nothing
    chunk_tokens: int = Field(320, ge=64, le=480)   # passage size when documents are split; changing it re-indexes this agent
    chunk_overlap: int = Field(60, ge=0, le=240)   # tokens repeated between neighbouring passages of a section
    embedding: str = Field(DEFAULT_EMBEDDING, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")   # a model folder name; changing it re-indexes
    answer_cache: bool = True   # public knowledge answers only (synapse/knowledge/cache.py)
    cache_similarity: float = Field(0.95, ge=0.9, le=1)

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

    @model_validator(mode="after")
    def _overlap_fits(self):
        if self.chunk_overlap > self.chunk_tokens // 2:
            raise ValueError("chunk_overlap is at most half of chunk_tokens")
        return self

    @property
    def index_profile(self) -> tuple[int, int, str]:
        """What the passages and vectors depend on: agents with the same profile share one index."""
        return self.chunk_tokens, self.chunk_overlap, self.embedding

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

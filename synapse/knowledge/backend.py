"""What the knowledge service needs from a passage store. `Index` (local SQLite and bge vectors) is the built-in one.

KNOWLEDGE_BACKEND="module:function" plugs in another: the function returns (backend, count_tokens, rebuild), where
rebuild() returns a fresh backend after a document change, or is None when documents cannot change."""
import importlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    import numpy as np

    from synapse.knowledge.passages import Passage
    from synapse.knowledge.result import SearchResult


@runtime_checkable
class KnowledgeBackend(Protocol):
    @property
    def passages(self) -> "list[Passage]": ...
    @property
    def version(self) -> str:
        """Changes whenever the content does: the answer cache keys on it."""
    def __len__(self) -> int: ...
    def search(self, query: str, tier: str, tag=None, scope: str = ..., top_k: int = ..., method: str | None = None,
               min_score: float | None = None) -> "SearchResult":
        """Must apply the audience (`tier`) and scope filters, and the refusal gate."""
    def embed_query(self, query: str) -> "np.ndarray":
        """A unit vector: the answer cache compares questions with it."""
    def without(self, doc_id: str) -> "KnowledgeBackend": ...


def load_backend(spec: str) -> tuple[KnowledgeBackend, Callable[[str], int], Callable | None]:
    module, _, name = spec.partition(":")
    if not name:
        raise ValueError(f"KNOWLEDGE_BACKEND must be module:function, not {spec!r}")
    return getattr(importlib.import_module(module), name)()

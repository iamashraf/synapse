"""Test helpers for the knowledge service. Test-only; nothing in synapse/ imports this."""
import hashlib
import re
from pathlib import Path

import numpy as np

from synapse.knowledge.passages import Passage


class FakeEmbedder:
    """Hashed bag of words, 64 dimensions, L2-normalised: the Embedder signature with no model."""

    dim = 64

    def embed(self, texts: list[str], *, query: bool = False) -> np.ndarray:
        out = np.zeros((len(texts), self.dim), dtype=np.float32)
        for row, text in enumerate(texts):
            for word in re.findall(r"\w+", text.lower()):
                out[row, int.from_bytes(hashlib.md5(word.encode()).digest()[:4], "little") % self.dim] += 1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(norms == 0, 1, norms)


def fake_passages(n: int) -> list[Passage]:
    return [Passage(f"d#{i}", "d", "D", "D", "public", f"text {i}") for i in range(n)]


def count_words(text: str) -> int:
    return len(text.split())


def write(root: Path, doc_id: str, audience: str, body: str) -> None:
    (root / f"{doc_id}.md").write_text(f"---\naudience: {audience}\napproved_by: compliance\neffective_date: 2026-01-01\n---\n{body}", encoding="utf-8")


def last_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s+", text.strip())[-1]


def shared_tail(a: str, b: str) -> str:
    """The longest suffix of a that is also a prefix of b."""
    for k in range(min(len(a), len(b)), 0, -1):
        if b.startswith(a[-k:]):
            return a[-k:]
    return ""


def passage_digest(passages: list[Passage]) -> str:
    """SHA-256 of every passage id and text, to prove a change to the documents left the passages alone."""
    return hashlib.sha256("\n".join(f"{p.passage_id}\t{p.text}" for p in passages).encode()).hexdigest()


def psg(passage_id: str, heading_path: str = "H", text: str = "x", **kw) -> dict:
    """A passage dict as the knowledge service returns it (n is set when the passage is shown)."""
    return {"n": 0, "passage_id": passage_id, "document": heading_path.split(" > ")[0], "heading_path": heading_path,
            "effective_date": "2026-01-01", "superseded_by": None, "score": 1.0, "text": text, **kw}


def drop_floor_for_fake_scores(monkeypatch) -> None:
    """Test-only: FakeEmbedder scores sit far below the owner's hard floor, so fixtures lower it. Never for production paths."""
    from synapse.knowledge import result as gate
    monkeypatch.setattr(gate, "GATE_FLOOR", 0.0)

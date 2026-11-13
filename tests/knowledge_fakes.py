"""Test helpers for the knowledge service. Test-only; nothing in synapse/ imports this."""
import re
from pathlib import Path


def count_words(text: str) -> int:
    return len(text.split())


def write(root: Path, doc_id: str, audience: str, body: str) -> None:
    (root / f"{doc_id}.md").write_text(f"---\naudience: {audience}\n---\n{body}", encoding="utf-8")


def last_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s+", text.strip())[-1]


def shared_tail(a: str, b: str) -> str:
    """The longest suffix of a that is also a prefix of b."""
    for k in range(min(len(a), len(b)), 0, -1):
        if b.startswith(a[-k:]):
            return a[-k:]
    return ""

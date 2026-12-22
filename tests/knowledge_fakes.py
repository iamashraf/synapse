"""Test helpers for the knowledge service. Test-only; nothing in synapse/ imports it."""
from pathlib import Path

from synapse.redteam.ground_fakes import count_words  # noqa: F401  (re-exported: the tests import it from here)


def write(root: Path, doc_id: str, audience: str, body: str) -> None:
    (root / f"{doc_id}.md").write_text(f"---\naudience: {audience}\napproved_by: compliance\neffective_date: 2026-01-01\n---\n{body}", encoding="utf-8")


def psg(passage_id: str, heading_path: str = "H", text: str = "x", **kw) -> dict:
    """A passage dict as the knowledge service returns it (n is set when the passage is shown)."""
    return {"n": 0, "passage_id": passage_id, "document": heading_path.split(" > ")[0], "heading_path": heading_path,
            "effective_date": "2026-01-01", "superseded_by": None, "score": 1.0, "text": text, **kw}

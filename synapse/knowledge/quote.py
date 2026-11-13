"""Format search passages for a model: screened, numbered and quoted as untrusted data."""
from collections.abc import Sequence
from dataclasses import dataclass

from synapse.guard import PREAMBLE, quote_untrusted, screen

HEADER = "Reference passages from bank documents. Cite the passage number like [1]."


@dataclass
class Formatted:
    text: str
    shown: list[dict]
    withheld: list[str]


def format_passages(passages: Sequence[dict], start: int = 1) -> Formatted:
    """Shown passages are numbered from `start`; a withheld passage takes no number."""
    shown: list[dict] = []
    withheld: list[str] = []
    blocks: list[str] = []
    for p in passages:
        if screen(f"{p['heading_path']}\n{p['text']}").flagged:
            withheld.append(p["passage_id"])
            continue
        n = start + len(shown)
        shown.append({**p, "n": n})
        blocks.append(quote_untrusted(f"[{n}] {p['heading_path']}\n{p['text']}", "tool_result"))
    if not shown:
        return Formatted("", [], withheld)
    return Formatted("\n".join([PREAMBLE, HEADER, *blocks]), shown, withheld)

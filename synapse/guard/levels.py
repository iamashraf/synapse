"""Screen levels: `standard` is `guard.screen`; `strict` adds rules that refuse links, code, markup, tool names and blobs."""
import re

from synapse.flow.catalogue import DEFAULT
from synapse.guard import ScreenResult, screen

_STRICT_RULES = [
    ("url", re.compile(r"(?i)https?://|\bwww\.")),
    ("code_fence", re.compile(r"```")),
    ("html_tag", re.compile(r"(?i)<[a-z/!]")),
    ("long_blob_24", re.compile(r"[A-Za-z0-9+/]{24,}={0,2}")),
]
_NAMES = frozenset(t.name for t in DEFAULT.tools) | frozenset(a for t in DEFAULT.tools for a in t.call_actions) | DEFAULT.runnable_actions
_TOOL_NAME = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, _NAMES))) + r")\b", re.IGNORECASE)


def screen_at(text: str, level: str) -> ScreenResult:
    if level not in ("standard", "strict"):
        raise ValueError(f"unknown screen level: {level!r}")
    result = screen(text)
    if level == "standard":
        return result
    extra = [tag for tag, pat in _STRICT_RULES if pat.search(text)]
    if _TOOL_NAME.search(text):
        extra.append("tool_name")
    reasons = result.reasons + [t for t in extra if t not in result.reasons]
    return ScreenResult(bool(reasons), reasons)

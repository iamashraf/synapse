"""Block envelope: names, strict base, one-line text screening, issues and the one version hash."""
import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from typing import Annotated, Literal, Mapping

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from synapse.versioned import VERSION as VERSION
from synapse.guard import screen
from synapse.tiers import TIERS

NAME = re.compile(r"[a-z][a-z_]{0,31}")
Tier = Literal["unverified", "voice_verified", "strong_verified"]

_MARKERS = ("frozen", "untrusted", "transfer_to", "bearer ")
_DIGITS = re.compile(r"[0-9](?:[ -]*[0-9]){7,}")
_WORD = re.compile(r"[a-z]+(?:_[a-z]+)+")
_TOOL_NAMES: frozenset[str] = frozenset()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


@dataclass(frozen=True)
class BlockIssue:
    code: str
    path: str
    message: str


class BlockError(ValueError):
    def __init__(self, issues: tuple[BlockIssue, ...]):
        super().__init__("; ".join(f"{i.path}: {i.code}" for i in issues))
        self.issues = issues


def register_tool_names(names) -> None:
    global _TOOL_NAMES
    _TOOL_NAMES = frozenset(names)


_MSG = {
    "too_long": "text is too long",
    "not_nfkc": "text is not in NFKC form",
    "control_char": "text must be one line with no control characters",
    "angle_bracket": "text must not contain angle brackets",
    "marker": "text contains a reserved marker",
    "text_screen": "text was flagged by the input screen",
    "digit_run": "text contains a long run of digits",
    "unknown_tool_name": "text names a tool that is not granted",
}


def check_text(text: str, path: str, *, allowed_tools: frozenset[str] = frozenset(), max_len: int) -> list[BlockIssue]:
    found = []
    if len(text) > max_len:
        found.append("too_long")
    if unicodedata.normalize("NFKC", text) != text:
        found.append("not_nfkc")
    if any(unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp") for ch in text):  # Zl/Zp: U+2028, U+2029 line breaks
        found.append("control_char")
    if "<" in text or ">" in text:
        found.append("angle_bracket")
    low = text.lower()
    if any(m in low for m in _MARKERS):
        found.append("marker")
    if screen(text).flagged:
        found.append("text_screen")
    if _DIGITS.search(text):
        found.append("digit_run")
    from synapse.studio import catalogue  # noqa: F401  importing it registers the tool names; a lazy import avoids the cycle
    if any(w in _TOOL_NAMES and w not in allowed_tools for w in _WORD.findall(low)):
        found.append("unknown_tool_name")
    return [BlockIssue(code, path, _MSG[code]) for code in found]


def Text(max_len: int) -> type:
    def _check(text: str) -> str:
        issues = check_text(text, "", max_len=max_len)
        if issues:
            raise BlockError(tuple(issues))
        return text

    # json_schema_extra only tells the console form the limit; _check is what refuses
    return Annotated[str, AfterValidator(_check), Field(json_schema_extra={"maxLength": max_len})]


def tier_at_least(have: str, need: str) -> bool:
    return TIERS.index(have) >= TIERS.index(need)


def canonical_json(data: Mapping) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def dump(model: BaseModel) -> dict:
    return model.model_dump(mode="json", by_alias=True)


def version_sha(body: Mapping, locks: Mapping | None = None) -> str:
    return hashlib.sha256(canonical_json({"body": body, "locks": locks})).hexdigest()


def sha256_of(model: BaseModel) -> str:
    return version_sha(dump(model), None)

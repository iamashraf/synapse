"""What an entry can do. Built in for Claude and OpenAI; an openai-compatible server has none until it is declared
and probed. Never guess: undeclared means false. Sampling is the one exception: every non-Claude kind forwards it."""
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from synapse.providers.config import ProviderEntry

# Copied from livekit-plugins-anthropic 1.8.11, plugins/anthropic/llm.py:50-55 (_NO_FORCED_TOOL_CHOICE_PATTERNS):
# the plugin sends tool_choice "auto" instead of a forced choice for these models.
NO_FORCED_TOOL = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-mythos-5-1")
# Models that accept thinking={"type": "disabled"} (at effort high or below). Sonnet 5.5, Opus 5.5, Fable and Mythos
# reject it with a 400; an unknown model is treated as rejecting it.
THINKING_DISABLE = ("claude-haiku-5-5",)
# temperature and top_p (the knowledge settings) go only to a model that accepts them. Claude refuses non-default values
# from Opus 4.7 on (Haiku 5.5, Sonnet 5.5 and Opus 5.5 included), and API version 2026-10-21 on every model, so no Claude
# entry takes them. Other kinds forward both (adapters.PASSED_THROUGH); an entry whose server refuses them declares sampling = false.
# The models the studio assistant may run on.
ASSISTANT_DEFAULT = "claude-haiku-5-5"  # what the assistant reports when it has no key (NoKey)
ASSISTANT_MODELS = frozenset({"claude-sonnet-5-5", ASSISTANT_DEFAULT})


@dataclass(frozen=True)
class Capabilities:
    streaming: bool
    tools: bool
    forced_tool: bool
    usage: str  # exact | estimated | none
    token_count: str  # api | probe | none
    caching: str  # ephemeral | automatic | none
    context_window: int | None
    thinking_disable: bool = False
    sampling: bool = False

    def has(self, need: str) -> bool:
        v = getattr(self, need)
        return v in ("exact", "estimated", "api", "probe") if isinstance(v, str) else bool(v)


def _builtin(entry: ProviderEntry) -> dict:
    if entry.kind.startswith("anthropic"):
        return dict(streaming=True, tools=True, forced_tool=not entry.model.startswith(NO_FORCED_TOOL),
                    usage="exact", token_count="api", caching="ephemeral", context_window=None,
                    thinking_disable=entry.model.startswith(THINKING_DISABLE))
    if entry.kind == "openai":
        return dict(streaming=True, tools=True, forced_tool=True, usage="exact", token_count="probe",
                    caching="automatic", context_window=None, sampling=True)
    return dict(streaming=False, tools=False, forced_tool=False, usage="none", token_count="none",
                caching="none", context_window=None, sampling=True)


def effective(entry: ProviderEntry) -> Capabilities:
    declared = entry.capabilities.model_dump(exclude_none=True)
    # a forced tool sent another way (see ProviderEntry.forced_tool_via) counts; an openai-compatible entry still needs its probe
    emulated = {"forced_tool": True} if entry.forced_tool_via != "tool_choice" else {}
    return Capabilities(**{**_builtin(entry), **declared, **emulated})


def config_hash(entry: ProviderEntry) -> str:
    """The probe record is valid only for this exact entry. The key file's path is not part of it."""
    canon = json.dumps(entry.model_dump(exclude={"secret_file"}), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


@dataclass(frozen=True)
class ProbeRecord:
    entry: str
    model: str
    config_hash: str
    probed_at: str
    checks: dict = field(default_factory=dict)  # name -> True, False, or None when not tested
    first_token_s: float | None = None
    tokens_per_s: float | None = None
    passed: bool = False
    notes: list = field(default_factory=list)  # one line per failed check, with the numbers


def probe_path(entry_name: str, root: Path) -> Path:
    return root / "results" / "providers" / f"{entry_name}.json"


def _read_record(path: Path) -> ProbeRecord | None:
    try:
        return ProbeRecord(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return None


def read_probe(entry_name: str, entry: ProviderEntry, root: Path) -> ProbeRecord | None:
    """The record for this entry, only when it was made against the entry as configured now."""
    rec = _read_record(probe_path(entry_name, root))
    return rec if rec and rec.config_hash == config_hash(entry) else None


def probe_state(entry_name: str, entry: ProviderEntry, root: Path) -> str:
    """ok, failed, stale (a record for an older config) or none."""
    rec = _read_record(probe_path(entry_name, root))
    if rec is None:
        return "none"
    if rec.config_hash != config_hash(entry):
        return "stale"
    return "ok" if rec.passed else "failed"

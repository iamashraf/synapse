"""The places the system calls a model, and what each one needs from the entry it is bound to."""
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from synapse.flow.model import NAME_ID

if TYPE_CHECKING:
    from synapse.providers.config import ProvidersConfig

DEFINITIONS = Path(__file__).resolve().parents[2] / "seed" / "studio" / "agent"


@dataclass(frozen=True)
class Role:
    name: str
    service: str
    sees_caller_content: bool
    needs: frozenset[str]  # capability names: streaming, tools, forced_tool, usage, token_count
    timeout_s: float | None  # None leaves the SDK default
    retries: int | None


def _role(name, service, caller, needs, timeout=None, retries=None) -> Role:
    return Role(name, service, caller, frozenset(needs), timeout, retries)


ROLES: dict[str, Role] = {r.name: r for r in (
    _role("voice", "agent", True, ("streaming", "tools", "usage")),
    _role("summariser", "agent", True, ("usage",), 3.5, 1),
    _role("compactor", "agent", True, ("usage",), 6.0, 1),
    _role("memory.extract", "agent", True, ("usage",), 20.0, 1),  # post-call facts, off every call path
    _role("observer", "observer", True, ("forced_tool", "usage")),
    _role("supervisor", "observer", True, ("forced_tool", "usage")),
    _role("eval.judge", "native", False, ("forced_tool", "usage"), 30.0, 2),
    _role("simcaller", "native", False, ("usage",), 30.0, 2),
    _role("optimiser", "native", False, ("usage",), 30.0, 2),
    _role("builder", "studio-assistant", False, ("forced_tool", "usage")),
)}
OBSERVERS = frozenset({"sentiment", "guardrail", "quality", "reviewer"})


def parent_role(name: str) -> str | None:
    head, dot, _ = name.partition(".")
    return head if dot and head in ("voice", "observer") else None


def names() -> frozenset[str]:
    """The agents shipped in the image. A console-built one may have its own voice.<agent> entry too (role_names_valid)."""
    return frozenset(p.stem for p in DEFINITIONS.glob("*.json"))


def role_names_valid(name: str) -> bool:
    if name in ROLES:
        return True
    head, _, tail = name.partition(".")
    if head == "voice":
        return NAME_ID.fullmatch(tail) is not None  # a console-built agent is not known here
    return head == "observer" and tail in OBSERVERS


def agent_model_roles(agent: str) -> frozenset[str]:
    """The roles an agent definition may name: the voice role, or its own voice.<agent> entry (subject_for falls back to voice)."""
    return frozenset({"voice", f"voice.{agent}"})


def role_def(name: str) -> Role:
    """The role itself, or its parent for voice.<agent> and observer.<name>."""
    return ROLES[name] if name in ROLES else ROLES[parent_role(name)]


def subject_for(agent: str, cfg: "ProvidersConfig") -> str:
    """The entry the eval grades: the one callers of this agent hear. It is never configured on its own."""
    for role in (f"voice.{agent}", "voice"):
        b = cfg.roles.get(role)
        if b and b.provider:
            return b.provider
    return cfg.default

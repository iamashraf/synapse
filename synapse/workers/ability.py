"""A tool and the agent hooks it needs. The catalogue names each impl's factory; a factory binds both to one host agent."""
import importlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from livekit.agents.llm import FunctionTool

from synapse.studio import catalogue

# facts: async, returns data for the caller-data block (untrusted); each hook quotes or checks its own text. rules: sync, returns code constants only, for the system text.
# screened: sync, on a turn the screen passed, before the record read; may return a task the turn cancels if it goes unused.
# turn_start: sync, first on every caller turn; may return a task the turn cancels if it goes unused.
# transcribed: sync, each non-empty final transcript of the agent's own STT, before the turn commits; must not block.
# stt_closed: sync, once when that STT stream ends (an AgentTask's pause closes it without on_exit).
HOOKS = frozenset({"facts", "rules", "turn_start", "screened", "before_turn", "llm_node", "on_enter", "on_exit", "transcribed", "stt_closed"})


@dataclass(frozen=True)
class Made:
    tool: FunctionTool
    hooks: Mapping[str, Callable] = field(default_factory=dict)

    def __post_init__(self):
        if bad := set(self.hooks) - HOOKS:
            raise ValueError(f"unknown hook: {sorted(bad)}")


def factory(impl_id: str) -> Callable[[Any], Made]:
    """The factory the catalogue names for an impl; KeyError for an unknown id."""
    if (impl := catalogue.get(impl_id)) is None:
        raise KeyError(impl_id)
    module, _, name = impl.factory.partition(":")
    return getattr(importlib.import_module(module), name)

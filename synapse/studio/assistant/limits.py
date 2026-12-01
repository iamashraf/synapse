"""The assistant's caps. Kept apart so the studio's routes can show them without importing the worker (and its model client)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AssistantLimits:
    turn_tool_calls: int = 8
    session_turns: int = 40
    session_tokens: int = 60_000
    daily_tokens_per_admin: int = 200_000
    wall_s: float = 120
    model_timeout_s: float = 60  # one model call; a hung call ends the turn with the closing message

    @classmethod
    def from_env(cls, env=os.environ) -> "AssistantLimits":
        """The one tunable cap: ASSISTANT_DAILY_TOKENS_PER_ADMIN (default 200,000). A value that is not a positive whole number stops startup."""
        raw = env.get("ASSISTANT_DAILY_TOKENS_PER_ADMIN")
        if raw is None:
            return cls()
        if not raw.isdigit() or int(raw) <= 0:
            raise ValueError("ASSISTANT_DAILY_TOKENS_PER_ADMIN must be a positive whole number")  # the raw value is not echoed
        return cls(daily_tokens_per_admin=int(raw))

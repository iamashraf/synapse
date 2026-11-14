"""The assistant's caps. Kept apart so the studio's routes can show them without importing the worker (and its model client)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class AssistantLimits:
    turn_tool_calls: int = 8
    session_turns: int = 40
    session_tokens: int = 60_000
    daily_tokens_per_admin: int = 200_000
    wall_s: float = 120
    model_timeout_s: float = 60  # one model call; a hung call ends the turn with the closing message

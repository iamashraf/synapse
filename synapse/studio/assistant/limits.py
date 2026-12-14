"""The assistant's caps. Kept apart so the studio's routes can show them without importing the worker (and its model client)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AssistantLimits:
    turn_tool_calls: int = 8
    session_turns: int = 40
    session_tokens: int = 60_000
    daily_tokens_per_admin: int = 200_000
    session_tokens_soft: int | None = None  # soft: logged and counted when crossed, the chat goes on; within MAX_TOKENS of its hard cap it may never fire (the stop comes first), so "no crossing" is not "under the limit"
    daily_tokens_per_admin_soft: int | None = None
    wall_s: float = 120
    model_timeout_s: float = 60

    @classmethod
    def from_env(cls, env=os.environ) -> "AssistantLimits":
        """The tunable caps: ASSISTANT_DAILY_TOKENS_PER_ADMIN (default 200,000) and ASSISTANT_SESSION_TOKENS (default 60,000) stop the chat.
        The same names with _SOFT (off by default, empty is unset) only log and count. A value that is not a positive whole number, or a soft above its hard cap, stops startup."""
        got = cls(**{field: _positive(env, name) for field, name in (
            ("daily_tokens_per_admin", "ASSISTANT_DAILY_TOKENS_PER_ADMIN"), ("session_tokens", "ASSISTANT_SESSION_TOKENS"),
            ("daily_tokens_per_admin_soft", "ASSISTANT_DAILY_TOKENS_PER_ADMIN_SOFT"), ("session_tokens_soft", "ASSISTANT_SESSION_TOKENS_SOFT"))
            if name in env and not (name.endswith("_SOFT") and env[name] == "")})  # an empty soft value is unset (compose's ${VAR:-})
        for hard, soft, name in ((got.session_tokens, got.session_tokens_soft, "ASSISTANT_SESSION_TOKENS"),
                                 (got.daily_tokens_per_admin, got.daily_tokens_per_admin_soft, "ASSISTANT_DAILY_TOKENS_PER_ADMIN")):
            if soft is not None and soft > hard:
                raise ValueError(f"{name}_SOFT must not be above {name}")
        return got


def _positive(env, name: str) -> int:
    raw = env[name]
    if not raw.isdigit() or int(raw) <= 0:
        raise ValueError(f"{name} must be a positive whole number")  # the raw value is not echoed
    return int(raw)


EVAL_WORKERS_MAX = 16


def eval_workers(env=os.environ) -> int:
    """STUDIO_EVAL_WORKERS: threads that each run one model eval at a time (default 4, 1 is serial). A value outside 1..16 stops startup."""
    raw = env.get("STUDIO_EVAL_WORKERS", "4")
    if not raw.isdigit() or not 1 <= int(raw) <= EVAL_WORKERS_MAX:
        raise ValueError(f"STUDIO_EVAL_WORKERS must be a whole number from 1 to {EVAL_WORKERS_MAX}")
    return int(raw)

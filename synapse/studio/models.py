"""The studio's switches and the models its red team gate compares. Every switch is off unless its value is `1`.

| env                       | what it does                                                                                  |
| STUDIO_AGENT_EVAL         | an agent's gate waits for its model eval (set by compose, default 1)                           |
| STUDIO_RED_TEAM_REQUIRED  | gate check `red_team_present`: an agent that writes or holds personal data needs red team tests |
| STUDIO_JUDGE_DIFFERS      | gate check `judge_differs`: the `voice` and `eval.judge` roles must resolve to different models |
| STUDIO_RED_TEAM_RERUN     | the job loop queues a rerun of a live agent's red team when its agent or judge model changed     |
"""
import logging
import os
from collections.abc import Mapping

from synapse.providers.config import ConfigError, load_config
from synapse.providers.registry import Providers

log = logging.getLogger(__name__)


def current_models(agent: str | None = None, env: Mapping[str, str] = os.environ) -> dict[str, str]:
    """The model ids the roles resolve to now: `agent_model` (role voice, for this agent when it has its own binding) and
    `judge_model` (role eval.judge). Reads the providers file each call, so a config change shows at once."""
    reg = Providers(load_config(env=env), env)
    try:
        agent_model = reg.resolve("voice", agent).model if agent else reg.resolve("voice").model
    except ValueError:  # an agent name the role table does not know resolves as plain voice
        agent_model = reg.resolve("voice").model
    return {"agent_model": agent_model, "judge_model": reg.resolve("eval.judge").model}


def switches(env: Mapping[str, str] = os.environ) -> dict:
    """The keyword arguments of `Studio` that the environment sets. A config that cannot be read fails the check it feeds
    (`judge_differs` is then False) instead of stopping the studio."""
    on = lambda key: env.get(key) == "1"

    def models(agent: str) -> dict | None:
        try:
            return current_models(agent, env)
        except (ConfigError, OSError, KeyError, ValueError) as e:
            log.warning("studio: the role models cannot be read: %s", type(e).__name__)
            return None

    def differ() -> bool:
        m = models(None)
        return bool(m) and m["agent_model"] != m["judge_model"]

    return {"agent_eval": on("STUDIO_AGENT_EVAL"), "red_team_required": on("STUDIO_RED_TEAM_REQUIRED"),
            "models_differ": differ if on("STUDIO_JUDGE_DIFFERS") else None,
            "models": models if on("STUDIO_RED_TEAM_RERUN") or on("STUDIO_JUDGE_DIFFERS") else None,
            "auto_rerun": on("STUDIO_RED_TEAM_RERUN")}

"""The one knowledge search timeout. Cheap to import: the tool spec and the router read it without the worker."""
from synapse.envcfg import env_setting


def knowledge_timeout_s() -> float:
    """Seconds one knowledge search may take, from the worker's side. At least 0.5, or the service does not start: below it the router has no time left for a provider."""
    return env_setting("KNOWLEDGE_TIMEOUT_S", "2.5", float, 0.5)

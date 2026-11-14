"""Plain http until the cutover, TLS after it. One place decides which, from the environment. Standard library only."""
import os
from pathlib import Path

from synapse.tls.files import server_context


def require_tls(env=os.environ) -> bool:
    value = env.get("SYNAPSE_REQUIRE_TLS")
    if value not in (None, "0", "1"):  # "true" or "yes" must not silently leave the stack on plain http
        raise ValueError("SYNAPSE_REQUIRE_TLS must be unset, 0 or 1")
    return value == "1"


def server_folder(env=os.environ, *, calls_services: bool) -> Path | None:
    """The server identity folder, or None for the legacy plain-http path. Partial or unreadable config is a ValueError."""
    folder = env.get("TLS_SERVER_DIR")
    if not folder:
        if require_tls(env):
            raise ValueError("TLS_SERVER_DIR is required")
        return None
    server_context(Path(folder), require_client_cert=False)  # a missing or unreadable folder stops startup, naming it
    if calls_services and not env.get("TLS_CLIENT_DIR"):
        raise ValueError("TLS_CLIENT_DIR is required when TLS_SERVER_DIR is set")
    return Path(folder)

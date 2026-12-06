"""The connector tool names a flow may list, read from the console's tools export (TOOLS_EXPORT).

Publish mode sets `Catalogue.connectors` to the registered names, in any state: state gates at offer and call time.
Load mode leaves it None, so a stored flow still loads when the export is missing (validate checks the name's form only)."""
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from synapse.flow.catalogue import DEFAULT, Catalogue

log = logging.getLogger(__name__)


class ConnectorExportError(Exception):
    pass


def exported(path: str | Path) -> dict[str, str]:
    """Each connector tool's name and state, in any state. An entry whose name is not a string is skipped: no step could list it."""
    try:
        return {t["name"]: t["state"] for t in json.loads(Path(path).read_text())["tools"] if isinstance(t["name"], str)}
    except (OSError, ValueError, LookupError, TypeError) as e:
        raise ConnectorExportError(f"tools export {path} is unreadable: {type(e).__name__}") from e


def registered_names(path: str | Path) -> frozenset[str]:
    return frozenset(exported(path))


def publish_catalogue(base: Catalogue = DEFAULT, env: Mapping = os.environ, *, required: bool = True) -> Catalogue:
    """An unreadable export always raises: a publish never falls back to load mode. With TOOLS_EXPORT unset no connector
    tool can exist, so `required` gives publish mode with nothing registered, and not required gives load mode."""
    path = env.get("TOOLS_EXPORT")
    if path:
        return replace(base, connectors=registered_names(path))
    if required:
        return replace(base, connectors=frozenset())
    log.warning("TOOLS_EXPORT is unset: connector tool names are checked for form only")
    return base

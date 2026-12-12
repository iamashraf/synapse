"""The constructs, in build order (docs/running-locally.md follows the same order)."""
from . import connectors, knowledge, tools

REGISTRY = {c.name: c for c in (connectors.CONSTRUCT, tools.CONSTRUCT, knowledge.CONSTRUCT)}
ORDER = tuple(REGISTRY)

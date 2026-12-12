"""The constructs, in build order (docs/running-locally.md follows the same order)."""
from .core import Construct

REGISTRY: dict[str, Construct] = {}
ORDER = tuple(REGISTRY)

"""The constructs, in build order (docs/running-locally.md follows the same order)."""
from . import connectors, knowledge, media, observers, staff, tools

REGISTRY = {c.name: c for c in (staff.CONSTRUCT, connectors.CONSTRUCT, tools.CONSTRUCT, knowledge.CONSTRUCT, observers.CONSTRUCT,
                                 media.WAVS, media.VOICE)}
ORDER = tuple(REGISTRY)

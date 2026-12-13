"""The constructs, in build order (setup-with-cloud-profile.md follows the same order)."""
from . import bank, connectors, escalation, knowledge, lines, media, observers, staff, tools

REGISTRY = {c.name: c for c in (staff.CONSTRUCT, connectors.CONSTRUCT, tools.CONSTRUCT, bank.BANK, bank.CALLERS, lines.CONSTRUCT, escalation.CONSTRUCT, knowledge.CONSTRUCT, observers.CONSTRUCT,
                                 media.WAVS, media.VOICE)}
ORDER = tuple(REGISTRY)

"""Settings read from the environment."""
import math
import os


def env_setting(name: str, default: str, kind: type, low: float, high: float = math.inf) -> int | float:
    """Read one numeric setting; a value that does not parse or breaks its range stops startup."""
    raw = os.environ.get(name, default)
    try:
        value = kind(raw)
        ok = math.isfinite(value) and value >= low and value <= high and (low > 0 or value > 0)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"{name} must be a {kind.__name__} from {low} to {high}")  # the raw value is not echoed
    return value

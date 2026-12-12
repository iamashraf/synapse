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
        floor = "above 0" if low == 0 else f"from {low}"  # low=0 means "greater than 0", not "0 or more"
        raise ValueError(f"{name} must be a {kind.__name__} {floor} to {high}")  # the raw value is not echoed
    return value

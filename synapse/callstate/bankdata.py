"""The sample bank as data (seed/sample-bank/customers.json and callers.json). No PIN, card ending or date of birth is in them:
those are generated when a customer is inserted."""
import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "seed" / "sample-bank"  # /app/seed/sample-bank in the image


def load(path: Path | str, key: str) -> list[dict]:
    return json.loads(Path(path).read_text())[key]


def customers(path: Path | str = DATA_DIR / "customers.json") -> list[dict]:
    return load(path, "customers")


def callers(path: Path | str = DATA_DIR / "callers.json") -> list[dict]:
    return load(path, "callers")


def card_plan(rows: list[dict]) -> tuple[tuple[str, str, str], ...]:
    """(card id, customer id, kind) per card."""
    return tuple((c["id"], r["id"], c["kind"]) for r in rows for c in r["cards"])

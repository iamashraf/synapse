"""The seeded customers' keypad details, read at run time from the call-state service's own seed.

shortcut: a regex over app.py (the way e2e/tests/lost-card.spec.mjs does it); read the seed from a fixture if it moves.
Nothing here is logged, and no error message holds a PIN or a card digit."""
import re
from functools import cache
from pathlib import Path

_APP = Path(__file__).resolve().parents[1] / "callstate" / "app.py"


@cache
def _seed() -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    src = _APP.read_text()
    pins = dict(re.findall(r'\("(C\d+)", "(\d+)"\)', src))
    cards = {(c, kind): last4 for c, last4, kind in
             re.findall(r'\("CARD-[^"]*", "(C\d+)", "(\d{4})", "(debit|credit)", "active"\)', src)}
    return pins, cards


def credentials(customer: str, card: str) -> tuple[str, str]:
    """(PIN, last 4 digits of that customer's card of this kind)."""
    pins, cards = _seed()
    if customer not in pins or (customer, card) not in cards:
        raise ValueError("unknown customer or card kind")
    return pins[customer], cards[(customer, card)]

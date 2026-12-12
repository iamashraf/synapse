"""The simulator's seeded customers: a fixed fixture for its own in-process, throwaway call-state (runner.py passes it as
`seed_creds`). No deployed stack can use these values: a stack seeds random ones, and only with SYNAPSE_DEMO_SEED=1.

Nothing here is logged, and no error message holds a PIN or a card digit."""
from synapse.callstate.app import SEED_CARD_PLAN, SeedCredentials

FIXTURE = SeedCredentials(
    pins={"C1001": "4821", "C1002": "7305"},
    last4={"CARD-1001-A": "1111", "CARD-1001-B": "2222", "CARD-1002-A": "3333"})


def credentials(customer: str, card: str) -> tuple[str, str]:
    """(PIN, last 4 digits of that customer's card of this kind)."""
    cards = {(c, kind): FIXTURE.last4[card_id] for card_id, c, kind in SEED_CARD_PLAN}
    if customer not in FIXTURE.pins or (customer, card) not in cards:
        raise ValueError("unknown customer or card kind")
    return FIXTURE.pins[customer], cards[(customer, card)]

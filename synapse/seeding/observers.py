"""observers: the two settings the background scorers read from the environment at `up`. Config, never seeded: this only checks them."""
import math

from .core import Construct, Ctx, Item

# the stack reads them from the shell that runs `scripts/stack.sh up`
INTERVENTIONS, CAP = "OBSERVER_INTERVENTIONS", "OBSERVER_SPEND_CAP_USD"
DEFAULT_CAP = "2"  # USD per UTC day, deploy/compose.yaml


def plan(ctx: Ctx) -> list[Item]:
    from synapse.interventions import allowed_kinds
    items = []
    raw = ctx.env.get(INTERVENTIONS, "")
    try:
        kinds = ", ".join(sorted(allowed_kinds(raw)))
        items.append(Item(INTERVENTIONS, "unchanged", kinds or "unset: score only"))
    except ValueError as e:
        items.append(Item(INTERVENTIONS, "invalid", str(e)))
    cap = ctx.env.get(CAP, "")
    try:
        ok = not cap or (math.isfinite(v := float(cap)) and v >= 0)
    except ValueError:
        ok = False
    items.append(Item(CAP, "unchanged" if ok else "invalid", f"{cap or 'unset: ' + DEFAULT_CAP} USD a day" if ok else "not a number of dollars, 0 or more"))
    return items


def apply(ctx: Ctx, item: Item) -> None:
    raise AssertionError("observers writes nothing")


CONSTRUCT = Construct("observers", "C", "observer env settings (check only)", plan, apply)

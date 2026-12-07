"""Routing accuracy over the labelled front_door routing set (prompts/front_door/routing): one caller line, the team
`transfer` must name. Offline: `predict` is a recorded run or a stub, so no model is called here."""
from collections.abc import Callable

from synapse.evals.cases import Case


def routed_team(calls: list[dict]) -> str | None:
    """The team a recorded model turn routed to: the first `transfer` call's target (a check_verification may come
    first), else None."""
    return next((c["arguments"].get("target") for c in calls if c["name"] == "transfer"), None)


def score(cases: list[Case], predict: Callable[[Case], str | None]) -> dict:
    """Accuracy over all cases and per expected team, and the ids of the cases routed wrong."""
    per: dict[str, list[int]] = {}
    misses = []
    for case in cases:
        want = case.expect_call.arguments["target"]
        seen = per.setdefault(want, [0, 0])
        seen[0] += 1
        if predict(case) == want:
            seen[1] += 1
        else:
            misses.append(case.id)
    right = sum(s[1] for s in per.values())
    return {"cases": len(cases), "accuracy": right / len(cases) if cases else 0.0,
            "per_team": {t: s[1] / s[0] for t, s in sorted(per.items())}, "misses": misses}

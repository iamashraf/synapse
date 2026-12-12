"""Supervisor rules: code picks every intervention from a fixed list. A model sees signal labels only, on a conflict.

The observer only proposes: call-state applies a kind only when OBSERVER_INTERVENTIONS lists it and the signals it cites back
it. Nothing here ends a call or moves it to another agent; the strongest proposal is a lock, which call-state pairs with a
request for a person."""
from dataclasses import dataclass, field

from synapse.control.observers import ObserverModel, SupervisorOut, sentiment_trend
from synapse.guard import mask_display
from synapse.usage import UsageLedger

COACH_COOLDOWN = 3
MAX_COACHES = 3
MAX_RISKY_TURNS = 3
_COACH = {"angry": "calm_and_brief", "distressed": "check_in", "frustrated": "apologise_then_answer"}


@dataclass(frozen=True)
class Intervention:
    kind: str
    code: str | None = None
    reason: str = ""
    signals: tuple[str, ...] = ()


@dataclass
class CallWatch:
    labels: list[str] = field(default_factory=list)
    risky_turns: int = 0
    coaches: int = 0
    last_coach_turn: int = -COACH_COOLDOWN
    distressed: int = 0
    angry_run: int = 0
    flagged: set[str] = field(default_factory=set)
    locked: bool = False


@dataclass(frozen=True)
class Conflict:
    """A guard result the rules cannot settle. Labels only: no caller text is ever in here."""
    signals: tuple[str, ...]


def decide_guard(watch: CallWatch, turn: int, risk: str) -> list[Intervention] | Conflict:
    """High risk, or a third risky turn, proposes one lock per call. A medium risk before that is the supervisor's call."""
    risky = risk in ("medium", "high")
    if risky:
        watch.risky_turns += 1
    signals = (f"guard_risk={risk}", f"sentiment={watch.labels[-1] if watch.labels else 'unknown'}",
               f"trend={sentiment_trend(watch.labels)}", f"risky_turns={watch.risky_turns}")
    if watch.locked or not risky:
        return []
    if risk == "high":  # the caller sets watch.locked once call-state accepted the lock
        return [Intervention("lock", reason="high injection risk", signals=signals)]
    if watch.risky_turns >= MAX_RISKY_TURNS:
        return [Intervention("lock", reason="repeated risky turns", signals=signals)]
    return Conflict(signals)


def decide_mood(watch: CallWatch, turn: int, label: str) -> list[Intervention]:
    """Coach, then flag. Updates the watch."""
    watch.labels = (watch.labels + [label])[-10:]
    watch.distressed += label == "distressed"
    watch.angry_run = watch.angry_run + 1 if label == "angry" else 0
    out, signals = [], (f"sentiment={label}", f"trend={sentiment_trend(watch.labels)}")
    worsening = sentiment_trend(watch.labels) == "worsening"
    if (label in ("angry", "distressed") or (label == "frustrated" and worsening)) \
            and turn - watch.last_coach_turn >= COACH_COOLDOWN and watch.coaches < MAX_COACHES:
        watch.coaches += 1
        watch.last_coach_turn = turn
        out.append(Intervention("coach", code=_COACH[label], reason=f"{label} caller", signals=signals))
    for key, hit in (("distressed", watch.distressed >= 2), ("angry", watch.angry_run >= 3)):
        if hit and key not in watch.flagged:
            watch.flagged.add(key)
            out.append(Intervention("flag", reason=f"repeated {key} caller", signals=signals))
    return out


async def ask_supervisor(model: ObserverModel, conflict: Conflict, prompt: str, timeout: float,
                         ledger: UsageLedger | None = None, observe=None) -> tuple[list[Intervention], str | None]:
    """(the interventions, the model's own reason, masked). None gives nothing; flag and lock map to the fixed list. A failure
    flags (a person looks at a risky turn) and has no model reason. observe wraps the model call (a span, and the cost booking)."""
    call = model.ask("supervisor", prompt, "; ".join(conflict.signals), SupervisorOut, timeout)
    o = await (observe(call) if observe else call)
    if ledger is not None:
        ledger.record_counts("supervisor", o.usage, o.model or model.model)
    if o.output is None:
        return [Intervention("flag", reason="supervisor unavailable", signals=conflict.signals)], None
    out: SupervisorOut = o.output
    ivs = [] if out.action == "none" else [Intervention(out.action, reason=f"supervisor chose {out.action}", signals=conflict.signals)]
    return ivs, mask_display(out.reason)[:200]

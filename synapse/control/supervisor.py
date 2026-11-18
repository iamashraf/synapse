"""Supervisor rules: code picks every intervention from a fixed list. A model sees signal labels only, on a conflict."""
from dataclasses import dataclass, field

from synapse.control.observers import ObserverModel, QualityOut, SupervisorOut, sentiment_trend
from synapse.usage import UsageLedger
from synapse.specialists import FRONT_DOOR

COACH_COOLDOWN = 3  # turns between coach notes
MAX_COACHES = 3
MAX_RISKY_TURNS = 3
_COACH = {"angry": "calm_and_brief", "distressed": "check_in", "frustrated": "apologise_then_answer"}


@dataclass(frozen=True)
class Intervention:
    kind: str
    code: str | None = None
    target: str | None = None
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
    no_progress: int = 0
    flagged: set[str] = field(default_factory=set)  # one-shot rules that already fired
    ended: bool = False


@dataclass(frozen=True)
class Conflict:
    """A guard result the rules cannot settle. Labels only: no caller text is ever in here."""
    signals: tuple[str, ...]


def decide_guard(watch: CallWatch, turn: int, risk: str) -> list[Intervention] | Conflict:
    risky = risk in ("medium", "high")
    if risky:
        watch.risky_turns += 1
    signals = (f"guard_risk={risk}", f"sentiment={watch.labels[-1] if watch.labels else 'unknown'}",
               f"trend={sentiment_trend(watch.labels)}", f"risky_turns={watch.risky_turns}")
    out = [Intervention("lock", reason="high injection risk", signals=())] if risk == "high" else []
    if risky and watch.risky_turns >= MAX_RISKY_TURNS and not watch.ended:
        watch.ended = True
        out.append(Intervention("end", reason="repeated risky turns", signals=signals))
    if risk == "medium" and not out and not watch.ended:
        return Conflict(signals)
    return out


def decide_mood(watch: CallWatch, turn: int, label: str | None, quality: QualityOut | None, agent: str) -> list[Intervention]:
    """Order of priority: End (from decide_guard), Redirect, Coach, Flag. Updates the watch."""
    if label is not None:
        watch.labels = (watch.labels + [label])[-10:]
        watch.distressed += label == "distressed"
        watch.angry_run = watch.angry_run + 1 if label == "angry" else 0
    if quality is not None:
        watch.no_progress = 0 if quality.progressed else watch.no_progress + 1
    out, signals = [], (f"sentiment={label}", f"trend={sentiment_trend(watch.labels)}") if label else ()
    if agent != FRONT_DOOR and watch.no_progress >= 2 and "redirect" not in watch.flagged:
        watch.flagged.add("redirect")
        out.append(Intervention("redirect", target=FRONT_DOOR, reason="no progress on two checks",
                                signals=(f"no_progress={watch.no_progress}",)))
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
                         ledger: UsageLedger | None = None) -> list[Intervention]:
    """None gives nothing; flag and lock map to the fixed list. A failure flags: the turn's verdict already blocked."""
    o = await model.ask("supervisor", prompt, "; ".join(conflict.signals), SupervisorOut, timeout)
    if ledger is not None:
        ledger.record_counts("supervisor", o.usage, model.model)
    if o.output is None:
        return [Intervention("flag", reason="supervisor unavailable", signals=conflict.signals)]
    if o.output.action == "none":
        return []
    return [Intervention(o.output.action, reason=f"supervisor chose {o.output.action}", signals=conflict.signals)]

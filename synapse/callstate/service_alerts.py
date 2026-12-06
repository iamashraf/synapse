"""Service alerts: a problem with the service itself, not with one call, in the staff alerts feed.

Every other alert derives from a live call row. A call whose start failed has no row (its dispatch failure deletes it),
so an agent fleet that never takes a job raised nothing while the customer page said the systems were down. These
checks read the call starts themselves: each start either gets an agent or it does not.

One registry (CHECKS) of small functions over one Facts snapshot. Thresholds are the Settings below, nowhere else.
A Tracker turns the checks' answers into alerts: one alert per problem, held through a short recovery so a flapping
problem stays one alert, and resolved (gone from the list) once the problem has stayed away for clear_s.
"""
import hashlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from synapse.callstate.limits import env_setting


@dataclass(frozen=True)
class Settings:
    agent_misses: int = 3  # call starts in a row that got no agent
    agent_join_s: float = 30.0  # a live call whose room has had no agent this long counts as a miss
    first_audio_s: float = 8.0  # the median gap from the caller's turn end to the answer's first audio, over the window
    latency_turns: int = 5  # timed turns the latency check needs before it judges
    latency_window_s: float = 600.0
    queue_waiting: int = 5  # callers queued for a person in one queue
    observer_quiet_s: float = 120.0  # caller lines this long after the observer's newest signal, once it has written any
    clear_s: float = 60.0  # a problem must stay away this long before its alert resolves
    connector_reports: int = 10  # connector fetch reports the failure-rate check needs before it judges
    connector_fail_ratio: float = 0.5  # the share of those that failed (a transient fault) that raises it
    connector_window_s: float = 600.0
    export_age_s: float = 120.0  # the worker's own limit (workers/connector_tools.EXPORT_MAX_AGE): older, and every tool is hidden
    knowledge_down: int = 3  # KNOWLEDGE_DOWN lines said inside latency_window_s, over all calls

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(agent_misses=env_setting("ALERT_AGENT_MISSES", "3", int, 1),
                   agent_join_s=env_setting("ALERT_AGENT_JOIN_SECONDS", "30", float, 1),
                   first_audio_s=env_setting("ALERT_FIRST_AUDIO_SECONDS", "8", float, 0.1),
                   latency_turns=env_setting("ALERT_LATENCY_TURNS", "5", int, 1),
                   latency_window_s=env_setting("ALERT_LATENCY_WINDOW_SECONDS", "600", float, 1),
                   queue_waiting=env_setting("ALERT_QUEUE_WAITING", "5", int, 1),
                   observer_quiet_s=env_setting("ALERT_OBSERVER_QUIET_SECONDS", "120", float, 1),
                   clear_s=env_setting("ALERT_CLEAR_SECONDS", "60", float, 0),
                   connector_reports=env_setting("ALERT_CONNECTOR_REPORTS", "10", int, 1),
                   connector_fail_ratio=env_setting("ALERT_CONNECTOR_FAIL_RATIO", "0.5", float, 0.01),
                   connector_window_s=env_setting("ALERT_CONNECTOR_WINDOW_SECONDS", "600", float, 1),
                   export_age_s=env_setting("ALERT_TOOLS_EXPORT_SECONDS", "120", float, 1),
                   knowledge_down=env_setting("ALERT_KNOWLEDGE_DOWN", "3", int, 1))


class AgentStarts:
    """Whether call starts get an agent. A streak of misses since the last start that did, and the live calls still
    waiting for their first agent. Fed by the create route (a dispatch that failed) and the room watcher (an agent seen,
    a call ended for want of one). Memory only: a restart starts clean."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self._lock = clock, threading.Lock()
        self.misses, self.reason = 0, None
        self._waiting: dict[str, float] = {}  # call id -> when the watcher first saw its room without an agent
        self._joined: set[str] = set()

    def dispatch_failed(self) -> None:
        self._miss("dispatch_failing")

    def no_agent(self, call_id: str) -> None:
        self._miss("agent_not_joining", call_id)

    def _miss(self, reason: str, call_id: str | None = None) -> None:
        with self._lock:
            self.misses, self.reason = self.misses + 1, reason
            self._waiting.pop(call_id, None)

    def seen(self, call_id: str, agent: bool) -> None:
        """One watcher look at a live call's room. The first agent in a call's room is a start that worked."""
        with self._lock:
            if call_id in self._joined:
                return
            if agent:
                self._joined.add(call_id)
                self._waiting.pop(call_id, None)
                self.misses, self.reason = 0, None
            else:
                self._waiting.setdefault(call_id, self.clock())

    def keep(self, live: Iterable[str]) -> None:
        """Forget calls that are no longer live (the watcher's list each tick)."""
        live = set(live)
        with self._lock:
            self._joined &= live
            self._waiting = {c: t for c, t in self._waiting.items() if c in live}

    def waiting(self, after_s: float) -> int:
        now = self.clock()
        with self._lock:
            return sum(1 for t in self._waiting.values() if now - t >= after_s)


@dataclass(frozen=True)
class Facts:
    agent_misses: int = 0  # the streak, plus live calls past agent_join_s without an agent
    agent_reason: str | None = None
    first_audio: tuple[float, ...] = ()  # recent turns' first-audio gaps, seconds
    queued: tuple[int, ...] = ()  # callers waiting per queue
    observer_behind: bool = False
    studio_refused: bool = False  # call-state refuses the newest studio bundle: the last good one serves (studiosnap)
    studio_dropped: bool = False  # a studio block, flow or line failed its own check and does not serve
    studio_shadowed: bool = False  # flows/ keeps a line id or number a studio line also has
    breakers_open: int = 0  # connector breakers open or half open
    connector_reports: int = 0  # connector fetch reports in connector_window_s, and how many were a transient fault
    connector_failed: int = 0
    export_age: float | None = None  # seconds since the console's tools export; None: TOOLS_EXPORT unset; inf: unreadable
    knowledge_down: int = 0  # KNOWLEDGE_DOWN lines said in latency_window_s


def agent_unavailable(f: Facts, s: Settings) -> str | None:
    """The incident check: job processes that never start look, from here, like call starts that get no agent."""
    return (f.agent_reason or "agent_not_joining") if f.agent_misses >= s.agent_misses else None


def slow_answers(f: Facts, s: Settings) -> str | None:
    if len(f.first_audio) < s.latency_turns:
        return None
    mid = sorted(f.first_audio)[len(f.first_audio) // 2]  # the median: one stuck turn is not a service problem
    return "slow_first_audio" if mid > s.first_audio_s else None


def queue_backlog(f: Facts, s: Settings) -> str | None:
    return "queue_backed_up" if any(n >= s.queue_waiting for n in f.queued) else None


def observer_quiet(f: Facts, s: Settings) -> str | None:
    return "observer_silent" if f.observer_behind else None


def studio_bundle(f: Facts, s: Settings) -> str | None:
    return "studio_bundle_refused" if f.studio_refused else None


def studio_dropped(f: Facts, s: Settings) -> str | None:
    return "studio_items_dropped" if f.studio_dropped else None


def studio_shadowed(f: Facts, s: Settings) -> str | None:
    return "studio_lines_shadowed" if f.studio_shadowed else None


def connector_breaker(f: Facts, s: Settings) -> str | None:
    return "connector_breaker_open" if f.breakers_open else None


def connector_failures(f: Facts, s: Settings) -> str | None:
    if f.connector_reports < s.connector_reports:
        return None
    return "connector_failing" if f.connector_failed / f.connector_reports >= s.connector_fail_ratio else None


def tools_export(f: Facts, s: Settings) -> str | None:
    return "tools_export_stale" if f.export_age is not None and f.export_age > s.export_age_s else None


def knowledge(f: Facts, s: Settings) -> str | None:
    """Knowledge search fails in the worker, which says KNOWLEDGE_DOWN: its transcript lines are the signal call-state holds."""
    return "knowledge_unavailable" if f.knowledge_down >= s.knowledge_down else None


CHECKS: dict[str, Callable[[Facts, Settings], str | None]] = {  # alert kind -> check; a new check is one entry
    "agent_unavailable": agent_unavailable,
    "slow_answers": slow_answers,
    "queue_backlog": queue_backlog,
    "observer_quiet": observer_quiet,
    "studio_bundle": studio_bundle,
    "studio_dropped": studio_dropped,
    "studio_shadowed": studio_shadowed,
    "connector_breaker": connector_breaker,
    "connector_failures": connector_failures,
    "tools_export": tools_export,
    "knowledge": knowledge,
}


def tools_export_age() -> float | None:
    """Seconds since the console wrote the tools export; None when TOOLS_EXPORT or the owner's connector file is unset (no
    connector tool to lose), inf when it cannot be read."""
    path = os.environ.get("TOOLS_EXPORT")
    if not path or not os.environ.get("CONSOLE_CONNECTORS_FILE"):
        return None
    try:
        with open(path) as fh:
            return max(0.0, time.time() - float(json.load(fh)["exported_at"]))
    except (OSError, ValueError, KeyError, TypeError):
        return float("inf")


def _epoch(at: str) -> float | None:
    try:
        return datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def facts(s: Settings, starts: AgentStarts, calls: list[dict], queued: Iterable[int], signals: Iterable[tuple], now: float,
          studio: dict | None = None, **tools) -> Facts:
    """One snapshot from what the monitor read already: call snapshots (live and recently ended), the waiting count per
    queue, the observer's newest signals (call_id, name, value, at), the wall clock, and the studio bundle as call-state
    adopted it (StudioSnapshot.adopted: its audit rows and log name the lines)."""
    from synapse.workers.lines import CHAT, KNOWLEDGE_DOWN  # lazy: the worker's line text, the only knowledge signal here
    down_texts = {KNOWLEDGE_DOWN, CHAT.KNOWLEDGE_DOWN}
    studio = studio or {}
    gaps, newest_caller, down = [], None, 0
    for c in calls:
        for line in c.get("transcript") or []:
            t = _epoch(line.get("at"))
            if t is None:
                continue
            gap = (line.get("timings") or {}).get("first_audio_s")
            if gap is not None and now - t <= s.latency_window_s:
                gaps.append(gap)
            if line.get("who") == "agent" and line.get("text") in down_texts and now - t <= s.latency_window_s:
                down += 1
            if line.get("who") == "caller" and c.get("state") != "ended":
                newest_caller = max(newest_caller or t, t)
    observed = [t for *_, at in signals if (t := _epoch(at)) is not None]
    behind = bool(observed) and newest_caller is not None and newest_caller - max(observed) > s.observer_quiet_s
    return Facts(agent_misses=starts.misses + starts.waiting(s.agent_join_s), agent_reason=starts.reason,
                 first_audio=tuple(gaps), queued=tuple(queued), observer_behind=behind,
                 studio_refused=bool(studio.get("refused")), studio_dropped=bool(studio.get("dropped")),
                 studio_shadowed=bool(studio.get("shadowed")), knowledge_down=down, **tools)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class _Open:
    raised_at: float
    detail: str
    quiet_since: float | None = None


@dataclass
class Tracker:
    """The open service alerts, keyed by kind. A kind's id is fixed when it is raised, so every reader and the console's
    raised/cleared diff see one alert per problem; a problem that comes back after it resolved is a new alert."""
    clear_s: float
    _open: dict[str, _Open] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def update(self, found: dict[str, str | None], now: float) -> list[dict]:
        with self._lock:
            for kind, detail in found.items():
                o = self._open.get(kind)
                if detail:
                    if o is None:
                        self._open[kind] = _Open(now, detail)
                    else:
                        o.detail, o.quiet_since = detail, None
                elif o is not None:
                    o.quiet_since = now if o.quiet_since is None else o.quiet_since
                    if now - o.quiet_since >= self.clear_s:
                        del self._open[kind]
            return [{"id": hashlib.sha256(f"service.{kind}.{o.raised_at}".encode()).hexdigest()[:32], "kind": kind,
                     "call_id": None, "caller_label": None, "line": None, "detail_code": o.detail,
                     "raised_at": _iso(o.raised_at), "waited_seconds": None}
                    for kind, o in sorted(self._open.items(), key=lambda kv: kv[1].raised_at, reverse=True)]


@dataclass
class ServiceAlerts:
    settings: Settings
    starts: AgentStarts
    tracker: Tracker
    studio: Callable[[], dict] = dict  # StudioSnapshot.adopted, set once call-state has its snapshot
    breakers: Callable[[], dict] = dict  # Breaker.states: {key: state}
    connector_reports: Callable[[float], tuple[int, int]] = lambda window: (0, 0)  # Breaker.recent: (reports, failed)
    export_age: Callable[[], float | None] = lambda: None  # tools_export_age, set where TOOLS_EXPORT applies

    @classmethod
    def create(cls, settings: Settings, clock: Callable[[], float] = time.monotonic) -> "ServiceAlerts":
        return cls(settings, AgentStarts(clock), Tracker(settings.clear_s))

    def alerts(self, calls: list[dict], queued: Iterable[int], signals: Iterable[tuple], now: float) -> list[dict]:
        n, failed = self.connector_reports(self.settings.connector_window_s)
        f = facts(self.settings, self.starts, calls, queued, signals, now, self.studio(),
                  breakers_open=sum(v != "closed" for v in self.breakers().values()), connector_reports=n, connector_failed=failed,
                  export_age=self.export_age())
        return self.tracker.update({kind: check(f, self.settings) for kind, check in CHECKS.items()}, now)

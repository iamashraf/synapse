"""The durable usage ledger (risk-containment T5): atomic reserve and settle across processes, stale expiry, retention, the
event sink and LIVE behaviour."""
import dataclasses
import subprocess
import sys

import pytest

from synapse import usage
from synapse.evals.client import BudgetExceeded
from synapse.usage_store import KEEP_DAYS, STALE_S, Ledger, StoreUnreadable, UsageStore, _iso


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path, clock):
    s = UsageStore(str(tmp_path / "u.db"), clock)
    s.ensure_budgets({"cap": (100, "lifetime"), "day": (100, "day")})
    return s


def event(**kw):
    base = dict(role="builder", entry="e", model="claude-haiku-5-5", kind="anthropic-key", input=10, cache_read=0, cache_write=0, output=5)
    return usage.event_of(**{**base, **kw})


def test_reserve_refuses_past_the_cap_and_holds_nothing_when_one_key_fails(store):
    store.reserve(["cap"], 60)
    with pytest.raises(BudgetExceeded):
        store.reserve(["day", "cap"], 60)  # day fits, cap does not: neither is held
    assert store.status(["day", "cap"]) == {"day": (0, 0, 100), "cap": (0, 60, 100)}


def test_settle_moves_the_hold_to_spent_at_the_real_cost_and_release_frees_it(store):
    a, b = store.reserve(["cap"], 60), store.reserve(["cap"], 30)
    store.settle(a, 25)
    store.release(b)
    assert store.status(["cap"]) == {"cap": (25, 0, 100)}
    store.settle(a, 99)  # a second settle of the same hold is a no-op
    assert store.status(["cap"]) == {"cap": (25, 0, 100)}


def test_an_unconfigured_budget_is_refused(store):
    with pytest.raises(BudgetExceeded):
        store.reserve(["nope"], 1)


def test_not_enforced_reserves_past_the_cap(store):
    store.reserve(["cap"], 500, enforce=False)
    assert store.status(["cap"])["cap"][1] == 500


def test_a_stale_reservation_settles_at_its_estimate(store, clock):
    store.reserve(["cap"], 70)
    clock.t += STALE_S + 1
    with pytest.raises(BudgetExceeded):
        store.reserve(["cap"], 40)  # the crashed request counts: 70 spent, 40 more does not fit
    assert store.status(["cap"]) == {"cap": (70, 0, 100)}


def test_a_day_budget_starts_again_on_a_new_utc_day(store, clock):
    store.charge(["day", "cap"], 90)
    clock.t += 86400
    assert store.status(["day", "cap"]) == {"day": (0, 0, 100), "cap": (90, 0, 100)}


def test_a_changed_cap_is_kept_and_logged_as_a_budget_change(store):
    store.ensure_budgets({"cap": (300, "lifetime")})
    assert store.status(["cap"])["cap"][2] == 300
    rows = store._db().execute("SELECT key, old_micro, new_micro FROM budget_changes WHERE key = 'cap'").fetchall()
    assert rows == [("cap", None, 100), ("cap", 100, 300)]


def test_events_are_kept_and_old_ones_pruned(store, clock):
    old = dataclasses.replace(event(), at=_iso(clock() - (KEEP_DAYS + 1) * 86400))
    store.add_event(old)
    store.add_event(event(role="summariser"))
    clock.t += 3601
    store.add_event(event(role="observer"))
    roles = [r for (r,) in store._db().execute("SELECT role FROM usage_events ORDER BY id")]
    assert roles == ["summariser", "observer"]


def test_eight_processes_never_pass_the_cap(tmp_path):
    db = tmp_path / "race.db"
    UsageStore(str(db)).ensure_budgets({"cap": (5, "lifetime")})
    code = ("import sys; from synapse.usage_store import UsageStore; from synapse.evals.client import BudgetExceeded\n"
            "s = UsageStore(sys.argv[1]); n = 0\n"
            "for _ in range(4):\n"
            "    try: s.reserve(['cap'], 1); n += 1\n"
            "    except BudgetExceeded: pass\n"
            "print(n)")
    procs = [subprocess.Popen([sys.executable, "-c", code, str(db)], stdout=subprocess.PIPE, text=True) for _ in range(8)]
    won = sum(int(p.communicate()[0]) for p in procs)
    assert won == 5
    assert UsageStore(str(db)).status(["cap"]) == {"cap": (0, 5, 5)}


class Bud:
    def __init__(self, mode=None, cap_usd=1.0, period="lifetime"):
        self.mode, self.cap_usd, self.period = mode, cap_usd, period

    def matches(self, mode, role, cloud):
        return self.mode in (None, mode)


def r_(role="builder"):
    from types import SimpleNamespace
    return SimpleNamespace(role=role, model="claude-haiku-5-5", data_leaves_machine=True)


def test_a_sandbox_request_is_refused_when_the_ledger_is_unreadable(tmp_path):
    bad = tmp_path / "notadb"
    bad.write_text("this is not a database" * 100)
    led = Ledger(str(bad), {"dev": Bud("sandbox")}, "on")
    with pytest.raises(StoreUnreadable):
        led.gate(r_(), {"max_tokens": 10})
    with pytest.raises(StoreUnreadable):
        Ledger(None, {"dev": Bud("sandbox")}, "on").gate(r_(), {"max_tokens": 10})


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "control"))


def test_a_live_request_holds_nothing_and_is_refused_once_its_budget_is_spent(tmp_path, live):
    led = Ledger(str(tmp_path / "l.db"), {"obs": Bud("live", 0.0001)}, "on")
    assert (g := led.gate(r_("observer"), {"max_tokens": 10, "messages": []})) is not None and g.rid is None
    g.settle(500)  # 500 micro-dollars: past the cap of 100
    led.flush()
    led.refresh_live()
    with pytest.raises(BudgetExceeded):
        led.gate(r_("observer"), {"max_tokens": 10})


def test_a_live_request_with_no_ledger_is_refused_when_a_budget_covers_it(live):
    with pytest.raises(StoreUnreadable):
        Ledger(None, {"obs": Bud("live")}, "on").gate(r_("observer"), {"max_tokens": 10})


def test_a_full_queue_drops_and_counts_and_never_blocks(tmp_path, monkeypatch):
    import synapse.usage_store as us
    monkeypatch.setattr(us, "QUEUE_MAX", 1)
    led = Ledger(str(tmp_path / "l.db"), {}, "on")
    led._q, led._pid = us.queue.Queue(1), us.os.getpid()  # a queue nothing drains
    led.enqueue(("event", event()))
    led.enqueue(("event", event()))
    assert led._dropped == 1


def test_the_emit_sink_keeps_every_event_in_sandbox_and_live(tmp_path, monkeypatch):
    import synapse.usage_store as us
    led = Ledger(str(tmp_path / "l.db"), {}, "off")
    us.set_ledger(led)
    usage.emit(event(role="memory.extract"))
    monkeypatch.setattr(usage, "_PROCESS", usage.UsageScope(usage.ExecMode.LIVE, "agent"))
    usage.emit(event(role="voice"))
    led.flush()
    rows = led.store()._db().execute("SELECT role, mode FROM usage_events ORDER BY id").fetchall()
    assert sorted(rows) == [("memory.extract", "sandbox"), ("voice", "live")]


def test_a_voice_event_is_charged_to_a_matching_budget_after_the_fact(tmp_path):
    led = Ledger(str(tmp_path / "l.db"), {"dev": Bud("sandbox")}, "on")
    led.record(event(kind="livekit", input=1_000_000, output=0))
    assert led.store().status(["dev"])["dev"][0] == 100_000  # claude-haiku-5-5: $0.10 per million input tokens

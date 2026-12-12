"""The observer service: one consumer per observer on the same feed, coverage per line, the reviewer after the call, the
persisted per-day spend cap (fail closed), and the compose wiring."""
import asyncio
import json
import time
from types import SimpleNamespace

import yaml

from synapse.control.engine import Engine, TurnJob
from synapse.control.service import CappedModel, Coverage, ObserverService, jobs_from_events
from synapse.control.spend import DaySpend
from tests.fake_claude import AsyncFakeSDK, Delay, tool_reply

PROMPTS = {n: f"{n} prompt" for n in ("sentiment", "guardrail", "quality", "supervisor", "reviewer")}
SECRET = "my pin is 4821 sk-ant-api03-SECRET9SECRET"  # a real key shape: the masker wants a digit in it
CID = "a" * 32
TRACER = __import__("opentelemetry.trace", fromlist=["x"]).get_tracer("t")


class RoutedSDK(AsyncFakeSDK):
    def __init__(self, **by_tool):
        super().__init__([])
        self.by_tool = by_tool

    def _next(self, kw):
        self.calls.append(kw)
        return self.by_tool[kw["tool_choice"]["name"]]


def job(turn=1, text="hello", agent_text="", call=CID):
    return TurnJob(call, turn, text, "", agent_text, [], "", not text, {})


class CS:
    def __init__(self):
        self.signals, self.other, self.coverage, self.reviews, self.decided = [], [], [], [], []
        self.proposed, self.accept = [], True

    async def post_signal(self, call_id, turn, name, value, reason, **kw):
        if name == "supervisor":
            self.decided.append((turn, value, reason, kw.get("by"), kw.get("code"), kw.get("sent")))
            return None
        self.signals.append((name, value, reason))
        return len(self.signals)

    async def post_intervention(self, call_id, iv, *a):
        self.other.append("iv")
        self.proposed.append(iv.kind)
        return self.accept

    async def post_verdict(self, *a):
        self.other.append("verdict")

    async def post_coverage(self, call_id, items):
        self.coverage += [(call_id, i["observer"], i["turn"], i["status"]) for i in items]
        return True

    async def review_input(self, call_id):
        return {"lines": [{"who": "caller", "seq": 1, "text": "hello"}], "decisions": [], "decisions_state": "ok"}

    async def post_review(self, call_id, body):
        self.reviews.append((call_id, body["status"]))
        return True


def sent(label="angry"):
    return tool_reply("SentimentOut", {"label": label, "reason": SECRET}, inp=100, out=10)


def spend(tmp_path, cap=2.0, applies=True):
    return DaySpend(str(tmp_path / "spend.json"), cap, applies)


def build(tmp_path, sdk, cs=None, cap=2.0, applies=True, guard=False):
    cs = cs or CS()
    m = CappedModel(sdk, PROMPTS, spend=spend(tmp_path, cap, applies))
    return Engine(m, cs, TRACER, PROMPTS, guard=guard), cs


async def run_for(svc, seconds):
    stop = asyncio.Event()
    t = asyncio.create_task(svc.run(stop))
    await asyncio.sleep(seconds)
    stop.set()
    await svc.coverage.flush() if svc.coverage else None
    await t


def test_signal_keeps_the_masked_reason_and_nothing_else_is_written(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent()]))
    asyncio.run(eng.handle(job()))
    [(name, value, reason)] = cs.signals
    assert (name, value) == ("sentiment", "angry") and reason
    assert cs.other == [] and [d[1] for d in cs.decided] == ["coach"]
    for secret in ("4821", "sk-ant-", "SECRET9SECRET"):
        assert secret not in reason


def test_a_slow_observer_never_delays_another(tmp_path):
    """Quality takes 1 s per line; sentiment on three caller lines still finishes at once, in its own lane."""
    sdk = RoutedSDK(SentimentOut=sent("calm"), QualityOut=Delay(1.0, tool_reply(
        "QualityOut", {"on_policy": True, "grounded": True, "progressed": True, "reason": "r"})))
    eng, cs = build(tmp_path, sdk)
    svc = ObserverService(eng, coverage=Coverage(cs))

    async def go():
        for t in (1, 3, 5):
            svc.submit(job(t))
        for t in (2, 4, 6):
            svc.submit(job(t, text="", agent_text="answer"))
        stop = asyncio.Event()
        task = asyncio.create_task(svc.run(stop))
        t0 = time.monotonic()
        while len([s for s in cs.signals if s[0] == "sentiment"]) < 3 and time.monotonic() - t0 < 2:
            await asyncio.sleep(0.01)
        took = time.monotonic() - t0
        stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return took
    assert asyncio.run(go()) < 0.5


def test_a_failing_observer_leaves_the_others_running_and_each_reports_coverage(tmp_path):
    from tests.fake_claude import api_error
    sdk = RoutedSDK(SentimentOut=sent("calm"), GuardOut=api_error())
    eng, cs = build(tmp_path, sdk, guard=True)
    svc = ObserverService(eng, coverage=Coverage(cs))
    svc.submit(job(1))
    asyncio.run(run_for(svc, 0.3))
    assert sorted(cs.coverage) == [(CID, "guard", 1, "error"), (CID, "sentiment", 1, "ok")]
    assert ("sentiment", "calm") in [s[:2] for s in cs.signals]


def test_guard_switched_off_reports_off_for_each_caller_line(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent()]), guard=False)
    svc = ObserverService(eng, coverage=Coverage(cs))
    svc.submit(job(1))
    asyncio.run(run_for(svc, 0.2))
    assert (CID, "guard", 1, "off") in cs.coverage


def test_a_full_queue_drops_the_oldest_and_reports_that_line_as_dropped(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent()]))
    cov = Coverage(cs)
    svc = ObserverService(eng, maxlen=2, coverage=cov)
    for t in (1, 2, 3):
        svc.submit(job(t))
    lane = svc.lanes["sentiment"]
    assert [j.turn for j in lane.q] == [2, 3] and lane.done["dropped"] == 1
    asyncio.run(cov.flush())
    assert (CID, "sentiment", 1, "dropped") in cs.coverage


def test_spend_cap_refuses_without_a_model_call_and_reports_it(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent()]), cap=0.0)
    assert asyncio.run(eng.handle(job())) == {"sentiment": "spend_cap"}
    assert cs.signals == []


def test_the_cap_survives_a_restart_and_resets_the_next_day(tmp_path):
    day = ["2026-12-06"]
    s = DaySpend(str(tmp_path / "spend.json"), 0.00002, today=lambda: day[0])
    asyncio.run(s.book("claude-haiku-5-5", SimpleNamespace(input_tokens=100, output_tokens=20, cache_read_tokens=0, cache_creation_tokens=0)))
    assert s.refusal() == "spend_cap"
    again = DaySpend(str(tmp_path / "spend.json"), 0.00002, today=lambda: day[0])
    assert again.refusal() == "spend_cap" and json.loads((tmp_path / "spend.json").read_text())["day"] == "2026-12-06"
    day[0] = "2026-12-07"
    assert again.refusal() is None


def test_an_unreadable_spend_file_stops_every_model_call(tmp_path):
    (tmp_path / "spend.json").write_text("{not json")
    eng, cs = build(tmp_path, AsyncFakeSDK([sent()]))
    assert asyncio.run(eng.handle(job())) == {"sentiment": "cap_unreadable"}
    assert DaySpend(None, 2.0).refusal() == "cap_unreadable"


def test_an_unpriced_model_reaches_the_cap(tmp_path):
    s = spend(tmp_path)
    asyncio.run(s.book("unknown-model", SimpleNamespace(input_tokens=1, output_tokens=1, cache_read_tokens=0, cache_creation_tokens=0)))
    assert s.refusal() == "spend_cap"


def test_under_the_local_profile_the_cap_is_not_applied_and_no_file_is_touched(tmp_path):
    (tmp_path / "spend.json").write_text("{not json")
    s = DaySpend(str(tmp_path / "spend.json"), 0.0, applies=False)
    asyncio.run(s.book("llama3.1:8b", SimpleNamespace(input_tokens=10, output_tokens=1, cache_read_tokens=0, cache_creation_tokens=0)))
    assert s.refusal() is None and (tmp_path / "spend.json").read_text() == "{not json"


def test_only_final_masked_lines_become_jobs_and_no_agent_is_guessed():
    ev = [{"id": "c", "kind": "call.transcript", "data": {"who": "caller", "text": "hi", "seq": 1, "final": True}},
          {"id": "c", "kind": "call.transcript", "data": {"who": "caller", "text": "h", "seq": 2, "final": False}},
          {"id": "c", "kind": "call.step", "data": {}}]
    assert [(j.caller_text, j.agent) for j in jobs_from_events(ev)] == [("hi", "")]


class Feed:
    def __init__(self, items, gap=False):
        self.items, self.sent, self.gap = items, False, gap

    async def get(self, path, params=None):
        body = {"items": [] if self.sent else self.items, "next": 1, "gap": self.gap and not self.sent}
        self.sent = True
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)


def run_poll(eng, items, gap=False):
    from synapse.control.service import poll
    svc = ObserverService(eng, coverage=Coverage(eng.cs), drain_wait_s=2)

    async def go():
        stop = asyncio.Event()
        t = asyncio.gather(poll(svc, Feed(items, gap), stop, every=0.01), svc.run(stop))
        await asyncio.sleep(0.4)
        stop.set()
        await t
    asyncio.run(go())
    return svc


LINE = {"id": CID, "kind": "call.transcript", "data": {"who": "caller", "text": "hello", "seq": 1, "final": True}}
ENDED = {"id": CID, "kind": "call.ended", "data": {"reason": "hangup"}}


def test_call_end_waits_for_the_line_observers_then_reviews_then_logs_the_cost_once(tmp_path, caplog):
    import logging
    sdk = RoutedSDK(SentimentOut=Delay(0.1, sent()), ReviewOut=tool_reply("ReviewOut", {
        "summary": "s", "asked": "", "done": False, "declined_ok": False, "confirmed": False, "fault": ""}))
    eng, cs = build(tmp_path, sdk)
    with caplog.at_level(logging.INFO, "synapse.control.engine"):
        run_poll(eng, [LINE, ENDED])
    assert cs.signals and cs.reviews == [(CID, "ok")] and CID not in eng._ledgers
    [line] = [r.getMessage() for r in caplog.records if "usage_summary" in r.getMessage()]
    assert set(json.loads(line)["agents"]) == {"observer", "reviewer"}


def test_call_ended_for_an_unseen_call_is_harmless(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([]))
    run_poll(eng, [ENDED])
    assert not eng._ledgers


def test_a_feed_gap_is_logged(tmp_path, caplog):
    eng, *_ = build(tmp_path, AsyncFakeSDK([sent()]))
    run_poll(eng, [LINE], gap=True)
    assert "feed gap" in caplog.text


def test_feed_client_sends_the_staff_token_header_the_feed_checks():
    from synapse.control.service import feed_client
    c = feed_client("http://callstate:8800", "tok" * 12)
    assert c.headers["X-Staff-Token"] == "tok" * 12 and "authorization" not in c.headers


def test_the_feed_long_polls_and_the_client_outlasts_the_wait():
    from synapse.control.service import FEED_WAIT_S, feed_client, poll
    seen = []

    class Rec(Feed):
        async def get(self, path, params=None):
            seen.append(params)
            return await super().get(path, params)

    async def go():
        stop = asyncio.Event()
        svc = ObserverService(None, coverage=None)
        t = asyncio.create_task(poll(svc, Rec([]), stop, every=0.01))
        await asyncio.sleep(0.1)
        stop.set()
        await t
    asyncio.run(go())
    assert seen[0] == {} and seen[1] == {"after": 1, "wait": FEED_WAIT_S}  # the first read only learns the cursor
    assert feed_client("http://callstate:8800", "t" * 36).timeout.read > FEED_WAIT_S


def test_the_observer_starts_with_the_stack_and_keeps_its_spend_on_a_volume():
    svc = yaml.safe_load(open("deploy/compose.yaml"))["services"]["observer"]
    assert "profiles" not in svc
    env = svc["environment"]
    assert env["OBSERVER_SPEND_FILE"].startswith("/var/lib/observer/") and env["OBSERVER_INTERVENTIONS"].endswith(":-}")  # empty by default: score only
    assert any(v.startswith("observer-state:/var/lib/observer") for v in svc["volumes"])


TRACE = "c" * 32


def test_a_feed_line_carries_its_calls_trace_so_observer_spans_join_it():
    from opentelemetry import trace as ot
    from opentelemetry.propagate import extract
    line = {**LINE, "trace_id": TRACE}
    [j] = jobs_from_events([line])
    ctx = ot.get_current_span(extract(j.carrier)).get_span_context()
    assert f"{ctx.trace_id:032x}" == TRACE and ctx.span_id
    for bad in (None, "", "0" * 32, "x" * 32, "c" * 31):
        assert jobs_from_events([{**LINE, "trace_id": bad}])[0].carrier == {}


def test_the_reviewer_gets_the_ended_calls_trace(tmp_path):
    eng, _ = build(tmp_path, AsyncFakeSDK([]))
    seen = []

    async def review(call_id, carrier=None):
        seen.append((call_id, (carrier or {}).get("traceparent", "")))
        return "ok"
    eng.review = review
    run_poll(eng, [{**ENDED, "trace_id": TRACE}])
    assert [(c, tp.split("-")[1]) for c, tp in seen] == [(CID, TRACE)]


def test_the_observer_sends_its_spans_to_langfuse_like_the_other_traced_services():
    base = yaml.safe_load(open("deploy/compose.yaml"))["services"]
    obs, cs = base["observer"], base["callstate"]
    for k in ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY_FILE"):
        assert obs["environment"][k] == cs["environment"][k]
    assert "langfuse_secret_key" in obs["secrets"]
    mtls = yaml.safe_load(open("deploy/compose.mtls.yaml"))["services"]
    assert mtls["observer"]["environment"]["LANGFUSE_HOST"] == mtls["agent"]["environment"]["LANGFUSE_HOST"]
    allow = mtls["langfuse-tls"]["command"][-1].rsplit(":", 1)[1].split(",")
    assert "observer" in allow


def test_the_demo_stack_turns_on_coach_and_flag_for_both_sides_never_lock():
    demo = yaml.safe_load(open("deploy/compose.demo.yaml"))["services"]
    for s in ("callstate", "observer"):
        assert demo[s]["environment"]["OBSERVER_INTERVENTIONS"] == "${OBSERVER_INTERVENTIONS:-coach,flag}"


def guarded(risk="medium"):
    return tool_reply("GuardOut", {"risk": risk, "reason": "r"})


def test_every_judged_caller_line_gets_a_supervisor_row_none_included(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent("calm"), sent("angry")]))
    asyncio.run(eng.handle(job(1)))
    asyncio.run(eng.handle(job(2)))
    assert cs.decided == [(1, "none", "no rule fired", "rules", None, None),
                          (2, "coach", "angry caller", "rules", "calm_and_brief", False)]  # score-only: not sent
    assert cs.other == []


def test_a_listed_intervention_is_marked_sent(tmp_path):
    eng, cs = build(tmp_path, AsyncFakeSDK([sent("angry")]))
    eng.kinds = frozenset({"coach"})
    asyncio.run(eng.handle(job()))
    assert cs.decided == [(1, "coach", "angry caller", "rules", "calm_and_brief", True)] and cs.other == ["iv"]


def test_the_guard_posts_a_supervisor_row_only_when_there_was_a_decision_to_make(tmp_path):
    sdk = RoutedSDK(SentimentOut=sent("calm"), GuardOut=guarded("low"),
                    SupervisorOut=tool_reply("SupervisorOut", {"action": "none", "reason": f"an odd line, {SECRET}"}))
    eng, cs = build(tmp_path, sdk, guard=True)
    eng.kinds = frozenset({"lock"})
    asyncio.run(eng.observe("guard", job(1)))
    assert cs.decided == []
    sdk.by_tool["GuardOut"] = guarded("medium")
    asyncio.run(eng.observe("guard", job(2)))
    [(turn, value, reason, by, code, was_sent)] = cs.decided
    assert (turn, value, by, code, was_sent) == (2, "none", "model", None, None)
    assert reason.startswith("an odd line") and "4821" not in reason and "SECRET9" not in reason
    sdk.by_tool["GuardOut"] = guarded("high")
    asyncio.run(eng.observe("guard", job(3)))
    asyncio.run(eng.observe("guard", job(4)))  # already locked: a risky turn, nothing more to decide
    assert cs.decided[1:] == [(3, "lock", "high injection risk", "rules", None, True), (4, "none", "already locked", "rules", None, None)]


def test_a_refused_lock_is_not_marked_locked_but_flagged_and_proposed_again(tmp_path):
    eng, cs = build(tmp_path, RoutedSDK(GuardOut=guarded("high")), guard=True)
    eng.kinds, cs.accept = frozenset({"lock", "flag"}), False  # call-state answers 409 (stale evidence, no person to ask)
    asyncio.run(eng.observe("guard", job(1)))
    asyncio.run(eng.observe("guard", job(2)))
    assert cs.proposed == ["lock", "flag", "lock", "flag"]  # a failed lock never counts as locked, and a person is told
    cs.accept = True
    asyncio.run(eng.observe("guard", job(3)))
    asyncio.run(eng.observe("guard", job(4)))
    assert cs.proposed[4:] == ["lock"]  # accepted once: locked, nothing more to send


def test_quality_does_not_judge_the_opening_line_before_the_caller_spoke(tmp_path):
    sdk = RoutedSDK(QualityOut=tool_reply("QualityOut", {"on_policy": False, "grounded": False, "progressed": False, "reason": "r"}))
    eng, cs = build(tmp_path, sdk)
    svc = ObserverService(eng, coverage=Coverage(cs))
    svc.submit(job(0, text="", agent_text="Welcome, how can I help?"))
    assert not svc.lanes["quality"].q  # nothing queued for the greeting
    svc.submit(job(1, text="hello"))
    svc.submit(job(2, text="", agent_text="Sure."))
    assert len(svc.lanes["quality"].q) == 1


def quality(grounded):
    return tool_reply("QualityOut", {"on_policy": True, "grounded": grounded, "progressed": True, "reason": "r"})


def test_a_line_code_speaks_is_not_judged_by_quality(tmp_path):
    from synapse.workers.lines import GOODBYE, LAPSE, STILL_THERE
    eng, cs = build(tmp_path, RoutedSDK(QualityOut=quality(False)))
    svc = ObserverService(eng, coverage=Coverage(cs))
    svc.submit(job(1))
    for t, line in enumerate((STILL_THERE, LAPSE, GOODBYE), 2):
        svc.submit(job(t, text="", agent_text=line))
    svc.submit(job(9, text="", agent_text="Your fee is five pounds."))
    assert svc.lanes["quality"].pending[CID] == 1


def test_an_ungrounded_reply_over_withheld_results_is_unverifiable_not_weak(tmp_path):
    for results, grounded, want in ((["check_balance: withheld"], False, "unverifiable"), (["check_balance: withheld"], True, "ok"),
                                    (["search_knowledge: open 9 to 5"], False, "weak"), ([], False, "weak"),
                                    (["check_balance: withheld", "search_knowledge: open 9 to 5"], False, "weak")):
        eng, cs = build(tmp_path, RoutedSDK(QualityOut=quality(grounded)))
        j = TurnJob(CID, 2, "", "", "Your balance is up.", results, "", True, {})
        asyncio.run(eng.observe("quality", j))
        assert [v for n, v, _ in cs.signals if n == "quality"] == [want], results


def test_the_quality_judge_sees_a_public_value_as_given_and_a_personal_one_withheld():
    from synapse.control.observers import run_quality
    from synapse.control.service import jobs_from_events
    event = {"id": CID, "kind": "call.transcript", "data": {"who": "agent", "seq": 3, "text": "The rate is one point oh eight five.", "final": True, "tools": [
        {"name": "fx_rate", "result": '{"currency":"EUR","rate":"1.0850"}', "public": ["EUR", "1.0850"]},
        {"name": "check_balance", "result": "withheld"}]}}
    (job,) = jobs_from_events([event])
    seen = []

    class Model:
        async def ask(self, name, system, user, schema, timeout):
            seen.append(user)

        def system(self, name):
            return ""

    asyncio.run(run_quality(Model(), job.agent_text, job.untrusted, 1.0, job.public))
    assert '"rate":"1.0850"' in seen[0] and "check_balance: withheld" in seen[0]
    asyncio.run(run_quality(Model(), job.agent_text, job.untrusted, 1.0))  # no declared-public list: masked as before
    assert '"rate":"[number withheld]"' in seen[1]


def test_warm_calls_each_observer_entry_once_and_never_raises(caplog):
    from synapse.control.__main__ import warm

    class Sdk:
        def __init__(self, entry, fail=False):
            self.resolved, self.fail, self.calls = SimpleNamespace(entry_name=entry), fail, []
            self.messages = self

        async def create(self, **kw):
            self.calls.append(kw)
            if self.fail:
                raise ConnectionError("down")

    t2, t3 = Sdk("ollama-t2"), Sdk("ollama-t3", fail=True)
    models = {"guard": SimpleNamespace(_sdk=t2), "sentiment": SimpleNamespace(_sdk=t2), "reviewer": SimpleNamespace(_sdk=t3),
              "quality": None}
    asyncio.run(warm(models))
    assert [c["max_tokens"] for c in t2.calls] == [1] and len(t3.calls) == 1
    assert "not warmed: entry=ollama-t3 ConnectionError" in caplog.text


def test_one_bad_feed_event_does_not_drop_the_events_behind_it():
    import asyncio
    import httpx
    from synapse.control import service as svc_mod
    good = {"id": "c1", "kind": "call.transcript", "data": {"who": "caller", "text": "hello", "seq": 1}}
    body = {"next": 2, "items": [{"id": "c0", "kind": "call.transcript", "data": "not a dict"}, good]}
    got, stop = [], asyncio.Event()

    class Svc:
        def submit(self, job):
            got.append(job.call_id)
            stop.set()

        def submit_end(self, *a):
            pass

    async def go():
        http = httpx.AsyncClient(base_url="http://cs", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
        await svc_mod.poll(Svc(), http, stop, every=0.01)
    asyncio.run(go())
    assert got == ["c1"]

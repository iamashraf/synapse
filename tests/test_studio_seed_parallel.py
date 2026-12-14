"""The phased reseed: queue every agent eval, wait on all together, then flows and bindings. A fake studio worker stands in for
the model; nothing reaches a network."""
import copy
import threading
from datetime import timedelta
from types import SimpleNamespace

import pytest

from synapse.evals.client import ClaudeClient
from synapse.studio import agent_eval, seed
from synapse.studio.assistant.__main__ import run_evals
from synapse.studio.assistant.limits import eval_workers
from synapse.studio.load_agent import seed_activeset
from synapse.studio.ops import Refused
from test_agent_eval import Fake
from test_studio_seed import audited, studio  # noqa: F401
from test_studio_seed_handoff import WORKER
from test_studio_seed_overlay import BINDING, FLOW, GUARD, TOOL, agent_body

FLOW2 = {**FLOW, "flow": "ov_flow_b",
         "steps": {**FLOW["steps"], "help": {**FLOW["steps"]["help"], "agent": "ov_agent_b"}}}


def bodies() -> dict:
    a2 = {**agent_body(), "name": "ov_agent_b", "title": "Second",
          "routing": {**agent_body()["routing"], "menu": "second desk", "intents_yes": ["order a chequebook", "chequebook delivery", "new cheque book", "cheque book status", "lost cheque book"], "intents_no": ["lost my card", "mortgage rates", "check my balance"]}}
    return {"tool": {"ov_profile": TOOL}, "guardrail": {"ov_guard": GUARD}, "agent": {"ov_agent": agent_body(), "ov_agent_b": a2},
            "flow": {"ov_flow": FLOW, "ov_flow_b": FLOW2},
            "binding": {"ov_line": BINDING, "ov_line_b": {**BINDING, "line": "ov_line_b", "flow": "ov_flow_b"}}}


def drain(studio, bad=(), error=()):
    """The assistant: claim every waiting eval; `bad` agents fail a scenario, `error` agents break the run."""
    while job := studio.claim_eval(subject=WORKER):
        ids = [s["id"] for s in job["record"]["definition"]["scenarios"]]
        if job["name"] in error:
            studio.finish_eval(job["name"], job["version"], None, subject=WORKER)
        else:
            studio.finish_eval(job["name"], job["version"], {i: [job["name"] not in bad] * 3 for i in ids}, subject=WORKER)


def waiter(studio, **kw):
    def wait(s, name, version):
        drain(s, **kw)
        return seed.wait_gate(s, name, version, sleep=lambda _: None)
    return wait


def activated(studio):
    return [ref.split("@")[0] for a, ref in audited(studio) if a == "studio.activate"]


def test_dependencies_go_live_in_order_and_every_gate_is_queued_before_the_first_wait(studio):
    studio.agent_eval = True
    seen = []

    def wait(s, name, version):
        if not seen:  # first wait: both agents are queued, none is live yet
            seen.append([s.store.get_gate("agent", n, "v001").status for n in ("ov_agent", "ov_agent_b")])
            assert not [k for k in activated(s) if k.startswith("block:ov_agent")]
        return waiter(s)(s, name, version)

    out = seed.seed_batch(studio, bodies(), wait=wait)
    assert seen == [["queued", "queued"]] and set(out.values()) == {"v001"}
    live = activated(studio)
    assert live[:2] == ["block:ov_profile", "block:ov_guard"]
    assert set(live[2:4]) == {"block:ov_agent", "block:ov_agent_b"} and set(live[4:6]) == {"flow:ov_flow", "flow:ov_flow_b"}
    assert set(live[6:]) == {"binding:ov_line", "binding:ov_line_b"}


def test_a_failed_agent_leaves_the_rest_live_and_a_rerun_resumes_without_duplicates(studio):
    studio.agent_eval = True
    with pytest.raises(RuntimeError) as e:
        seed.seed_batch(studio, bodies(), wait=waiter(studio, bad={"ov_agent_b"}))
    msg = str(e.value)
    assert "ov_agent_b: seed ov_agent_b: the gate failed" in msg and "flow/ov_flow_b: skipped" in msg and "binding/ov_line_b: skipped" in msg
    assert studio.store.active_version("agent", "ov_agent") and studio.store.active_version("binding", "ov_line")
    assert studio.store.active_version("agent", "ov_agent_b") is None and studio.store.active_version("flow", "ov_flow_b") is None
    mine = lambda: [(a, r) for a, r in audited(studio) if (r or "").startswith(("block:ov_agent@", "block:ov_profile", "flow:ov_flow@"))]
    before = mine()
    out = seed.seed_batch(studio, bodies(), wait=waiter(studio))
    assert out["ov_agent"] is None and out["ov_agent_b"] == "v001" and out["binding/ov_line_b"] == "v001"
    assert mine() == before  # nothing the first run made live was redone
    assert [v.version for v in studio.store.list_versions("agent", "ov_agent_b", after=None, limit=10).items] == ["v001"]


def test_an_errored_eval_is_queued_once_more_and_never_counts_as_a_failed_scenario(studio):
    studio.agent_eval = True
    runs = []

    def wait(s, name, version):
        runs.append(name)
        drain(s, error={"ov_agent_b"} if len(runs) == 1 else ())  # the first drain breaks agent b's run
        return seed.wait_gate(s, name, version, sleep=lambda _: None)

    out = seed.seed_batch(studio, bodies(), wait=wait)
    assert out["ov_agent_b"] == "v001" and runs.count("ov_agent_b") == 2


def test_one_worker_keeps_the_serial_order(studio):
    studio.agent_eval = True
    drafted = []

    def wait(s, name, version):  # serial: the second agent is not drafted while the first waits
        drafted.append((name, s.store.latest_version("agent", "ov_agent_b") is not None))
        return waiter(s)(s, name, version)

    seed.seed_batch(studio, bodies(), wait=wait, workers=1)
    assert drafted[0] == ("ov_agent", False)


def test_the_pool_runs_n_at_once_and_never_more():
    n, live, peak, entered = 3, 0, 0, 0
    lock, barrier, stop = threading.Lock(), threading.Barrier(3, timeout=5), threading.Event()

    def work():
        nonlocal live, peak, entered
        with lock:
            if entered == n:  # each thread takes one job, then the queue is empty
                return False
            entered += 1
            live += 1
            peak = max(peak, live)
        try:
            barrier.wait()  # passes only when all n are inside together
        finally:
            with lock:
                live -= 1
        return True

    threads = run_evals(work, stop, n, tick_s=0.01, backoff_s=0.01)
    threading.Timer(0.5, stop.set).start()
    for t in threads:
        t.join(3)
    assert len(threads) == n and peak == n and entered == n and not any(t.is_alive() for t in threads)


def test_the_worker_count_is_bounded():
    assert eval_workers({}) == 4 and eval_workers({"STUDIO_EVAL_WORKERS": "1"}) == 1 and eval_workers({"STUDIO_EVAL_WORKERS": "16"}) == 16
    for bad in ("0", "17", "x", "-1", ""):
        with pytest.raises(ValueError, match="STUDIO_EVAL_WORKERS"):
            eval_workers({"STUDIO_EVAL_WORKERS": bad})


def test_two_workers_never_take_one_gate_and_a_stale_one_cannot_finish_it(studio):
    studio.agent_eval = True
    for kind in ("tool", "guardrail"):
        for n, b in bodies()[kind].items():
            seed.release(studio, n, b, kind=kind)
    v, _ = seed._stage(studio, "ov_agent", agent_body(), seed.SEED_ACTOR, "agent")
    got, barrier = [], threading.Barrier(4)

    def claim():
        barrier.wait()
        got.append(studio.claim_eval(subject=WORKER))

    ts = [threading.Thread(target=claim) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    jobs = [j for j in got if j]
    assert len(jobs) == 1 and jobs[0]["attempt"] == 1
    with pytest.raises(Refused):  # a worker holding another claim's number
        studio.finish_eval("ov_agent", v.version, {}, attempt=jobs[0]["attempt"] + 1, subject=WORKER)
    assert studio.store.get_gate("agent", "ov_agent", v.version).status == "running"
    ids = [s["id"] for s in jobs[0]["record"]["definition"]["scenarios"]]
    studio.finish_eval("ov_agent", v.version, {i: [True] * 3 for i in ids}, attempt=jobs[0]["attempt"], subject=WORKER)
    assert studio.store.get_gate("agent", "ov_agent", v.version).status == "passed"


class Limited(Fake):
    def __init__(self, fail):
        super().__init__()
        self.fail = fail

    def create(self, **kw):
        if self.fail > 0:
            self.fail -= 1
            raise agent_eval.ClaudeUnavailable("429")
        return super().create(**kw)


def one_scenario():
    rec = copy.deepcopy(agent_eval.pin_record("lost_card", seed_activeset()))
    rec["definition"]["scenarios"] = rec["definition"]["scenarios"][:1]
    return rec


def test_a_rate_limited_trial_waits_and_retries_before_it_is_given_up():
    sleeps = []
    ok = agent_eval.run_scenarios("lost_card", one_scenario(), agent=ClaudeClient(10**9, Limited(2), role="voice"),
                                  judge=ClaudeClient(10**9, Fake()), retries=3, backoff_s=5, sleep=sleeps.append)
    assert all(t["pass"] and not t.get("ungraded") for ts in ok.values() for t in ts) and sleeps == [5, 10]
    sleeps.clear()
    down = agent_eval.run_scenarios("lost_card", one_scenario(), agent=ClaudeClient(10**9, Limited(10**6), role="voice"),
                                    judge=ClaudeClient(10**9, Fake()), retries=2, backoff_s=1, sleep=sleeps.append)
    assert all(t["ungraded"] for ts in down.values() for t in ts) and sleeps[:2] == [1, 2]


def test_a_still_ungraded_run_reports_an_error_not_results(monkeypatch):
    sent = []
    job = {"id": "agent_eval:x:v001", "name": "x", "version": "v001", "record": {}, "attempt": 7}

    class Http:
        def post(self, path, body):
            if path == "/jobs/claim":
                return {"job": job}
            sent.append(body)

    monkeypatch.setattr(agent_eval, "run_scenarios", lambda *a, **k: {"s": [{"pass": False, "ungraded": True}]})
    assert agent_eval.work_once(Http(), lambda: {})
    assert sent[-1]["status"] == "failed" and sent[-1]["attempt"] == 7


def _gated(studio):
    studio.agent_eval = True
    for kind in ("tool", "guardrail"):
        for n, b in bodies()[kind].items():
            seed.release(studio, n, b, kind=kind)
    return seed._stage(studio, "ov_agent", agent_body(), seed.SEED_ACTOR, "agent")[0]


def test_a_stale_worker_after_a_re_lease_is_refused_and_pays_no_second_report(studio, monkeypatch):
    v = _gated(studio)
    first = studio.claim_eval(subject=WORKER)
    t0 = studio.store._clock()
    monkeypatch.setattr(studio.store, "_clock", lambda: t0 + timedelta(hours=1))  # the lease lapsed
    second = studio.claim_eval(subject=WORKER)
    assert (first["attempt"], second["attempt"]) == (1, 2)
    ids = [s["id"] for s in first["record"]["definition"]["scenarios"]]
    with pytest.raises(Refused):
        studio.finish_eval("ov_agent", v.version, {i: [True] * 3 for i in ids}, attempt=first["attempt"], subject=WORKER)
    g = studio.store.get_gate("agent", "ov_agent", v.version)
    assert g.status == "running" and g.report["model_eval"] == "queued"
    studio.finish_eval("ov_agent", v.version, {i: [True] * 3 for i in ids}, attempt=second["attempt"], subject=WORKER)
    assert studio.store.get_gate("agent", "ov_agent", v.version).status == "passed"


@pytest.mark.parametrize("stop", ["running", "passed"])
def test_gating_a_running_or_passed_gate_again_runs_nothing_and_keeps_its_claim(studio, monkeypatch, stop):
    v = _gated(studio)
    job = studio.claim_eval(subject=WORKER)
    if stop == "passed":
        ids = [s["id"] for s in job["record"]["definition"]["scenarios"]]
        studio.finish_eval("ov_agent", v.version, {i: [True] * 3 for i in ids}, attempt=job["attempt"], subject=WORKER)
    monkeypatch.setattr(studio, "run_gate", lambda *a, **k: pytest.fail("run_gate called"))
    got_v, got_g = seed._stage(studio, "ov_agent", agent_body(), seed.SEED_ACTOR, "agent")
    assert got_v.version == v.version and got_g.status == stop
    assert studio.store.gate_attempts("agent", "ov_agent", v.version) == (1 if stop == "running" else 0)


@pytest.mark.parametrize("exc", [agent_eval.ClaudeUnavailable("429"), agent_eval.BudgetExceeded(), agent_eval.CutOff(),
                                 agent_eval.ScriptError(), agent_eval.JudgeError()])
def test_only_an_unavailable_model_leaves_a_trial_ungraded(monkeypatch, exc):
    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(agent_eval, "converse", boom)
    case = SimpleNamespace(turns=[], tool_results={})
    t = agent_eval._trial(ClaudeClient(10**9, Fake(), role="voice"), ClaudeClient(10**9, Fake()), case, "", [])
    assert not t["pass"] and bool(t["ungraded"]) is isinstance(exc, agent_eval.ClaudeUnavailable)


def test_the_in_process_eval_retries_a_rate_limit_and_reports_an_error_so_the_gate_is_queued_again(studio):
    studio.agent_eval = True
    for kind in ("tool", "guardrail"):
        for n, b in bodies()[kind].items():
            seed.release(studio, n, b, kind=kind)
    down = lambda: {"agent": ClaudeClient(10**9, Limited(10**6), role="voice"), "judge": ClaudeClient(10**9, Fake()),
                    "sleep": lambda s: None}
    with pytest.raises(RuntimeError, match="the gate failed"):
        seed.seed_batch(studio, {"agent": {"ov_agent": agent_body()}, **{k: bodies()[k] for k in ("tool", "guardrail")}},
                        clients=down)
    g = studio.store.get_gate("agent", "ov_agent", "v001")
    assert g.report["model_eval"] == "error" and "unavailable" in g.report["model_eval_reason"]


def chain_bodies() -> dict:
    """Two levels of teams rows: ov_agent_c names ov_agent_b, which names ov_agent. The dict lists them top first."""
    from synapse.workers.lines import TEAMS_HEAD
    b = bodies()

    def naming(body: dict, name: str, title: str, team: str) -> dict:
        s = body["scenarios"][0]
        return {**body, "name": name, "title": title, "routing": None,
                "scenarios": [*body["scenarios"], {**s, "id": "teams", "system_extra": f"{TEAMS_HEAD} For a desk, call transfer with {team}."}]}
    agents = {"ov_agent_c": naming(agent_body(), "ov_agent_c", "Third desk", "ov_agent_b"),
              "ov_agent_b": naming(b["agent"]["ov_agent_b"], "ov_agent_b", "Second", "ov_agent"),
              "ov_agent": b["agent"]["ov_agent"]}
    return {**{k: b[k] for k in ("tool", "guardrail")}, "agent": agents}


def test_the_waves_follow_the_names_in_the_teams_rows():
    agents = chain_bodies()["agent"]
    assert [list(w) for w in seed._waves(agents)] == [["ov_agent"], ["ov_agent_b"], ["ov_agent_c"]]
    loop = {**agents, "ov_agent": {**agents["ov_agent_c"], "name": "ov_agent", "scenarios": agents["ov_agent_b"]["scenarios"]}}
    loop["ov_agent"]["scenarios"][-1] = {**loop["ov_agent"]["scenarios"][-1],
                                         "system_extra": loop["ov_agent"]["scenarios"][-1]["system_extra"].replace("ov_agent.", "ov_agent_c.")}
    assert [sorted(w) for w in seed._waves(loop)] == [["ov_agent", "ov_agent_b", "ov_agent_c"]]  # a cycle: last, the gate refuses it


@pytest.mark.parametrize("workers", [1, None])
def test_a_two_level_teams_overlay_goes_live_bottom_up(studio, workers):
    studio.agent_eval = True
    out = seed.seed_batch(studio, chain_bodies(), wait=waiter(studio), workers=workers)
    assert {k: out[k] for k in ("ov_agent", "ov_agent_b", "ov_agent_c")} == dict.fromkeys(("ov_agent", "ov_agent_b", "ov_agent_c"), "v001")
    live = [k for k in activated(studio) if k.startswith("block:ov_agent")]
    assert live == ["block:ov_agent", "block:ov_agent_b", "block:ov_agent_c"]

"""scripts/perf: the pure parts of the voice load ramp (plan, percentiles, step summary, spend budget, abort guard, reports,
Langfuse rows, resource parsers). Nothing here touches the stack; the live step is run by hand (docs/4-testing.md)."""
import json
import random

import pytest

from scripts.perf import core, sampler, traces
from scripts.perf.caller import trim_tail


def test_plan_spreads_starts_mixes_scripts_and_barges():
    p = core.plan(20, 30, (1, 3), barge_every=10, seed=1)
    assert [c["start"] for c in p[:3]] == [0.0, 1.5, 3.0] and p[-1]["start"] < 30
    assert [c["call"] for c in p if c["barge"]] == [0, 10]
    assert {tuple(c["script"]) for c in p} == {tuple(s) for s in core.SCRIPTS}
    assert all(1 <= t <= 3 and len(c["think"]) == len(c["script"]) for c in p for t in c["think"])
    assert core.plan(20, 30, (1, 3), seed=1) == p  # seeded: a step can be rerun the same way
    assert core.plan(1, 0)[0]["barge"]  # a one-call step still has the barge-in
    for line in core.LINES:
        assert any(line in s for s in core.SCRIPTS) or line == "yesno"
    for bad in [(0, 1, (1, 3)), (5, -1, (1, 3)), (5, 1, (3, 1))]:
        with pytest.raises(ValueError):
            core.plan(*bad)


def test_percentiles_and_summary_shape():
    assert core.pct(list(range(1, 11)), 90) == 9 and core.pct([], 50) is None and core.pct([None, 2], 99) == 2
    s = core.summary([0.1 * i for i in range(1, 101)])
    assert s == {"p50_ms": 5000.0, "p90_ms": 9000.0, "p99_ms": 9900.0, "max_ms": 10000.0, "n": 100}
    assert core.summary([None]) is None


def test_summarize_step_counts_failures_and_concurrency():
    calls = [{"call": 0, "t_open": 10, "t_close": 20, "connect": 0.5, "greeting": 2.0, "failure": None},
             {"call": 1, "t_open": 12, "t_close": 13, "connect": 0.7, "failure": "turn_hang"},
             {"call": 2, "t_open": 14, "t_close": 30, "failure": "refused_by_limit"},
             {"call": 3, "t_open": None, "t_close": 9, "failure": "aborted"}]
    turns = [{"class": "tool", "e2e_client": 1.0, "tool": 0.2}, {"class": "tool", "e2e_client": 2.0}, {"class": "barge_in", "barge_stop": 0.4}]
    s = core.summarize_step(calls, turns)
    assert s["calls"] == 4 and s["calls_ok"] == 1 and s["failures"] == {"turn_hang": 1, "refused_by_limit": 1, "aborted": 1}
    assert s["failure_rate"] == 0.75 and s["peak_concurrency"] == 2
    assert s["classes"]["tool"]["stages"]["e2e_client"]["p90_ms"] == 2000.0 and s["classes"]["tool"]["turns"] == 2
    assert s["classes"]["barge_in"]["stages"] == {"barge_stop": {"p50_ms": 400.0, "p90_ms": 400.0, "p99_ms": 400.0, "max_ms": 400.0, "n": 1}}
    assert s["call_stages"]["connect"]["n"] == 2 and "agent_join" not in s["call_stages"]
    assert s["concurrency"][0] == (0, 1)


def test_admission_warnings():
    assert core.admission_warnings(6, 0) == [] and core.admission_warnings(12, 60) == []
    w = core.admission_warnings(10, 30)
    assert len(w) == 1 and "about 4 of 10" in w[0] and "at least 60 s" in w[0]
    assert len(core.admission_warnings(20, 600)) == 1 and "MAX_CONCURRENT_CALLS" in core.admission_warnings(20, 600)[0]


def test_ledger_total_reads_the_shared_format():
    text = ("Total after init: 0 harness calls, ~$0.00 est. of $2.\n"
            "| 2026-12-17 | wav_caller[gate] latency-ab call 1/3 | call abc | ~$0.010000 est. |\n"
            "| 2026-12-17 | wav_caller[perf] step n10 N=10 | settled measured $0.4000 | ~$1.250000 est. |\n"
            "| 2026-12-17 | wav_caller[perf] step n20 N=20 | reserved 1a2b | ~$2.500000 est. |\n")
    assert core.ledger_total(text) == pytest.approx(3.76)
    for bad in ["no total\n", text + "| d | wav_caller[x] broken |\n", "Total x ~$nan est. of $2.\n"]:
        with pytest.raises(ValueError):
            core.ledger_total(bad)


def test_budget_refuses_a_step_past_the_cap():
    assert core.budget(18.0, 20.0, 10, 0.1) == (1.25, 2.0, True)
    assert core.budget(19.0, 20.0, 10, 0.1)[2] is False
    for bad in [(float("nan"), 20, 1, 0.1), (0, 20, 0, 0.1), (0, 20, 1, -1)]:
        with pytest.raises(ValueError):
            core.budget(*bad)


def test_guard_rules(tmp_path):
    g = core.Guard(max_swap_gb=6, window=20, max_rate=0.3, min_calls=10, stop_file=tmp_path / "STOP")
    assert g.check(swap_gb=6.5).startswith("host swap") and g.check(swap_gb=5.9) is None
    assert "stop file" in g.check(stop_exists=True)
    for _ in range(3):
        g.finished(True)
    assert g.check() is None  # 3/3 failed, but under min_calls: a small step is not stopped by its first failures
    for _ in range(7):
        g.finished(False)
    assert g.check() is None  # 3/10 = 30% is not over 30%
    g.finished(True)
    assert "failure rate 4/11" in g.check()
    for _ in range(20):
        g.finished(False)
    assert g.check() is None  # only the last 20 count


def _step(label, p50, failures=None):
    st = {"e2e_client": {"p50_ms": p50, "p90_ms": p50 * 2, "p99_ms": p50 * 2, "max_ms": p50 * 3, "n": 4}}
    return {"label": label, "n": 10, "aborted": None, "warnings": ["w1"], "generator": [{"shard": 0, "calls": 10, "lag_p99_ms": 2.0, "lag_max_ms": 9.0, "cpu_pct": 12.0}],
            "cost": {"usd": 0.3, "per_call_p90": 0.04, "projected": 1.25, "tokens_per_call": {"input": 1}, "projection": {"10": 0.5}},
            "resources": {"peaks": {"agent-1.cpu_pct": {"peak": 190.0, "at": 12.0}}},
            "classes": {"tool": {"turns": 4, "stages": st}}, "summary": {"call_stages": {"connect": st["e2e_client"]}, "calls": 10,
                        "calls_ok": 9, "failures": failures or {}, "failure_rate": 0.1, "peak_concurrency": 9, "concurrency": []}}


def test_report_and_compare():
    r = core.step_report(_step("n10", 1500.0))
    assert "| tool | 4 | e2e_client | 1.50 | 3.00 | 3.00 | 4.50 | 4 |" in r and "| agent-1.cpu_pct | 190.0 | 12.0 |" in r and "WARNING: w1" in r
    c = core.compare({"n10": _step("n10", 1000.0), "n20": _step("n20", 1500.0, {"turn_hang": 2})})
    assert "| tool | e2e_client | 1.00 / 2.00 (n=4) | 1.50 / 3.00 (n=4) | +0.50 (+50%) | +1.00 (+50%) |" in c
    assert "{'turn_hang': 2}" in c and "| agent-1.cpu_pct | 190.0 | 190.0 |" in c and "WARNING" not in c
    a, b = _step("n10", 1000.0), _step("n20", 1000.0)
    a["meta"], b["meta"] = {"git": "x", "seed": 0}, {"git": "y", "seed": 0}
    assert core.compare({"n10": a, "n20": b}).count("WARNING") == 1
    assert core.delta(None, 1) == "-" and core.delta(0, 1) == "+1.00"


def _arm_step(label, seed, n=60, shift=0.0, env=None):
    """Synthetic step: n fast turns (eot ~0.8 s) and 10 held turns at the 2.5 s ceiling, from a seeded generator."""
    rnd = random.Random(seed)
    fast = [{"class": "no_tool", "eot": 0.8 + shift + rnd.gauss(0, 0.1), "tts_ttfb": 0.3 + rnd.gauss(0, 0.05)} for _ in range(n)]
    return {"label": label, "env": env or {}, "turns": fast + [{"class": "knowledge", "eot": 2.5, "tts_ttfb": 0.3} for _ in range(10)]}


def test_arm_env_records_speech_and_perf_env_and_arm_flags_win():
    env = core.arm_env({"SPEECH_VAD_SILENCE": "0.4", "SPEECH_ENDPOINT_MAX": "2.5", "FLOW_ENGINE": "langgraph", "PATH": "/x"}, ["SPEECH_ENDPOINT_MAX=1.5", "FOO=bar"])
    assert env == {"SPEECH_VAD_SILENCE": "0.4", "SPEECH_ENDPOINT_MAX": "1.5", "FLOW_ENGINE": "langgraph", "FOO": "bar"}
    with pytest.raises(ValueError):
        core.kv(["nokey"])


def test_held_and_fast_split_and_report_share():
    res = _arm_step("a", 1)
    fast, hld = core.split(res)
    assert len(fast) == 60 and len(hld) == 10
    assert len(core.split(res, {"SPEECH_ENDPOINT_MAX": "0.5"})[1]) == 70  # old run: the assumed ceiling moves the cut
    assert core.held({"eot": 0.1, "ceiling_hit": True}, {}) and not core.held({"eot": 2.5, "ceiling_hit": False}, {})  # the turn's own flag wins
    assert core.held({"eot": None}, {}) is None
    res.update(n=1, summary={"calls": 1, "calls_ok": 1, "failures": {}, "failure_rate": 0, "peak_concurrency": 1, "call_stages": {}}, classes={}, cost={"usd": 0, "per_call_p90": 0, "projected": 0})
    assert "| knowledge | 10/10 = 100% | eot | - | 2.50 / 2.50 (10) |" in core.step_report(res)


def test_compare_arms_says_noise_for_an_aa_pair_and_finds_a_planted_shift():
    b0, b1 = _arm_step("b0", 1), _arm_step("b1", 2)
    same = core.compare_arms({"b0": b0, "b1": b1}, {"a": _arm_step("a", 3)})
    assert "| eot | 120 | 60 |" in same and "within A/A noise" in same.split("| eot |")[1].splitlines()[0] and "outside band" not in same
    shifted = core.compare_arms({"b0": b0, "b1": b1}, {"a": _arm_step("a", 3, shift=-0.15)})
    row = shifted.split("| eot |")[1].splitlines()[0]
    assert "outside band" in row and "-0.1" in row  # about -0.15, band excludes 0
    assert core.compare_arms({"b0": b0, "b1": b1}, {"a": _arm_step("a", 3, shift=-0.15)}) == shifted  # fixed seed
    assert "no A/A" in core.compare_arms({"b0": b0}, {"a": _arm_step("a", 3)})


A = lambda k, v: {f"attributes.{k}": v}
O = lambda i, name, st, parent=None, md=None, **kw: {"id": i, "name": name, "startTime": st, "endTime": kw.pop("end", st), "parentObservationId": parent, "metadata": md or {}, **kw}


def test_rows_from_obs_classes_and_stages():
    obs = [O("t1", "agent_turn", "2026-12-11T10:00:00Z", md={"agent": "a"}),
           O("u1", "turn_metrics", "2026-12-11T10:00:00Z", "t1", {**A("synapse.turn.role", "user"), **A("synapse.turn.end_of_turn_delay", 0.8)}),
           O("a1", "turn_metrics", "2026-12-11T10:00:05Z", "t1", {**A("synapse.turn.role", "assistant"), **A("synapse.turn.tts_node_ttfb", 0.3), **A("synapse.turn.e2e_latency", 3.0)}),
           O("l1", "llm_request", "2026-12-11T10:00:01Z", "t1", A("gen_ai.response.time_to_first_chunk", "0.9")),
           O("k1", "knowledge_answer", "2026-12-11T10:00:02Z", "t1"),
           O("k1b", "check_verification", "2026-12-11T10:00:02Z", "t1", type="TOOL", latency=0.7),
           O("s1", "agent_speaking", "2026-12-11T10:00:04Z", "t1"),
           O("t2", "agent_turn", "2026-12-11T10:00:20Z", md={"agent": "a"}),
           O("u2", "turn_metrics", "2026-12-11T10:00:20Z", "t2", A("synapse.turn.role", "user")),
           O("k2", "transfer", "2026-12-11T10:00:21Z", "t2", type="TOOL", latency=0.1),
           O("h2", "handoff", "2026-12-11T10:00:22Z", None, {**A("synapse.handoff.from", "a"), **A("synapse.handoff.to", "b")}, latency=1.25),
           O("t3", "agent_turn", "2026-12-11T10:00:24Z", md={"agent": "b"}),
           O("s3", "agent_speaking", "2026-12-11T10:00:29Z", "t3")]
    r = traces.rows_from_obs(obs)
    assert [x["class"] for x in r] == ["knowledge", "handoff", "no_tool"]
    assert (r[0]["eot"], r[0]["llm1"], r[0]["tool"], r[0]["tts_ttfb"], r[0]["e2e_server"], r[0]["user_end"]) == (0.8, 0.9, 0.7, 0.3, 3.0, r[0]["first_speak"] - 3.0)
    assert r[1]["handoff_span"] == 1.25 and r[1].get("new_agent_gap") is None  # no user_end on the hand-off turn: no gap
    b = traces._t("2026-12-11T10:00:00Z")
    t, w = traces.join([{"call": 0, "turn": 0, "line": "age", "t_stop": b + 0.5, "t_first": b + 4.5},
                        {"call": 0, "turn": 0, "line": "yesno", "class": "barge_in", "t_stop": b + 19, "t_first": b + 23, "barge_stop": 0.3},
                        {"call": 0, "turn": 1, "line": "hours", "t_stop": b + 40, "t_first": None}], r)
    assert t[0]["class"] == "knowledge" and t[0]["playout"] == pytest.approx(1.0) and t[0]["e2e_client"] == 4.0
    assert t[1]["class"] == "barge_in" and t[1]["handoff_span"] == 1.25  # a barge-in turn keeps its class
    assert t[2]["e2e_client"] is None and w == []


@pytest.mark.parametrize("lead_in", [True, False])
def test_a_hand_off_turn_times_the_transfer_line_and_the_new_agents_answer_from_the_caller_stop(lead_in):
    """The caller stops at 10:00:01. The old agent's lead-in (if any) plays at 2 s, the new agent's fixed line at 6 s,
    its answer (a model reply) at 10 s, and the next caller turn's answer at 40 s is not the hand-off's. With no lead-in the
    old turn has no speech, so the caller's stop comes from the e2e the new agent's first speech carries."""
    e2e = lambda s: A("synapse.turn.e2e_latency", s)
    obs = [O("t1", "agent_turn", "2026-12-11T10:00:00Z", md={"agent": "a"}),
           O("u1", "turn_metrics", "2026-12-11T10:00:00Z", "t1", A("synapse.turn.role", "user")),
           O("l1", "llm_request", "2026-12-11T10:00:01Z", "t1", A("gen_ai.response.time_to_first_chunk", "0.5")),
           O("x1", "transfer", "2026-12-11T10:00:02Z", "t1", type="TOOL", latency=2.0),
           O("t2", "agent_turn", "2026-12-11T10:00:05Z", md={"agent": "b"}),
           O("s2", "agent_speaking", "2026-12-11T10:00:07Z", "t2"),
           O("t3", "agent_turn", "2026-12-11T10:00:05.5Z", md={"agent": "b"}),
           O("l3", "llm_request", "2026-12-11T10:00:06Z", "t3", A("gen_ai.response.time_to_first_chunk", "0.4")),
           O("s3", "agent_speaking", "2026-12-11T10:00:11Z", "t3"),
           O("t4", "agent_turn", "2026-12-11T10:00:30Z", md={"agent": "b"}),
           O("u4", "turn_metrics", "2026-12-11T10:00:30Z", "t4", A("synapse.turn.role", "user")),
           O("l4", "llm_request", "2026-12-11T10:00:31Z", "t4", A("gen_ai.response.time_to_first_chunk", "0.4")),
           O("s4", "agent_speaking", "2026-12-11T10:00:40Z", "t4")]
    if lead_in:
        obs += [O("s1", "agent_speaking", "2026-12-11T10:00:03Z", "t1"),
                O("a1", "turn_metrics", "2026-12-11T10:00:03Z", "t1", {**A("synapse.turn.role", "assistant"), **e2e(2.0)})]
    else:
        obs.append(O("a2", "turn_metrics", "2026-12-11T10:00:07Z", "t2", {**A("synapse.turn.role", "assistant"), **e2e(6.0)}))
    r = traces.rows_from_obs(obs)
    ho = next(x for x in r if x["agent"] == "a")
    assert ho["class"] == "handoff"
    assert (ho["transfer_line_gap"], ho["new_agent_gap"]) == (pytest.approx(6.0), pytest.approx(10.0))
    assert "new_agent_gap" not in r[-1]  # only a hand-off turn has one


def test_turn_spans_give_one_row_each_from_their_latency_attributes_and_win_over_the_old_shape():
    L = lambda **kw: {f"attributes.synapse.turn.latency.{k}": v for k, v in kw.items()}
    C = lambda c: A("synapse.turn.class", c)
    obs = [O("t0", "turn 0: opening", "2026-12-11T09:59:58Z", md={"agent": "front_door", **C("opening")}),
           O("t1", "turn 1: handoff", "2026-12-11T10:00:01Z", md={"agent": "front_door", **C("handoff"), **L(
               e2e_server=2.0, eot=0.8, llm1=0.5, tool=2.0, handoff_span=1.5, transfer_line_gap=6.0, new_agent_gap=10.0)}),
           O("e1", "eot_wait", "2026-12-11T10:00:01Z", "t1"),
           O("x", "agent_turn", "2026-12-11T10:00:02Z", md={"agent": "front_door"}),  # livekit's own spans are not read then
           O("u", "turn_metrics", "2026-12-11T10:00:02Z", "x", A("synapse.turn.role", "user"))]
    r = traces.rows_from_obs(obs)
    assert [x["class"] for x in r] == ["opening", "handoff"] and not r[0]["has_user"] and r[0]["user_end"] is None
    ho = r[1]
    assert ho["has_user"] and ho["agent"] == "front_door" and ho["first_speak"] - ho["user_end"] == pytest.approx(2.0)
    assert (ho["eot"], ho["llm1"], ho["llm2"], ho["tool"], ho["transfer_line_gap"], ho["new_agent_gap"]) == (0.8, 0.5, None, 2.0, 6.0, 10.0)
    (t,), w = traces.join([{"turn": 1, "line": "x", "t_stop": ho["user_end"], "t_first": ho["user_end"] + 2.3}], r)
    assert t["playout"] == pytest.approx(0.3) and t["class"] == "handoff" and w == []


def test_call_costs_counts_only_model_generations():
    g = [{"name": "llm_request", "sessionId": "c1", "totalCost": 0.01, "usageDetails": {"input": 10, "input_cache_creation": 5, "output": 3, "input_cached_tokens": 100, "total": 118}},
         {"name": "observer.quality", "sessionId": "c1", "totalCost": None, "usageDetails": {"output": 2, "total": 2}},
         {"name": "tts_request", "sessionId": "c1", "totalCost": None, "usageDetails": {}},
         {"name": "llm_request", "sessionId": None, "totalCost": 9.0, "usageDetails": {"total": 5}}]
    assert traces.call_costs(g) == {"c1": {"usd": 0.01, "input": 15, "output": 5, "cached": 100, "missing": 1}}


def test_sampler_parsers():
    assert sampler.swap_gb("vm.swapusage: total = 8192.00M  used = 6945.25M  free = 1246.75M  (encrypted)") == 6.78
    stats = json.dumps([{"name": "synapse-agent-1", "cpu_time": "1m2.5s", "mem_usage": "812.2MB / 2.147GB", "pids": "29"},
                        {"name": "other-x", "cpu_time": "1s", "mem_usage": "1GB / 2GB", "pids": "1"}])
    assert sampler.parse_stats(stats, "synapse") == {"agent-1": {"cpu_s": 62.5, "mem_mb": 812.2, "pids": 29}}
    assert sampler.seconds("1h2m3.5s") == 3723.5 and sampler.seconds("250ms") == 0.25
    prev, cur = {"t": 10, "containers": {"a": {"cpu_s": 5.0}}}, {"t": 12, "containers": {"a": {"cpu_s": 8.0}, "b": {"cpu_s": 1.0}}}
    sampler.cpu_rates(prev, cur)
    assert cur["containers"]["a"]["cpu_pct"] == 150.0 and "cpu_pct" not in cur["containers"]["b"]
    assert sampler.mb("1.5GiB") == 1610.6 and sampler.mb("bad") is None
    top = "PID COMMAND\n1 python -m synapse.workers.agent start\n26 python -c from multiprocessing.forkserver import main\n1414 python -c from multiprocessing.forkserver import main\n"
    assert sampler.job_procs(top) == 1
    assert sampler.host_rss("RSS ARGS\n 38640 /x/python -m synapse.tls.serve_stt --folder f\n  1024 other\n") == {"stt_server": 37.7}
    samples = [{"t": 100, "swap_gb": 6.0, "load1": 4, "host": {}, "containers": {"agent-1": {"cpu_pct": 50.0, "mem_mb": 800.0}}, "jobs": {"agent-1": 2}},
               {"t": 104, "swap_gb": 6.5, "load1": 3, "host": {}, "containers": {"agent-1": {"cpu_pct": 30.0, "mem_mb": 900.0}}, "jobs": {"agent-1": 1}}]
    p = sampler.peaks(samples, 100)
    assert p["swap_gb"] == {"peak": 6.5, "at": 4} and p["agent-1.cpu_pct"] == {"peak": 50.0, "at": 0} and p["agent-1.jobs"]["peak"] == 2


def test_trim_tail_drops_trailing_quiet():
    assert trim_tail(b"\x10\x27\x00\x00\x01\x00") == b"\x10\x27"

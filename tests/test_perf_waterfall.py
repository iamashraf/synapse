"""scripts/perf waterfall: the per-turn split of the wait, the residual, answer start against the filler, the n<30 guard and the
report. Synthetic spans and caller clocks: nothing here touches the stack."""
from pathlib import Path

import pytest

from scripts.perf import core, traces, waterfall

GOLDEN = Path(__file__).parent / "fixtures" / "perf_waterfall_report.md"


def sp(n, s, e, **a):
    return {"n": n, "s": s, "e": e, "a": a}


def plain(call=0, turn=0, base=100.0):
    """A no-filler turn; the caller stops at `base`, and 0.05 s of the wait sits between the hook and the model."""
    b = base
    return {"call": call, "turn": turn, "class": "no_tool", "t_stop": b, "t_first": b + 1.62, "vad_end": b + 0.05, "segments": [b + 1.62],
            "spans": [sp("eot_wait", b + .05, b + .55), sp("stt", b + .05, b + .30), sp("turn_hook", b + .55, b + .65),
                      sp("llm", b + .70, b + 1.40, first_token_s=0.4), sp("tts", b + 1.30, b + 1.60, ttfb_s=0.15),
                      sp("playout", b + 1.50, b + 3.0, answer=True)]}


def knowledge(call=1, turn=0, base=200.0, segments=None):
    """A knowledge turn: a filler plays from 0.9 s while the search runs; the answer starts 3.25 s after the stop on the server."""
    b = base
    return {"call": call, "turn": turn, "class": "knowledge", "t_stop": b, "t_first": b + 1.02, "vad_end": b + 0.05,
            "segments": [b + 1.02, b + 3.37] if segments is None else segments,
            "spans": [sp("eot_wait", b + .05, b + .45), sp("turn_hook", b + .45, b + 2.30), sp("knowledge_search", b + .50, b + 2.30),
                      sp("knowledge", b + .45, b + 3.0),  # the whole reply, not the search
                      sp("tts", b + .70, b + .85, ttfb_s=0.1), sp("playout", b + .90, b + 2.0, answer=False),
                      sp("llm", b + 2.35, b + 3.0, first_token_s=0.5), sp("tts", b + 3.0, b + 3.2, ttfb_s=0.2),
                      sp("playout", b + 3.25, b + 6.0, answer=True)]}


def test_a_plain_turn_is_split_and_the_gap_is_the_residual():
    t = plain()
    waterfall.annotate(t)
    w = t["wf"]
    assert w["stages"] == pytest.approx({"input_lag": .05, "eot_wait": .5, "stt": 0, "hook": .1, "llm": .4, "to_tts": .2, "tts_ttfb": .15, "tts_to_play": .05, "to_caller": .12})
    assert t["residual"] == pytest.approx(0.05)  # hook end 0.65 to the model request 0.70: in no span
    assert t["answer_start"] == pytest.approx(1.62) and t["filler_start"] is None and w["answer_src"] == "first"
    assert w["marks"]["commit"] == pytest.approx(.55) and w["marks"]["first_token"] == pytest.approx(1.10) and w["marks"]["tts_byte"] == pytest.approx(1.45)
    assert sum(w["stages"].values()) + t["residual"] == pytest.approx(t["t_first"] - t["t_stop"])  # nothing left unattributed


def test_stt_inside_the_endpoint_wait_adds_nothing_but_its_overshoot_does():
    t = plain()
    t["spans"][1] = sp("stt", 100.05, 100.80)  # the transcript came after the endpoint and the hook began
    waterfall.annotate(t)
    assert t["wf"]["stages"]["stt"] == pytest.approx(.25)  # 0.55 to 0.80, past the endpoint: it holds the hook's time too
    assert t["wf"]["stages"]["hook"] == 0 and t["wf"]["stages"]["llm"] == pytest.approx(.3)  # the model request began inside the stt overshoot


def test_answer_start_is_after_the_filler_and_found_on_the_caller_clock():
    t = knowledge()
    waterfall.annotate(t)
    assert t["filler_start"] == pytest.approx(1.02) and t["answer_start"] == pytest.approx(3.37) and t["wf"]["answer_src"] == "client"
    assert t["t_first"] - t["t_stop"] == pytest.approx(1.02)  # what e2e_client reports: the filler
    st = t["wf"]["stages"]
    assert st["retrieval"] == pytest.approx(1.8) and st["llm"] == pytest.approx(.5) and st["hook"] == pytest.approx(.05)
    assert st["tts_ttfb"] == pytest.approx(.2)  # the answer's request, not the filler's at 0.70
    assert t["residual"] == pytest.approx(.05) and t["wf"]["marks"]["tts_req"] == pytest.approx(3.0)


def test_retrieval_is_the_search_span_and_a_search_begun_on_the_transcript_counts_only_past_the_wait():
    t = knowledge()
    t["spans"][2] = sp("knowledge_search", 200.20, 200.90, search_from="transcript")  # began inside the end-of-turn wait
    waterfall.annotate(t)
    w = t["wf"]
    assert w["stages"]["retrieval"] == pytest.approx(.45)  # 0.45 to 0.90: the wait before the commit holds the rest
    assert w["marks"]["retr_start"] == pytest.approx(.20) and w["marks"]["retr_end"] == pytest.approx(.90)
    assert w["search"] == "transcript" and w["no_search_span"] is False and "hook_with_search" not in w["stages"]


def test_an_old_knowledge_trace_is_marked_and_its_hook_is_not_taken_for_hook_time():
    """Before the knowledge_search span the search sat inside the hook: that time is labelled, never compared as hook."""
    t = knowledge()
    del t["spans"][2]  # an old trace: the reply-long knowledge span alone is not taken for the search
    waterfall.annotate(t)
    w = t["wf"]
    assert "retrieval" not in w["stages"] and w["marks"]["retr_start"] is None and w["no_search_span"] is True
    assert "hook" not in w["stages"] and w["stages"]["hook_with_search"] == pytest.approx(1.85) and w["search"] is None
    r = waterfall.section({"label": "s", "turns": [t]})
    assert "WARNING: 1 of 1 knowledge turns have no search span" in r and "no-search-span" in r
    p = plain()
    waterfall.annotate(p)
    assert p["wf"]["no_search_span"] is False and p["wf"]["search"] is None  # only a knowledge turn has a search to miss


def test_answer_start_is_derived_when_the_caller_heard_no_separate_onset():
    t = knowledge(segments=[201.02])  # filler and answer ran on without a 0.4 s break
    waterfall.annotate(t)
    assert t["answer_start"] == pytest.approx(3.37) and t["wf"]["answer_src"] == "derived"
    t = knowledge(segments=[201.02, 203.9])  # an onset too far from the server's answer start to be it
    waterfall.annotate(t)
    assert t["wf"]["answer_src"] == "derived"


def test_a_turn_without_spans_or_a_caller_clock_is_left_alone():
    for t in ({"t_stop": 1.0, "t_first": 2.0}, {**plain(), "t_first": None}, {**plain(), "spans": [sp("llm", 1, 2, first_token_s=.1)]}):
        waterfall.annotate(t)
        assert "wf" not in t and "answer_start" not in t


def test_onsets_split_loud_runs_at_the_gap():
    assert waterfall.onsets([5.0, 5.02, 5.04, 6.0, 6.02, 9.0]) == [5.0, 6.0, 9.0] and waterfall.onsets([]) == []


def test_stage_spans_are_read_from_a_langfuse_turn_at_any_depth():
    iso = lambda s: f"1970-01-01T00:{int(s) // 60:02d}:{s % 60:06.3f}+00:00"
    ob = lambda i, parent, name, s, lat, **a: {"id": i, "parentObservationId": parent, "name": name, "startTime": iso(s), "latency": lat,
                                               "metadata": {f"attributes.synapse.turn.{k}": v for k, v in a.items()}}
    obs = [ob("t", None, "turn 1: tool", 10.0, 3.0), ob("h", "t", "turn_hook", 10.5, 1.0), ob("k", "h", "tool list_cards", 10.6, 0.5),
           ob("l", "t", "llm", 11.6, 0.8, first_token_s=0.3), ob("p", "t", "playout", 12.6, 1.0, answer=True), ob("x", "t", "output_check", 12.0, 0.0),
           ob("o", None, "llm", 11.0, 1.0, first_token_s=0.1)]  # another trace branch: not this turn's
    got, skipped = traces.stage_spans(obs[0], obs)
    assert skipped == 0
    assert [(x["n"], round(x["s"], 3), round(x["e"], 3)) for x in got] == [("turn_hook", 10.5, 11.5), ("tool list_cards", 10.6, 11.1), ("llm", 11.6, 12.4), ("playout", 12.6, 13.6)]
    assert got[2]["a"] == {"first_token_s": 0.3} and got[3]["a"] == {"answer": True}


def test_the_search_span_keeps_where_it_started():
    obs = [{"id": "t", "parentObservationId": None, "name": "turn 1: knowledge", "startTime": "1970-01-01T00:00:10.000+00:00", "latency": 3.0},
           {"id": "s", "parentObservationId": "t", "name": "knowledge_search", "startTime": "1970-01-01T00:00:10.200+00:00", "latency": 0.9,
            "metadata": {"attributes.synapse.knowledge.search_from": "transcript"}}]
    (got,), _ = traces.stage_spans(obs[0], obs)
    assert got["n"] == "knowledge_search" and got["a"] == {"search_from": "transcript"}


def step(n_plain=30, n_know=2):
    turns = [plain(i, 0, 100.0 + i * 20) | {"e2e_client": 1.62, "eot": 0.5} for i in range(n_plain)]
    turns += [knowledge(100 + i, 0, 1000.0 + i * 20) | {"e2e_client": 1.02, "eot": 2.4} for i in range(n_know)]
    for t in turns:
        waterfall.annotate(t)
    return {"label": "golden", "n": 3, "env": {"SPEECH_ENDPOINT_MAX": "2.5", "PERF_PROVIDER_DELAY_S": "0.2"}, "meta": {"git": "abc1234"}, "turns": turns}


def test_p95_is_not_printed_under_30_turns_and_is_with_30():
    r = waterfall.section(step())
    assert "| no_tool answer_start | 1.62 | 1.62 | 1.62 | 30 |" in r
    assert "| knowledge answer_start | 3.37 | n<10 | n<30 | 2 |" in r  # p90 of under 10 turns is the maximum too
    assert "| no_tool answer_start | 1.62 | 1.62 | n<30 | 29 |" in waterfall.section(step(n_plain=29))


def test_the_report_names_the_arm_the_held_share_and_the_delay_arm():
    r = waterfall.section(step())
    assert "Provider delay arm: declared 0.2 s, not applied (provider does not report)" in r and "Held turns: 2 of 32 (6%)" in r and "Commit: abc1234" in r
    assert "Provider delay arm: none declared" in waterfall.section({**step(), "env": {}})
    assert "Arm env" not in r  # core.step_report prints it


def test_the_waterfall_report_matches_the_golden_file():
    assert waterfall.section(step(n_plain=3)) == GOLDEN.read_text()


def test_an_old_step_without_waterfall_data_still_reports_and_says_so():
    old = {"label": "o", "n": 1, "turns": [{"class": "tool", "e2e_client": 1.0, "t_stop": 1.0, "t_first": 2.0}]}
    assert "No waterfall data" in waterfall.section(old) and "No waterfall data" in waterfall.section({"label": "o"})


def test_answer_start_and_residual_flow_into_the_step_summary_and_compare():
    turns = step()["turns"]
    s = core.summarize_step([], turns)
    assert s["classes"]["knowledge"]["stages"]["answer_start"]["p50_ms"] == pytest.approx(3370.0)
    assert s["classes"]["no_tool"]["stages"]["residual"]["n"] == 30


def tool_turn(base=300.0):
    """llm1 streams its tool call after the first token (0.65 to 1.50, first token at 1.05); the answer comes from llm2."""
    b = base
    return {"call": 2, "turn": 0, "class": "tool", "t_stop": b, "t_first": b + 2.47, "vad_end": b + 0.05, "segments": [b + 2.47],
            "spans": [sp("eot_wait", b + .05, b + .55), sp("turn_hook", b + .55, b + .65), sp("llm", b + .65, b + 1.50, first_token_s=0.4),
                      sp("tool list_cards", b + 1.50, b + 1.80), sp("llm", b + 1.80, b + 2.30, first_token_s=0.3),
                      sp("tts", b + 2.20, b + 2.40, ttfb_s=0.1), sp("playout", b + 2.35, b + 4.0, answer=True)]}


def test_a_tool_turns_whole_first_generation_is_attributed_not_left_in_the_residual():
    t = tool_turn()
    waterfall.annotate(t)
    assert t["wf"]["stages"]["llm"] == pytest.approx(.85 + .3) and t["wf"]["stages"]["tool"] == pytest.approx(.3)
    assert t["residual"] == pytest.approx(0, abs=1e-6)


def test_the_answers_tts_is_taken_not_a_second_fillers():
    b = 400.0
    t = {"call": 3, "turn": 0, "class": "knowledge", "t_stop": b, "t_first": b + 1.02, "vad_end": b + .05, "segments": [b + 1.02, b + 6.37],
         "spans": [sp("eot_wait", b + .05, b + .45), sp("turn_hook", b + .45, b + 5.30), sp("knowledge_search", b + .50, b + 5.30),
                   sp("knowledge", b + .45, b + 6.0),
                   sp("tts", b + .70, b + .85, ttfb_s=0.1), sp("playout", b + .90, b + 2.0, answer=False),
                   sp("tts", b + 4.10, b + 4.25, ttfb_s=0.1), sp("playout", b + 4.30, b + 5.0, answer=False),
                   sp("llm", b + 5.35, b + 6.0, first_token_s=0.5), sp("tts", b + 6.0, b + 6.2, ttfb_s=0.2),
                   sp("playout", b + 6.25, b + 9.0, answer=True)]}
    waterfall.annotate(t)
    assert t["wf"]["marks"]["tts_req"] == pytest.approx(6.0) and t["wf"]["stages"]["tts_ttfb"] == pytest.approx(.2)
    assert t["wf"]["stages"]["to_tts"] == pytest.approx(.15) and t["answer_start"] == pytest.approx(6.37)


@pytest.mark.parametrize("skew", [-0.3, 0.3])
def test_clock_skew_between_worker_and_caller_loses_no_stage_and_is_flagged(skew):
    t = plain()
    t["spans"] = [{**x, "s": x["s"] + skew, "e": x["e"] + skew} for x in t["spans"]]
    t["vad_end"] += skew
    waterfall.annotate(t)
    st = t["wf"]["stages"]
    assert {k: st[k] for k in ("eot_wait", "hook", "llm", "to_tts", "tts_ttfb", "tts_to_play")} == pytest.approx(
        {"eot_wait": .5, "hook": .1, "llm": .4, "to_tts": .2, "tts_ttfb": .15, "tts_to_play": .05})
    assert st["input_lag"] + st["to_caller"] == pytest.approx(.17) and t["residual"] == pytest.approx(.05)
    assert t["wf"]["skew"] is True
    clean = plain()
    waterfall.annotate(clean)
    assert clean["wf"]["skew"] is False


def test_the_report_warns_for_skewed_turns():
    t = plain()
    t["spans"] = [{**x, "s": x["s"] - .3, "e": x["e"] - .3} for x in t["spans"]]
    t["vad_end"] -= .3
    waterfall.annotate(t)
    assert "Clock skew suspected in 1 of 1 turns" in waterfall.section({"label": "s", "turns": [t]})


def test_a_string_attribute_is_read_and_an_unreadable_one_skips_the_span_with_a_count():
    ob = lambda i, name, a=None: {"id": i, "parentObservationId": "t", "name": name, "startTime": "1970-01-01T00:00:10.000+00:00", "latency": 1.0,
                               "metadata": {f"attributes.synapse.turn.{k}": v for k, v in (a or {}).items()}}
    obs = [{"id": "t", "name": "turn 1: tool", "startTime": "1970-01-01T00:00:10.000+00:00"}, ob("a", "llm", {"first_token_s": "0.4", "cancelled": "false"}),
           ob("b", "llm", {"first_token_s": "soon"}), {**ob("c", "llm"), "name": None}, ob("d", "playout", {"answer": "true"})]
    got, skipped = traces.stage_spans(obs[0], obs)
    assert skipped == 1 and {x["n"]: x["a"] for x in got} == {"llm": {"first_token_s": 0.4, "cancelled": False}, "playout": {"answer": True}}


def test_a_hand_off_turns_answer_start_is_the_new_agents_answer_not_the_transfer_line():
    b = 500.0
    t = {"call": 4, "turn": 0, "class": "handoff", "t_stop": b, "t_first": b + 1.1, "vad_end": b + .05, "segments": [b + 1.1, b + 1.8, b + 4.62],
         "spans": [sp("eot_wait", b + .05, b + .5), sp("playout", b + 1.0, b + 1.5, answer=True),
                   sp("playout", b + 1.7, b + 2.2, answer=True, line="transfer"), sp("llm", b + 3.0, b + 3.6, first_token_s=0.3),
                   sp("tts", b + 3.5, b + 3.7, ttfb_s=0.1), sp("playout", b + 4.5, b + 6.0, answer=True)]}
    waterfall.annotate(t)
    assert t["answer_start"] == pytest.approx(4.62) and t["filler_start"] is None


def test_a_cancelled_model_request_sets_no_mark():
    t = plain()
    t["spans"].append(sp("llm", 100.60, 100.68, first_token_s=0.02, cancelled=True))
    waterfall.annotate(t)
    assert t["wf"]["marks"]["llm_req"] == pytest.approx(.70) and t["wf"]["marks"]["first_token"] == pytest.approx(1.10)


def test_a_declared_provider_delay_is_never_verified_from_a_p50_comparison():
    r = waterfall.section(step())  # a natural 1.8 s search is above the 0.2 s declared: that proves nothing
    assert "declared 0.2 s, not applied (provider does not report)" in r and "verified" not in r.replace("not verified", "")
    assert "Provider delay arm: none declared" in waterfall.section({**step(), "env": {}})


def test_a_hand_off_turns_transfer_line_is_its_own_stage_not_residual():
    b = 600.0
    t = {"call": 5, "turn": 0, "class": "handoff", "t_stop": b, "t_first": b + 1.9, "vad_end": b + .05, "segments": [b + 1.9, b + 5.02],
         "spans": [sp("eot_wait", b + .05, b + .5), sp("turn_hook", b + .5, b + .6), sp("llm", b + .6, b + 1.4, first_token_s=0.3),
                   sp("tool transfer", b + 1.4, b + 1.6), sp("tts", b + 1.6, b + 1.8, ttfb_s=0.1),
                   sp("playout", b + 1.8, b + 3.6, answer=True, line="transfer"), sp("llm", b + 3.6, b + 4.4, first_token_s=0.5),
                   sp("tts", b + 4.5, b + 4.7, ttfb_s=0.2), sp("playout", b + 4.9, b + 6.0, answer=True)]}
    waterfall.annotate(t)
    assert t["residual"] == pytest.approx(0, abs=1e-6) and t["wf"]["stages"]["other_speech"] == pytest.approx(2.0)
    assert t["wf"]["marks"]["tts_req"] == pytest.approx(4.5)


def test_an_answering_request_without_a_first_token_skips_the_tts_stages_with_a_warning():
    t = plain()
    t["spans"][4] = sp("llm", 100.70, 101.40)  # no first_token_s
    t["spans"].insert(0, sp("tts", 100.20, 100.30, ttfb_s=0.05))  # a filler's request
    waterfall.annotate(t)
    st = t["wf"]["stages"]
    assert not {"to_tts", "tts_ttfb", "tts_to_play"} & set(st) and t["wf"]["marks"]["tts_req"] is None and t["wf"]["no_token"] is True
    assert "answering model request had no first_token_s in 1 of 1 turns" in waterfall.section({"label": "s", "turns": [t]})

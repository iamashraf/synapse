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
            "spans": [sp("eot_wait", b + .05, b + .45), sp("turn_hook", b + .45, b + .50), sp("knowledge", b + .50, b + 2.30),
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
    assert st["retrieval"] == pytest.approx(1.8) and st["llm"] == pytest.approx(.5) and "tts_ttfb" in st
    assert st["tts_ttfb"] == pytest.approx(.2)  # the answer's request, not the filler's at 0.70
    assert t["residual"] == pytest.approx(.05) and t["wf"]["marks"]["tts_req"] == pytest.approx(3.0)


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
    got = traces.stage_spans(obs[0], obs)
    assert [(x["n"], round(x["s"], 3), round(x["e"], 3)) for x in got] == [("turn_hook", 10.5, 11.5), ("tool list_cards", 10.6, 11.1), ("llm", 11.6, 12.4), ("playout", 12.6, 13.6)]
    assert got[2]["a"] == {"first_token_s": 0.3} and got[3]["a"] == {"answer": True}


def step(n_plain=30, n_know=2):
    turns = [plain(i, 0, 100.0 + i * 20) | {"e2e_client": 1.62, "eot": 0.5} for i in range(n_plain)]
    turns += [knowledge(100 + i, 0, 1000.0 + i * 20) | {"e2e_client": 1.02, "eot": 2.4} for i in range(n_know)]
    for t in turns:
        waterfall.annotate(t)
    return {"label": "golden", "n": 3, "env": {"SPEECH_ENDPOINT_MAX": "2.5", "PERF_PROVIDER_DELAY_S": "0.2"}, "meta": {"git": "abc1234"}, "turns": turns}


def test_p95_is_not_printed_under_30_turns_and_is_with_30():
    r = waterfall.section(step())
    assert "| no_tool answer_start | 1.62 | 1.62 | 1.62 | 30 |" in r
    assert "| knowledge answer_start | 3.37 | 3.37 | n<30 | 2 |" in r
    assert "| no_tool answer_start | 1.62 | 1.62 | n<30 | 29 |" in waterfall.section(step(n_plain=29))


def test_the_report_names_the_arm_the_held_share_and_the_delay_arm():
    r = waterfall.section(step())
    assert "Provider delay arm: 0.2 s." in r and "Held turns: 2 of 32 (6%)" in r and "Commit: abc1234" in r
    assert "Provider delay arm: none recorded" in waterfall.section({**step(), "env": {}})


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

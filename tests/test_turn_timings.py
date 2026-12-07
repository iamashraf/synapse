"""Per-turn timings (obs slice S3): the worker sends each agent line's speech-to-text, model first-token and speech
first-byte split, and the gap from the end of the caller's turn to the first audio, with the transcript post; call-state
keeps them on the line and serves them on the staff detail as `turns`. Numbers only, never text."""
import asyncio
import json

import httpx
import pytest

from synapse.callstate.transcript import add_line, turns
from synapse.workers.common import CallStateClient, turn_timings
from test_callstate_staff_wiring import H, build, new, w

TIMINGS = {"end_of_turn_s": 0.7, "first_audio_s": 1.25, "stt_s": [0.31], "llm_ttft_s": [0.8, 0.4], "tts_ttfb_s": [0.12]}
TOKENS = {"input_tokens": 9, "cache_read_tokens": 4, "cache_creation_tokens": 0}
COST = {"cost_usd": 0.004213}
NEWER = {"tools": [], "output_tokens": None, "model": None, "memory_reads": None, "memory_sources": []}  # what call-state serves for a turn that sent none of them
NO_TOKENS = {**dict.fromkeys([*TOKENS, *COST]), **NEWER}


# ---------- worker: the wire shape


def test_turn_timings_picks_the_split_from_the_evidence_and_drops_the_no_output_sentinel():
    evidence = {"model_requests": 3, "model_ttft": [0.8, -1.0, 0.4], "model_cancelled": 1, **TOKENS,
                "tts_ttfb_s": [0.12], "stt_s": [0.31],
                "tool_s": {"list_cards": [0.2]}, "call_s": {"record": [0.01]}, "first_audio_s": 1.25, "end_of_turn_s": 0.7}
    assert turn_timings(evidence) == {**TIMINGS, **TOKENS}


def test_a_turn_with_no_model_request_sends_no_token_counts():  # a zero would read as measured
    assert set(turn_timings({"model_requests": 0, **TOKENS, **COST})) == {"stt_s", "llm_ttft_s", "tts_ttfb_s"}


@pytest.mark.parametrize("bad", [-0.1, float("nan"), float("inf"), 1001.0, 3, True, "0.1"])
def test_the_turns_cost_goes_with_its_tokens_and_a_bad_one_is_left_out(bad):
    assert turn_timings({"model_requests": 1, **TOKENS, **COST}) == {"stt_s": [], "llm_ttft_s": [], "tts_ttfb_s": [], **TOKENS, **COST}
    got = turn_timings({"model_requests": 1, **TOKENS, "cost_usd": bad})
    assert "cost_usd" not in got
    from synapse.callstate.transcript_routes import Timings
    Timings.model_validate(got)


def test_an_old_call_state_that_refuses_the_cost_gets_the_line_again_without_it():
    seen = []

    def old(request):
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(422 if "cost_usd" in body.get("timings", {}) else 204)

    async def go():
        c = CallStateClient("c1", "tok", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(old))
        try:
            return await c.transcript("agent", "hello", timings={**TIMINGS, **COST})
        finally:
            await c.aclose()
    assert asyncio.run(go()) is not None
    assert len(seen) == 2 and seen[1]["timings"] == TIMINGS and seen[1]["text"] == "hello"


@pytest.mark.parametrize("bad", [-1, 1.5, True, "9", 10**9])
def test_a_bad_token_count_is_left_out_and_the_rest_kept(bad):
    got = turn_timings({"model_requests": 1, **TOKENS, "input_tokens": bad})
    assert "input_tokens" not in got and got["cache_read_tokens"] == 4
    from synapse.callstate.transcript_routes import Timings
    Timings.model_validate(got)


@pytest.mark.parametrize("key", ["first_audio_s", "end_of_turn_s"])
@pytest.mark.parametrize("gap", [None, -0.5])
def test_a_missing_or_negative_gap_is_left_out(gap, key):
    evidence = {"model_ttft": [], "tts_ttfb_s": [], "stt_s": [], **({} if gap is None else {key: gap})}
    assert turn_timings(evidence) == {"stt_s": [], "llm_ttft_s": [], "tts_ttfb_s": []}


def test_turn_timings_is_total_so_a_bad_value_never_costs_the_line():
    evidence = {"stt_s": [-1.0, float("nan"), 0.2], "model_ttft": [float("inf"), 0.5], "tts_ttfb_s": [-0.1, 90000.0, 0.1],
                "first_audio_s": float("nan"), "end_of_turn_s": float("inf")}
    got = turn_timings(evidence)
    assert got == {"stt_s": [0.2], "llm_ttft_s": [0.5], "tts_ttfb_s": [0.1]}
    from synapse.callstate.transcript_routes import Timings
    Timings.model_validate(got)  # what the worker sends always passes the route's check


def _client(seen):
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(204)
    return CallStateClient("c1", "tok", agent="lost_card", base_url="http://x", transport=httpx.MockTransport(handler))


def test_the_transcript_post_carries_the_timings_only_when_given():
    seen = []

    async def go():
        c = _client(seen)
        try:
            await c.transcript("caller", "hi")
            await c.transcript("agent", "hello", timings=TIMINGS)
        finally:
            await c.aclose()
    asyncio.run(go())
    assert "timings" not in seen[0] and seen[1]["timings"] == TIMINGS


def test_the_entrypoint_takes_the_evidence_once_for_both_the_line_and_the_metrics_log(monkeypatch, caplog):
    import logging
    from types import SimpleNamespace

    from session_harness import fake_job_ctx
    from synapse.workers import agent

    async def go():
        ctx = fake_job_ctx(monkeypatch)
        ctx.job.metadata = json.dumps({"call_id": "c1", "worker_token": "t", "channel": "voice"})
        await agent.entrypoint(ctx)
        fire = ctx.session.handlers["conversation_item_added"]
        for n, role in enumerate(("user", "assistant")):
            fire(SimpleNamespace(item=SimpleNamespace(id=f"i{n}", type="message", role=role, text_content="words", metrics={})))
        await asyncio.sleep(0.05)
        return ctx.timings
    with caplog.at_level(logging.INFO, logger="synapse.workers"):
        got = asyncio.run(go())
    assert got[0] == ("caller", None)
    assert got[1][0] == "agent" and set(got[1][1]) == {"stt_s", "llm_ttft_s", "tts_ttfb_s"}
    logged = [json.loads(r.getMessage()) for r in caplog.records if '"turn_metrics"' in r.getMessage()]
    assert any(l["role"] == "assistant" and "model_requests" in l for l in logged)  # the same take reached the log line


# ---------- call-state: stored on the agent line, served as turns


def test_add_line_keeps_timings_on_a_final_agent_line_only():
    lines = []
    add_line(lines, "caller", "hi", 0, "2026-12-01T10:00:00Z", timings=TIMINGS)
    add_line(lines, "agent", "partial", 1, "2026-12-01T10:00:01Z", final=False, timings=TIMINGS)
    add_line(lines, "agent", "hello", 2, "2026-12-01T10:00:02Z", timings=TIMINGS)
    assert ["timings" in l for l in lines] == [False, False, True]
    assert turns(lines) == [{"seq": 2, "at": "2026-12-01T10:00:02Z", **TIMINGS, **NO_TOKENS}]


def test_turns_fills_a_missing_gap_and_missing_token_counts_with_none():
    lines = []
    add_line(lines, "agent", "hello", 0, "2026-12-01T10:00:02Z", timings={"stt_s": [], "llm_ttft_s": [0.5], "tts_ttfb_s": []})
    assert turns(lines) == [{"seq": 0, "at": "2026-12-01T10:00:02Z", "end_of_turn_s": None, "first_audio_s": None, "stt_s": [],
                             "llm_ttft_s": [0.5], "tts_ttfb_s": [], **NO_TOKENS}]


def _post(c, call, body):
    return c.post(f"/calls/{call['call_id']}/transcript", json=body, headers=w(call))


def test_the_route_stores_timings_and_the_staff_detail_serves_them_apart_from_the_transcript(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert _post(c, call, {"who": "caller", "text": "my card 4111 1111 1111 1111", "seq": 0}).status_code == 204
    assert _post(c, call, {"who": "agent", "text": "Let me check.", "seq": 1, "timings": {**TIMINGS, **TOKENS, **COST}}).status_code == 204
    d = c.get(f"/staff/calls/{call['call_id']}", headers=H).json()
    assert [{k: v for k, v in t.items() if k != "at"} for t in d["turns"]] == [{"seq": 1, **TIMINGS, **TOKENS, **COST, **NEWER}]
    assert all("timings" not in l for l in d["transcript"])  # the transcript view stays words only
    assert "4111" not in json.dumps(d["turns"])


def test_a_call_with_no_timed_line_serves_an_empty_list(tmp_path, monkeypatch):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert c.get(f"/staff/calls/{call['call_id']}", headers=H).json()["turns"] == []


@pytest.mark.parametrize("bad", [
    {**TIMINGS, "note": "my PIN is 4821"},  # text never rides in the timings
    {**TIMINGS, "stt_s": [0.1] * 9},  # more than the evidence keeps
    {**TIMINGS, "first_audio_s": -1},
    {**TIMINGS, "end_of_turn_s": -1},
    {**TIMINGS, "llm_ttft_s": ["0.5s"]},
    {**TIMINGS, "input_tokens": -1},
    {**TIMINGS, "cache_read_tokens": 1.5},
])
def test_a_bad_timings_object_is_refused(tmp_path, monkeypatch, bad):
    app, c, _ = build(tmp_path, monkeypatch)
    call = new(c, app)
    assert _post(c, call, {"who": "agent", "text": "ok", "seq": 0, "timings": bad}).status_code == 422
    assert app.state.calls[call["call_id"]]["transcript"] == []



def test_every_fixed_line_keeps_its_name_through_call_states_masked_staff_transcript():
    """Explain names a reply from the staff transcript, which call-state masks as it stores and serves it (add_line, view):
    each wording must still match its name. A fresh call id per line: a cue window one line opens must not mask the next."""
    import uuid
    from synapse.callstate.transcript import view
    from synapse.workers import lines
    said = [t for t in lines.fixed_lines() if t not in (*lines.FILLER, *lines.FILLER_FIRST)]
    said += [getattr(lines.CHAT, k) for k, v in vars(lines).items() if k.isupper() and isinstance(v, str) and v in said
             and isinstance(getattr(lines.CHAT, k, None), str)]
    lost = []
    for text in dict.fromkeys(said):
        stored = []
        add_line(stored, "agent", text, 0, "2026-12-01T10:00:00Z", call_id=uuid.uuid4().hex)
        if lines.line_id(view(stored)[0]["text"]) != lines.line_id(text):
            lost.append(lines.line_id(text))
    assert lost == []

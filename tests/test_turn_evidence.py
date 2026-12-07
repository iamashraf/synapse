"""What the next latency measurement needs, in the turn metrics line, with no caller or model text."""
import json
import logging
import re

import pytest
from types import SimpleNamespace

from fake_llm import call, say
from session_harness import END_OF_TURN_S, harness, lost_card_harness

from synapse.guard import mask_display, quote_untrusted
from synapse.workers.common import TurnEvidence, log_turn_metrics
from synapse.workers.lines import CONTINUE

LIST_OUTPUT = quote_untrusted("card-1: debit card ending 1111, active\ncard-2: credit card ending 2222, active", "tool_result")


def record(h, caplog):
    """Log a metrics line for every assistant message of the session as the entrypoint does, with the evidence."""
    h.evidence.attach(h.session)

    @h.session.on("conversation_item_added")
    def _(ev):
        if ev.item.type == "message" and ev.item.role == "assistant":
            log_turn_metrics(ev.item, "c1", "lost_card", None, h.evidence.take(ev.item))


def lines_of(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if '"turn_metrics"' in r.getMessage()]


def test_a_tool_turn_carries_every_request_each_ones_first_output_the_tool_time_and_the_first_audio(tmp_path, caplog):
    h = lost_card_harness(tmp_path, audio=0.2, responses=[
        call("my cards", "list_cards"), say(LIST_OUTPUT, "You have two cards.")])
    with caplog.at_level(logging.INFO):
        record(h, caplog)
        h.run("my cards")
    (line,) = lines_of(caplog)
    assert line["model_requests"] == 2 and len(line["model_ttft"]) == 2 and all(t >= 0 for t in line["model_ttft"])
    assert set(line["tool_s"]) == {"list_cards"} and len(line["tool_s"]["list_cards"]) == 1 and line["tool_s"]["list_cards"][0] >= 0
    assert "list_cards" in line["call_s"]
    assert line["tts_ttfb_s"] and line["first_audio_s"] >= 0 and line["model_cancelled"] == 0
    assert set(line) >= {"model_requests", "model_ttft", "model_cancelled", "tts_ttfb_s", "stt_s", "tool_s", "call_s", "first_audio_s"}
    assert line["end_of_turn_s"] == END_OF_TURN_S


def test_the_line_has_no_text_and_no_call_id_in_a_route_name(tmp_path, caplog):
    secret = "my PIN is 4821 and my cards please"
    h = lost_card_harness(tmp_path, audio=0.1, responses=[call(mask_display(secret), "list_cards"), say(LIST_OUTPUT, "You have two cards.")])
    with caplog.at_level(logging.INFO):
        record(h, caplog)
        h.run(secret)
    (line,) = lines_of(caplog)
    text = json.dumps(line)
    for word in ("4821", "PIN", "two cards", "debit", h.call_id):
        assert word not in text.replace(f'"call_id": "{"c1"}"', "")
    names = set(line["tool_s"]) | set(line["call_s"])
    assert all(re.fullmatch(r"[a-z_]{1,32}", n) for n in names)
    values = [v for k in ("model_ttft", "tts_ttfb_s", "stt_s") for v in line[k]] + [v for d in (line["tool_s"], line["call_s"]) for vs in d.values() for v in vs]
    assert all(isinstance(v, int | float) for v in values)


def test_the_handoff_records_its_service_calls_and_the_first_audio_is_on_the_first_line_only(tmp_path, caplog):
    h = harness(tmp_path, verified=True, audio=0.1, responses=[call("go", "transfer", target="lost_card"), say(CONTINUE, "Ready.")])
    with caplog.at_level(logging.INFO):
        record(h, caplog)
        h.run("go")
    got = lines_of(caplog)
    assert len(got) >= 2
    assert {"handoff", "record", "joined"} <= set(got[0]["call_s"]) | set(got[1]["call_s"])
    first = [g for g in got if "first_audio_s" in g]
    assert len(first) == 1 and first[0] is got[0]
    assert "transfer" in got[0]["tool_s"]


def test_a_line_is_attached_to_the_assistant_message_and_the_evidence_starts_again(tmp_path, caplog):
    e = TurnEvidence()
    e.tool("list_cards", 0.25)
    e.call("record", 0.004)
    e.turn_ended()
    out = e.take(SimpleNamespace(metrics={"started_speaking_at": e.turn_ended_at + 1.5}))
    assert out["tool_s"] == {"list_cards": [0.25]} and out["call_s"] == {"record": [0.004]} and out["first_audio_s"] == 1.5
    again = e.take(SimpleNamespace(metrics={"started_speaking_at": 5.0}))
    assert again["tool_s"] == {} and again["call_s"] == {} and "first_audio_s" not in again and again["model_requests"] == 0


def test_a_spoken_turn_hands_the_hook_its_end_of_turn_delay():
    """The library contract the worker reads: in a real session the caller's message has its end_of_turn_delay
    before on_user_turn_completed runs (where base.py and confirm.py call turn_ended)."""
    import virtual_clock
    from voice_session import Speech, run_voice_session

    from livekit.agents import Agent

    e = TurnEvidence()

    class Host(Agent):
        async def on_user_turn_completed(self, turn_ctx, new_message):
            e.turn_ended(new_message)

    virtual_clock.run(run_voice_session(Host(instructions="plain"), [Speech("what are your hours", 0.2, 0.8)], settle=3.0))
    assert e.end_of_turn is not None and 0 <= e.end_of_turn < 3.0


def test_the_end_of_turn_delay_rides_on_the_first_line_after_the_turn_only():
    e = TurnEvidence()
    e.turn_ended(SimpleNamespace(metrics={"end_of_turn_delay": 0.7123}))
    assert e.take(SimpleNamespace(metrics={}))["end_of_turn_s"] == 0.712
    assert "end_of_turn_s" not in e.take(SimpleNamespace(metrics={}))
    for message in (None, SimpleNamespace(metrics=None), SimpleNamespace(metrics={"end_of_turn_delay": "0.5"})):
        e.turn_ended(message)
        assert "end_of_turn_s" not in e.take(SimpleNamespace(metrics={}))


def test_the_library_metrics_are_read_by_type_and_a_cancelled_request_is_counted():
    e = TurnEvidence()
    e._metric(SimpleNamespace(type="llm_metrics", ttft=0.6234, cancelled=False))
    e._metric(SimpleNamespace(type="llm_metrics", ttft=-1.0, cancelled=True))
    e._metric(SimpleNamespace(type="stt_metrics", duration=0.31))
    e._metric(SimpleNamespace(type="tts_metrics", ttfb=0.4))
    e._metric(SimpleNamespace(type="vad_metrics"))
    out = e.take(SimpleNamespace(metrics={}))
    assert out["model_ttft"] == [0.623, -1.0] and out["model_cancelled"] == 1 and out["stt_s"] == [0.31] and out["tts_ttfb_s"] == [0.4]


def test_each_model_request_is_costed_by_its_model_and_the_summary_is_logged(caplog):
    from synapse.usage import log_usage_summary
    e = TurnEvidence()
    llm = SimpleNamespace(model="claude-sonnet-5-5", on=lambda *a: None)
    e.attach(SimpleNamespace(llm=llm))
    e._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=1_000_000,
                              prompt_cached_tokens=0, cache_creation_tokens=0, completion_tokens=1_000_000))
    assert e.ledger.cost_usd("voice") == pytest.approx(12.0)
    with caplog.at_level(logging.INFO):
        assert log_usage_summary(e.ledger, "c1", None, logging.getLogger("t"), service="agent")["total"]["cost_usd"] == pytest.approx(12.0)


def test_the_lists_are_bounded_and_the_rest_counted():
    e = TurnEvidence()
    for _ in range(TurnEvidence.MAX + 3):
        e._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False))
    out = e.take(SimpleNamespace(metrics={}))
    assert len(out["model_ttft"]) == TurnEvidence.MAX and out["model_requests"] == TurnEvidence.MAX + 3


def test_a_route_that_is_not_a_plain_name_is_filed_as_other():
    e = TurnEvidence()
    e.call("ab" * 16 + "-1", 0.1)
    assert list(e.take(SimpleNamespace(metrics={}))["call_s"]) == ["other"]


def test_the_entrypoint_adds_the_evidence_to_assistant_lines_only(monkeypatch, caplog):
    import asyncio

    from session_harness import fake_job_ctx

    from synapse.workers import agent
    ctx = fake_job_ctx(monkeypatch)
    asyncio.run(agent.entrypoint(ctx))
    h = ctx.session.handlers
    item = lambda role: SimpleNamespace(item=SimpleNamespace(id=f"item_{role}", type="message", role=role, text_content="hello", metrics={}))  # noqa: E731
    with caplog.at_level(logging.INFO):
        h["conversation_item_added"](item("user"))
        h["conversation_item_added"](item("assistant"))
    user, assistant = lines_of(caplog)
    assert "model_requests" not in user and assistant["model_requests"] == 0 and assistant["tool_s"] == {}


def test_timing_a_tool_leaves_what_the_model_is_told_about_it_unchanged():
    """Tool names, descriptions and parameters are model input: pinned here."""
    from livekit.agents.llm import ToolContext

    from synapse.workers.front_door import FrontDoor
    from synapse.workers.lost_card import LostCard
    got = {cls.__name__: {t["function"]["name"]: (t["function"]["description"].split("\n")[0], sorted(t["function"]["parameters"]["properties"]))
                          for t in ToolContext(cls(instructions="x").tools).parse_function_tools("openai")} for cls in (FrontDoor, LostCard)}
    assert got["FrontDoor"] == {"end_call": ("Call this when the caller says they have nothing more and want to finish the call. The first call asks the caller for brief feedback; the system speaks it. After they answer or decline, call it again: the system says goodbye and ends the call. If they raise a new request instead, help them and do not call it. Say nothing yourself when you call it.", []),
                                "check_verification":("Check how far the caller has verified. Returns only unverified, voice_verified or strong_verified.", []),
                                "forget_me": ('Call when the caller asks to delete their saved data or their voice profile. Use scope voice for "forget my voice", "delete my voiceprint", "stop recognising my voice" (deletes only the voice profile and the consent to it). Use scope everything for "forget me" (deletes the saved data from earlier calls and the voice profile). Both ask for a spoken yes first.', ["scope"]),
                                "transfer": ("Hand the caller to another team: a team name from your Tools section, or front_door for the main menu.", ["reason", "target"]),
                                "verify_caller": ("Verify the caller. Call it when a transfer was refused because the caller must verify first. Use level voice", ["level"])}
    assert got["LostCard"]["list_cards"] == ("List the caller's cards.", []) and got["LostCard"]["request_freeze"][1] == ["card"]
    assert got["LostCard"]["recall_memory"][1] == ["query"] and got["LostCard"]["transfer"][1] == ["reason", "target"]


def test_each_end_of_turn_prediction_is_logged_with_numbers_only(caplog):
    """The SDK keeps the per-turn end-of-turn score in a DEBUG line and an internal hook; the worker logs it at INFO so the
    turns that waited the long endpointing delay (probability under the threshold) can be counted from the log."""
    from livekit.agents.voice.agent_activity import AgentActivity
    from livekit.agents.voice.events import EotPredictionEvent

    from synapse.workers.common import log_eot_predictions

    seen = []
    original = AgentActivity.on_eot_prediction
    try:
        AgentActivity.on_eot_prediction = lambda self, ev: seen.append(ev)
        log_eot_predictions()
        log_eot_predictions()
        act = SimpleNamespace(_session=SimpleNamespace(userdata=SimpleNamespace(call_id="c1")))
        ev = EotPredictionEvent(probability=0.2, threshold=0.36, inference_duration=0.012, delay=0.41)
        caplog.set_level("INFO", logger="synapse.workers.common")
        AgentActivity.on_eot_prediction(act, ev)
        AgentActivity.on_eot_prediction(SimpleNamespace(), ev)
    finally:
        AgentActivity.on_eot_prediction = original
    assert seen == [ev, ev]
    lines = [json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith('{"event": "eot_prediction"')]
    assert lines[0] == {"event": "eot_prediction", "call_id": "c1", "probability": 0.2, "threshold": 0.36, "long_wait": True,
                        "delay_s": 0.41, "inference_s": 0.012}
    assert len(lines) == 2 and lines[1]["call_id"] is None


def _request(e, tokens=1_000_000):
    e._metric(SimpleNamespace(type="llm_metrics", ttft=0.5, cancelled=False, prompt_tokens=tokens,
                              prompt_cached_tokens=0, cache_creation_tokens=0, completion_tokens=tokens))


def test_a_turn_carries_the_voice_models_cost_of_its_own_requests_only():
    e = TurnEvidence()
    e.attach(SimpleNamespace(llm=SimpleNamespace(model="claude-sonnet-5-5", on=lambda *a: None)))
    _request(e)
    _request(e)
    assert e.take(SimpleNamespace(metrics={}))["cost_usd"] == pytest.approx(24.0)
    _request(e, 500_000)
    assert e.take(SimpleNamespace(metrics={}))["cost_usd"] == pytest.approx(6.0)
    assert "cost_usd" not in e.take(SimpleNamespace(metrics={}))


def test_an_unpriced_request_leaves_the_turn_unpriced_not_free():
    e = TurnEvidence()
    e.attach(SimpleNamespace(llm=SimpleNamespace(model="claude-sonnet-5-5", on=lambda *a: None)))
    _request(e)
    e.model = "a-model-with-no-price"
    _request(e)
    assert "cost_usd" not in e.take(SimpleNamespace(metrics={}))


def test_a_fixed_line_is_named_on_the_metrics_line_and_a_generated_reply_is_not(caplog):
    from synapse.workers import lines
    with caplog.at_level(logging.INFO):
        log_turn_metrics(SimpleNamespace(role="assistant", metrics={}, text_content=lines.TOOL_UNAVAILABLE), "c1", "lost_card",
                         {"llm_deadline": 0}, {})
        log_turn_metrics(SimpleNamespace(role="assistant", metrics={}, text_content="Your card is on its way."), "c1", "lost_card", None, {})
        log_turn_metrics(SimpleNamespace(role="user", metrics={}, text_content=lines.TOOL_UNAVAILABLE), "c1", "lost_card", None, None)
    assert [l.get("line") for l in lines_of(caplog)] == ["tool_unavailable", None, None]


def test_every_fixed_line_has_a_name_in_both_wordings_and_fillers_and_the_model_have_none():
    from synapse.workers import lines
    named = {lines.line_id(t) for t in lines.fixed_lines() if t not in (*lines.FILLER, *lines.FILLER_FIRST)}
    assert None not in named and all(re.fullmatch(r"[a-z_]{1,40}", n) for n in named)
    assert lines.line_id(lines.MODEL_TROUBLE) == lines.line_id(lines.CHAT.MODEL_TROUBLE) == "model_trouble"
    assert lines.line_id(lines.transfer_line("lost_card")) == "transfer"
    assert lines.line_id(lines.FILLER[0]) is None and lines.line_id("Sure, I can help.") is None and lines.line_id(None) is None


def test_every_call_state_request_reports_the_calls_model_spend_so_far():
    """X-Synapse-Cost: the ledger's total in USD (0 on a local model, priced free); an unpriced model sends none."""
    import asyncio
    import httpx
    from synapse.workers.common import CallStateClient
    seen = []
    ev = TurnEvidence()

    def unpriced(agent=None):
        raise KeyError("unpriced")

    async def run():
        client = CallStateClient("c1", "t", agent="lost_card", base_url="http://cs", evidence=ev,
                                 transport=httpx.MockTransport(lambda r: seen.append(r.headers.get("X-Synapse-Cost")) or httpx.Response(200, json={})))
        await client._call("GET", "flow")
        ev.ledger.cost_usd = lambda agent=None: 0.0123456789
        await client._call("GET", "flow")
        ev.ledger.cost_usd = unpriced
        await client._call("GET", "flow")
        await client.aclose()
    asyncio.run(run())
    assert seen == ["0.000000", "0.012346", None]

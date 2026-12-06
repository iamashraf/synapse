"""Grounding on the caller's chat: the knowledge worker attaches it to the agent line; call-state masks and carries it
on that one line only (chat SSE); a call never sees another call's."""
import json

from knowledge_fakes import psg
from test_callstate_chat_stream import end, messages, new_call, say, stream
from test_callstate_store import client, make_app
from test_knowledge_agents import Q, SWIFT, kharness, ok, say as llm_say, NOT_IN_CONTEXT
from synapse.callstate.transcript import add_line, view

G = {"status": "answered", "gate_score": 0.9, "sources": [
    {"passage_id": "fees#2", "document": "International payment fees", "heading_path": "International payment fees > SWIFT", "effective_date": "2026-01-01"}]}


def post(app, call, seq, who, text, grounding=None):
    body = {"who": who, "text": text, "seq": seq, **({"grounding": grounding} if grounding is not None else {})}
    return client(app).post(f"/calls/{call['call_id']}/transcript", json=body, headers={"Authorization": f"Bearer {call['worker_token']}"})


# 1. worker
def test_grounded_answer_yields_grounding_with_cited_ids_and_gate_score(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, channel="chat", responses=[llm_say(Q, "A SWIFT payment costs £15 [1].")])
    h.run(Q)
    g = h.deps.grounding
    assert g["status"] == "answered" and g["gate_score"] == 0.9
    assert [s["passage_id"] for s in g["sources"]] == ["fees-international-payments#2"]
    assert set(g["sources"][0]) == {"passage_id", "document", "heading_path", "effective_date"}
    assert g["checks"] == {"citation": "pass", "figures": "pass", "advice": "pass", "currency": "pass"}


def test_below_floor_refusal_yields_refused_status_and_no_sources(tmp_path):
    h = kharness(tmp_path, knowledge={"who won the football last night": NOT_IN_CONTEXT}, channel="chat")
    h.run("who won the football last night")
    assert h.deps.grounding == {"status": "refused_below_floor", "gate_score": 0.1, "sources": [],
                                "checks": {"citation": "not_run", "figures": "not_run", "advice": "not_run", "currency": "not_run"}}


def test_no_retrieval_no_grounding(tmp_path):
    h = kharness(tmp_path, knowledge={Q: SWIFT}, channel="chat", responses=[llm_say(Q, "A SWIFT payment costs £15 [1].")])
    h.run(Q)
    h.deps.grounding = None
    h.run("thanks")  # an ack: nothing was retrieved for it
    assert h.deps.grounding is None


# 2. transcript line and SSE frame
def test_the_citation_is_on_the_staff_line_and_never_on_the_customer_frame(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    assert post(app, call, 1, "caller", "swift fee?").status_code == 204
    assert post(app, call, 2, "agent", "It is 15 pounds.", G).status_code == 204
    assert post(app, call, 3, "agent", "Anything else?").status_code == 204
    end(app, call)
    m = {d["seq"]: d for _, d in messages(stream(app, call).text)}
    assert all(set(d) == {"seq", "role", "text", "ts"} for d in m.values())  # the customer gets no citation on any line
    staff = view(app.state.ctx.fresh(call["call_id"])["transcript"])
    assert [bool(l.get("sources")) for l in staff] == [False, True, False]
    assert staff[1]["sources"] == [{k: v for k, v in G["sources"][0].items() if k != "passage_id"}]  # no passage_id or gate_score


def test_grounding_only_on_an_agent_line(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    post(app, call, 1, "caller", "hi", G)
    end(app, call)
    assert "grounding" not in messages(stream(app, call).text)[0][1]


def test_grounding_body_is_strict(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    assert post(app, call, 1, "agent", "x", {**G, "extra": 1}).status_code == 422
    assert post(app, call, 2, "agent", "x", {**G, "status": "bogus"}).status_code == 422
    assert post(app, call, 3, "agent", "x", {**G, "checks": {**CHECKS, "citation": "maybe"}}).status_code == 422
    assert post(app, call, 4, "agent", "x", {**G, "checks": {**CHECKS, "tone": "pass"}}).status_code == 422


CHECKS = {"citation": "pass", "figures": "fail", "advice": "pass", "currency": "not_run"}


def test_the_check_verdicts_are_kept_with_the_grounding(tmp_path):
    app = make_app(tmp_path)
    call = new_call(app)
    assert post(app, call, 1, "agent", "x", {**G, "checks": CHECKS}).status_code == 204
    assert app.state.calls[call["call_id"]]["transcript"][0]["grounding"]["checks"] == CHECKS


# 3. masking
def test_digit_run_in_a_grounding_string_is_masked_on_store_and_on_read(tmp_path):
    bad = {**G, "sources": [{**G["sources"][0], "document": "Plan 12345678 fees"}]}
    line = add_line([], "agent", "x", 1, "t", grounding=bad)
    assert "12345678" not in json.dumps(line["grounding"])
    assert "12345678" not in json.dumps(add_line([], "agent", "x", 1, "t", grounding={**G, "sources": [{**G["sources"][0], "effective_date": "12345678"}]}))
    app = make_app(tmp_path)
    call = new_call(app)
    post(app, call, 1, "agent", "x", bad)
    app.state.calls[call["call_id"]]["transcript"][0]["grounding"]["sources"][0]["heading_path"] = "4111111111111111"  # stored unmasked
    end(app, call)
    assert "12345678" not in stream(app, call).text and "4111" not in stream(app, call).text


# 5. isolation
def test_grounding_of_call_a_never_in_call_b(tmp_path):
    app = make_app(tmp_path)
    a, b = new_call(app), new_call(app)
    post(app, a, 1, "agent", "a answer", G)
    post(app, b, 1, "agent", "b answer")
    end(app, a)
    end(app, b)
    assert "sources" in view(app.state.ctx.fresh(a["call_id"])["transcript"])[0] and "sources" not in view(app.state.ctx.fresh(b["call_id"])["transcript"])[0]
    assert all("grounding" not in messages(stream(app, c).text)[0][1] for c in (a, b))

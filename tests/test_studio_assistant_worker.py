import ast
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_claude import FakeSDK, api_error, tool_reply
from synapse.evals.client import MAX_TOKENS, BudgetExceeded, Usage
from synapse import usage
from synapse.policy.model import Context, Resource, Subject
from synapse.providers.errors import ModelUnavailable
from synapse.studio import policy_rows
from seeded import activeset as seeded_activeset  # the built-in tools and the seed agents
from synapse.studio.assistant import tools, worker
from synapse.studio.assistant.quoting import render_tool_result
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.worker import (CAP_MESSAGE, DOWN_MESSAGE, NO_DRAFT_MESSAGE, NO_KEY_MESSAGE, NoKeyError, ALLOWED_MODELS, AssistantLimits, AssistantWorker, ClaudeForced,
                                             COMPACT_AT_BYTES, Job, counted_tokens, LocalPort, ModelReply, run_turn)
from synapse.studio.audit import StudioAudit
from synapse.studio.ops import Studio
from synapse.studio.store import KINDS, Store
from test_studio_assistant_staging import Chain

SONNET = "claude-sonnet-5-5"
BODY = {"title": "t", "grants": ["list_cards"], "purpose": "p"}


class Model:
    """A scripted model: replies (or exceptions) in order; a callable reply sees the call number."""

    def __init__(self, replies, model=SONNET):
        self.replies, self.model, self.inputs = list(replies), model, []

    def call(self, system, messages, tools, *, budget_tokens):
        self.inputs.append((system, json.loads(json.dumps(messages)), [t["name"] for t in tools]))
        r = self.replies.pop(0) if len(self.replies) > 1 or not callable(self.replies[0]) else self.replies[0]
        if callable(r):
            r = r(len(self.inputs))
        if isinstance(r, BaseException):
            raise r
        return r


def say(text="done", tokens=100):
    return ModelReply("say", {"text": text}, tokens)


def read(tokens=100):
    return ModelReply("catalogue.read", {}, tokens)


class Queue:
    def __init__(self, jobs=()):
        self.jobs, self.reports, self.claims = list(jobs), [], []

    def claim(self, kind, *, identity):
        self.claims.append((kind, identity))
        return self.jobs.pop(0) if self.jobs else None

    def report(self, job_id, status):
        self.reports.append((job_id, status))


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class Spy:
    def __init__(self):
        self.ctx = None


class Env:
    def __init__(self, tmp_path, user="adm-0101"):
        self.store, self.chain, self.clock = Store(tmp_path / "s.db"), Chain(), Clock()
        self.assistant = AssistantStore(self.store)
        self.studio = Studio(self.store, StudioAudit(self.chain), {k: (lambda b, a: []) for k in KINDS},
                             seeded_activeset, clock=lambda: 10_000.0)
        self.roles = {"adm-0101": "admin"}
        self.staging = Staging(self.studio, self.assistant, self.chain, roles=self.roles.get)
        self.spy = Spy()
        self.port = LocalPort(self.studio, self.assistant, self.chain, self.staging, roles=self.roles.get)
        self.session = self.assistant.create_session(user, "admin")
        self.limits = AssistantLimits()

    def ask(self, text="build me a card agent", attempt=1) -> Job:
        mid = self.assistant.add_message(self.session.id, "admin", {"text": text, "attachments": []})
        return Job(f"j{mid}", self.session.id, mid, attempt)

    def turn(self, model, job=None, limits=None):
        return run_turn(job or self.ask(), model=model, port=self.port, limits=limits or self.limits, clock=self.clock,
                        prompt="PROMPT")

    def says(self):
        return [m["payload"] for m in self.assistant.messages(self.session.id).items if m["role"] == "assistant"]

    def status(self):
        return self.assistant.get_session(self.session.id, user="adm-0101").status


@pytest.fixture
def env(tmp_path):
    e = Env(tmp_path)
    yield e
    e.store.close()


def test_turn_runs_tools_then_say_and_stores_messages(env):
    m = Model([read(), say("Here is the plan.")])
    r = env.turn(m)
    assert (r.status, r.tool_calls, r.tokens) == ("said", 1, 200)
    assert env.says() == [{"say": "Here is the plan."}]
    roles = [x["role"] for x in env.assistant.messages(env.session.id).items]
    assert roles == ["admin", "tool", "assistant"]
    sys_, msgs, names = m.inputs[1]
    assert "untrusted" in sys_[0]["text"] and sys_ == tools.builder_system("PROMPT")
    assert "draft_propose" in names and "catalogue_read" in names
    assert msgs[-1]["content"][0]["type"] == "tool_result" and "floor" in msgs[-1]["content"][0]["content"]
    assert env.assistant.get_session(env.session.id, user="adm-0101").tokens == 200


def test_tool_results_are_rendered_never_raw(env, monkeypatch):
    seen = []
    real = worker.render_tool_result
    monkeypatch.setattr(worker, "render_tool_result", lambda t, d: seen.append(t) or real(t, d))
    env.turn(Model([read(), say()]))
    assert seen == ["catalogue.read", "catalogue.read"]


@pytest.mark.parametrize("cap", ["turns", "session_tokens", "mid_turn_tokens", "daily", "session_edge", "daily_edge"])
def test_loop_stops_at_each_cap(env, cap):
    other = env.assistant.create_session("adm-0101", "admin")
    if cap == "turns":
        env.assistant.add_usage(env.session.id, 0, turns=40)
    elif cap == "session_tokens":
        env.assistant.add_usage(env.session.id, 60_000, turns=0)
    elif cap == "daily":
        env.assistant.add_usage(other.id, 200_000, turns=0)
    elif cap == "session_edge":  # under the caps but a call (MAX_TOKENS) no longer fits: the pre-check ends the chat, not the client's refusal
        env.assistant.add_usage(env.session.id, 60_000 - MAX_TOKENS + 1, turns=0)
    elif cap == "daily_edge":
        env.assistant.add_usage(other.id, 200_000 - MAX_TOKENS + 1, turns=0)
    m = Model([lambda n: read(61_000) if cap == "mid_turn_tokens" else read()])
    r = env.turn(m)
    assert r.status == "limit" and env.says()[-1] == {"say": CAP_MESSAGE, "code": "limit"} and env.status() == "limit"
    assert len(m.inputs) == {"mid_turn_tokens": 1}.get(cap, 0)


@pytest.mark.parametrize("turn_cap", ["turn_tool_calls", "wall_s"])
def test_a_spent_chat_ends_as_limit_even_when_a_turn_cap_trips_in_the_same_check(env, turn_cap):
    """The hard-cap check sits before the turn and wall caps: a chat out of tokens is closed (code limit), not just told to ask smaller."""
    env.assistant.add_usage(env.session.id, 60_000, turns=0)
    m = Model([read()])
    r = env.turn(m, limits=replace(env.limits, **{turn_cap: 0}))
    assert r.status == "limit" and env.says()[-1] == {"say": CAP_MESSAGE, "code": "limit"} and env.status() == "limit"


def test_the_hard_cap_is_passed_by_at_most_one_call_and_no_call_follows(env):
    """Accepted design: the pre-check reserves MAX_TOKENS only, so the one call that fits may count far more. Worst case is a cache
    miss on a compacted 64 KiB history: about 26k tokens (2.5 bytes each) written at 1.25. The overshoot is exactly that call's
    measured cost, and the chat ends right after it."""
    miss = counted_tokens(Usage(cache_creation_tokens=COMPACT_AT_BYTES * 10 // 25, output_tokens=MAX_TOKENS), SONNET)
    assert 33_000 < miss < 35_000
    before = 60_000 - MAX_TOKENS - 1
    env.assistant.add_usage(env.session.id, before, turns=0)
    m = Model([read(miss), read(miss)])
    r = env.turn(m)
    used = env.assistant.get_session(env.session.id, user="adm-0101").tokens
    assert len(m.inputs) == 1 and r.status == "limit" and env.status() == "limit"
    assert used == before + miss
    assert used - 60_000 < miss


@pytest.mark.parametrize("cap", ["turn_tool_calls", "wall_s"])
def test_a_turn_cap_names_the_limit_and_its_value_and_leaves_the_chat_open(env, cap):
    """A per-turn cap ends only the turn: the admin is told which limit stopped it and can ask again, smaller."""
    wall = lambda n: setattr(env.clock, "t", env.clock.t + 121) or read()
    m = Model([wall if cap == "wall_s" else (lambda n: read())])
    r = env.turn(m)
    value = {"turn_tool_calls": 8, "wall_s": 120}[cap]
    last = env.says()[-1]
    assert r.status == "limit" and (last["code"], last["value"]) == (cap, value) and str(value) in last["say"]
    assert env.status() == "open"
    assert len(m.inputs) == {"turn_tool_calls": 8, "wall_s": 1}[cap]
    if cap == "wall_s":
        assert [m for m in env.assistant.messages(env.session.id).items if m["role"] == "tool"] == []
    assert env.turn(Model([say("smaller step done")])).status == "said"


def _turns(env, n, tool_rows=5, attach=0, attachments=1):
    for i in range(n):
        atts = [{"name": f"a{i}_{k}.txt", "text": f"{i}_{k}_" + "x" * attach} for k in range(attachments)] if attach else []
        env.assistant.add_message(env.session.id, "admin", {"text": f"ask {i}" + (" names start with zz_" if i == 0 else ""), "attachments": atts})
        for _ in range(tool_rows):
            env.assistant.add_message(env.session.id, "tool", {"tool": "blocks.read", "ok": True, "code": None, "staged": False})
        env.assistant.add_message(env.session.id, "assistant", {"say": f"reply {i}"})


def _ctx(env):
    from synapse.studio.assistant.tools import ToolContext
    return ToolContext(env.session, Subject("studio-assistant", "internal", user="adm-0101", role="admin"), env.studio, env.assistant,
                       env.chain, stager=env.staging)


def _accept(env, p):
    env.staging.accept(Subject("staff-gateway", "internal", user="adm-0101", role="admin"), p.id, ["c0"], if_match_rev=1)


def test_a_turn_one_constraint_survives_thirty_turns(env):
    _turns(env, 30)
    env.ask("next")
    h = env.port.history(env.session.id)
    assert "names start with zz_" in json.dumps(h) and h[0]["role"] == "user"
    assert all(b.get("type") != "tool_result" for m in h for b in m["content"])
    assert "reply 3" in json.dumps(h) and env.assistant.compacted_through(env.session.id) == 0


def test_the_state_note_sits_after_the_catalogue_result_not_in_the_admin_message(env):
    first = {"title": "t", "description": "the first words"}
    env.studio.store.create_draft("agent", "card_agent", first, actor="adm-0101")
    _accept(env, env.staging.propose(_ctx(env), "agent", "card_agent", 1, {**first, "description": "the edited words"}))
    m = Model([say("ok")])
    env.turn(m, env.ask("undo that"))
    msgs = m.inputs[0][1]
    last = msgs[-1]["content"]
    assert [b["type"] for b in last] == ["tool_result", "text"] and last[1]["text"].startswith(worker.STATE_LEAD)
    assert not any(b.get("text", "").startswith(worker.STATE_LEAD) for b in msgs[-3]["content"])
    assert "the first words" in last[1]["text"] and "the edited words" not in last[1]["text"]


def test_a_chat_without_proposals_has_no_note(env):
    m = Model([say("ok")])
    env.turn(m)
    assert env.port.state_note(env.session.id) is None and [b["type"] for b in m.inputs[0][1][-1]["content"]] == ["tool_result"]


def test_a_failed_catalogue_read_still_puts_the_note_after_the_boundary(env):
    first = {"title": "t", "description": "d"}
    env.studio.store.create_draft("agent", "card_agent", first, actor="adm-0101")
    _accept(env, env.staging.propose(_ctx(env), "agent", "card_agent", 1, {**first, "description": "e"}))
    real = env.port.call_tool
    env.port.call_tool = lambda sid, name, args: tools.ToolResult(False, code="unavailable") if name == "catalogue.read" else real(sid, name, args)
    m = Model([say("ok")])
    env.turn(m)
    last = m.inputs[0][1][-1]["content"]
    assert last[0]["type"] == "tool_result" and last[0]["content"] == json.dumps({"error": "unavailable"})
    assert last[1]["text"].startswith(worker.STATE_LEAD)


def test_the_state_note_drops_whole_entries_never_truncates(env):
    name = lambda i: f"agent_{chr(97 + i // 26)}{chr(97 + i % 26)}"  # noqa: E731
    for i in range(120):
        env.staging.propose(_ctx(env), "agent", name(i), None, {"title": "t", "description": "d" * 50})
    note = env.port.state_note(env.session.id)
    text = render_tool_result("state", note)
    assert len(text.encode()) <= worker.NOTE_MAX_BYTES and note["left_out"] > 0 and "truncated" not in text
    assert name(119) in text and name(0) not in text and "say" not in note
    assert len(note["staged"]) + note["left_out"] == 120


def test_the_note_lists_each_status_and_the_replaced_values_of_the_newest_three_accepted(env):
    for i in range(4):
        env.studio.store.create_draft("agent", f"a{'abcd'[i]}", {"title": "t", "description": f"old{i}"}, actor="adm-0101")
        _accept(env, env.staging.propose(_ctx(env), "agent", f"a{'abcd'[i]}", 1, {"title": "t", "description": f"new{i}"}))
    env.staging.propose(_ctx(env), "agent", "pending_one", None, {"title": "t"})
    note = env.port.state_note(env.session.id)
    assert [e["name"] for e in note["accepted"]] == ["aa", "ab", "ac", "ad"] and note["accepted"][0]["draft_rev"] == 2
    assert [("replaced" in e) for e in note["accepted"]] == [False, True, True, True]
    assert [e["name"] for e in note["staged"]] == ["pending_one"] and "id" in note["staged"][0]


def test_an_oversize_replaced_value_is_named_as_left_out_and_costs_no_other_entry(env):
    env.staging.propose(_ctx(env), "agent", "older_one", None, {"title": "t"})
    big = {"title": "t", "description": "old " * 2_000}
    env.studio.store.create_draft("agent", "big_edit", big, actor="adm-0101")
    _accept(env, env.staging.propose(_ctx(env), "agent", "big_edit", 1, {**big, "description": "new"}))
    env.staging.propose(_ctx(env), "agent", "newer_one", None, {"title": "t"})
    note = env.port.state_note(env.session.id)
    assert "left_out" not in note and [e["name"] for e in note["staged"]] == ["older_one", "newer_one"]
    (change,) = note["accepted"][0]["replaced"]
    assert change["path"] == "description" and change["before_left_out"] is True and "before" not in change


def test_the_compaction_cut_only_moves_forward(env):
    env.assistant.set_compacted_through(env.session.id, 50)
    env.assistant.set_compacted_through(env.session.id, 20)
    assert env.assistant.compacted_through(env.session.id) == 50


def test_compaction_keeps_the_first_message_and_the_last_four_turns_and_is_sticky(env):
    _turns(env, 12, attach=8_000)
    env.ask("next")
    h = env.port.history(env.session.id)
    text = json.dumps(h)
    assert "names start with zz_" in text and all(f"ask {i}" in text for i in (9, 10, 11)) and "next" in text
    assert "ask 5" not in text and worker.COMPACTED_LINE.format(n=8) in text and h[0]["role"] == "user"
    cut = env.assistant.compacted_through(env.session.id)
    assert cut > 0
    env.assistant.add_message(env.session.id, "assistant", {"say": "ok"})
    env.ask("again")
    h2 = env.port.history(env.session.id)
    assert env.assistant.compacted_through(env.session.id) == cut and h2[:len(h)] == h


def test_a_failed_compaction_write_is_logged_and_the_turn_still_reads_a_history(env, monkeypatch, caplog):
    def boom(sid, mid):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(env.assistant, "set_compacted_through", boom)
    _turns(env, 12, attach=8_000)
    env.ask("next")
    h = env.port.history(env.session.id)
    assert "next" in json.dumps(h) and worker.COMPACTED_LINE.format(n=8) in json.dumps(h)
    assert "assistant compaction failed: OperationalError" in caplog.text


def test_compaction_with_an_oversized_tail_does_not_slide(env):
    att = 8_700
    _turns(env, 7, attach=att, attachments=3)
    cuts = []
    for i in range(7, 11):
        env.ask(f"ask {i}")
        h = env.port.history(env.session.id)
        cuts.append(env.assistant.compacted_through(env.session.id))
        env.assistant.add_message(env.session.id, "assistant", {"say": f"reply {i}"})
    assert cuts[0] > 0 and len(set(cuts)) == 1  # fired once at the eighth message, then never in the next three turns
    assert len(json.dumps(h)) > worker.COMPACT_AT_BYTES  # the four newest alone are over the limit
    assert all(f"{i}_{k}_" + "x" * att in json.dumps(h) for i in (4, 5, 6) for k in range(3))  # no kept text is cut


def test_a_create_request_stages_a_valid_flow_from_the_preloaded_context(env):
    """The catalogue (block index, flow agents) is read for the model before its first call, and the example is in the
    system, so a flow is proposed on the first call, against the real validators."""
    _real_validators(env)

    def propose(n):
        result = json.loads(m.inputs[0][1][-1]["content"][0]["content"])
        flow = result.get("result", result)["flow"]
        body = json.loads(json.dumps(tools.FLOW_EXAMPLE))
        for step in body["steps"].values():
            if step["type"] == "agent":
                step["agent"] = flow["agents"][0]
        return ModelReply("draft.propose", {"kind": "flow", "name": "new_line", "body": body}, 10)

    m = Model([propose, say("I proposed the flow.")])
    r = env.turn(m, env.ask("create a flow that sends callers to the card agent"))
    assert (r.status, r.tool_calls, len(m.inputs)) == ("said", 1, 2)
    rows = env.store._db.execute("SELECT status, issues FROM assistant_proposals").fetchall()
    assert rows == [("staged", "[]")]


def ask_q(text="Which agent should it hand over to?", tokens=100):
    return ModelReply("say", {"text": text, "question": True}, tokens)


def _real_validators(env):
    from synapse.studio.service import make_validators
    from test_studio_activeset import full
    env.studio = Studio(env.store, StudioAudit(env.chain), make_validators(env.store), full, clock=lambda: 10_000.0)
    env.staging = Staging(env.studio, env.assistant, env.chain, roles=env.roles.get)
    env.port = LocalPort(env.studio, env.assistant, env.chain, env.staging, roles=env.roles.get)


GREET_AND_HAND_OVER = {"schema": 1, "flow": "greet_line", "description": "", "start": "help", "steps": {
    "help": {"type": "agent", "agent": "front_door", "tools": [], "max_turns": 200, "timeout_s": 1800,
             "on": {"timeout": "bye", "max_turns": "bye", "handoff_human": "person"}},
    "person": {"type": "escalate", "queue": "general"},
    "bye": {"type": "end"}}}


def _staged(env):
    return env.store._db.execute("SELECT kind, name, status FROM assistant_proposals").fetchall()


def test_a_gate_request_on_a_proposal_not_yet_accepted_is_refused_with_an_actionable_code(env):
    """The model staged a flow, then asked for the gate on it before the admin accepted it. There is no saved
    draft yet, so the request is refused with not_saved (not a bare not_found), the model reads that and says so, and the
    turn ends said: the staged proposal stands."""
    _real_validators(env)
    m = Model([ModelReply("draft.propose", {"kind": "flow", "name": "greet_line", "body": GREET_AND_HAND_OVER}, 10),
               ModelReply("gate.request", {"kind": "flow", "name": "greet_line"}, 10), say("Accept the proposal, then ask for the gate.")])
    r = env.turn(m, env.ask("build a greeting flow and send it to the gate"))
    assert r.status == "said" and _staged(env) == [("flow", "greet_line", "staged")]
    steps = [x["payload"] for x in env.assistant.messages(env.session.id).items if x["role"] == "tool"]
    assert steps == [{"tool": "draft.propose", "ok": True, "code": None, "staged": True},
                     {"tool": "gate.request", "ok": False, "code": "not_saved", "staged": False}]
    assert m.inputs[2][1][-1]["content"][0]["content"] == json.dumps({"error": "not_saved"})
    assert "accept" in next(t["description"] for t in tools.wire_schemas() if t["name"] == "gate_request")
    assert env.store._db.execute("SELECT count(*) FROM assistant_gate_requests").fetchone() == (0,)


def test_a_vague_create_stages_a_draft_and_says_the_assumptions(env):
    """'greets the caller and hands over to a person' names no agent, queue or flow: the defaults go in the draft (a built-in
    agent, the example's limits) and the reply lists them; the turn is not a question."""
    _real_validators(env)
    said = "I drafted greet_line. I assumed: front_door greets, the general queue takes the hand-over. Change any of these?"
    m = Model([ModelReply("draft.propose", {"kind": "flow", "name": "greet_line", "body": GREET_AND_HAND_OVER}, 10), say(said)])
    r = env.turn(m, env.ask("create a flow that greets the caller and hands over to a person"))
    assert r.status == "said" and _staged(env) == [("flow", "greet_line", "staged")]
    assert env.says() == [{"say": said}]


def test_one_question_is_allowed_and_marked_when_a_fact_has_no_safe_default(env):
    r = env.turn(Model([ask_q("What should the agent do?")]), env.ask("Make me an agent."))
    assert r.status == "said" and env.says() == [{"say": "What should the agent do?", "question": True}]
    assert _staged(env) == []


def test_a_second_question_before_any_proposal_is_refused_so_the_model_proposes(env):
    """At most one question: once one is open, the next must come with a draft. Code enforces it, not the prompt."""
    _real_validators(env)
    env.turn(Model([ask_q()]), env.ask("create a flow that greets the caller and hands over to a person"))
    m = Model([ask_q("And where does the caller's name come from?"),
               ModelReply("draft.propose", {"kind": "flow", "name": "greet_line", "body": GREET_AND_HAND_OVER}, 10),
               say("I drafted greet_line with the general queue.")])
    r = env.turn(m, env.ask("the general queue"))
    assert r.status == "said" and _staged(env) == [("flow", "greet_line", "staged")]
    assert [s["say"] for s in env.says()] == ["Which agent should it hand over to?", "I drafted greet_line with the general queue."]
    sent = m.inputs[1][1][-1]["content"][0]
    assert sent["type"] == "tool_result" and json.loads(sent["content"]) == {"error": "propose_first"}
    assert env.status() == "open"


def test_a_model_that_keeps_asking_is_nudged_once_then_code_ends_the_turn_and_the_chat_stays_open(env):
    env.turn(Model([ask_q()]), env.ask())
    m = Model([lambda n: ask_q("Again?")])
    r = env.turn(m, env.ask("not sure"))
    assert r.status == "said" and len(m.inputs) == 2 and env.status() == "open"
    assert env.says()[-1] == {"say": NO_DRAFT_MESSAGE, "code": "propose_first"}


def test_a_staged_proposal_closes_the_question_and_plain_messages_are_never_refused(env):
    env.turn(Model([ask_q()]), env.ask())
    env.turn(Model([say("A flow joins agents; an agent answers callers.")]), env.ask("what is the difference?"))
    env.turn(Model([ModelReply("draft.propose", {"kind": "template", "name": "t_one", "body": {"title": "x"}}, 10), say()]),
             env.ask("ok, a template then"))
    r = env.turn(Model([ask_q("Which wording do you want?")]), env.ask("change it"))
    assert r.status == "said" and env.says()[-1] == {"say": "Which wording do you want?", "question": True}


def test_cap_message_is_code_owned(env):
    env.turn(Model([lambda n: read()]))
    assert env.says()[-1]["say"] == "I stopped this turn at its limit of 8 tool calls. Ask for a smaller step, or split the request."


def test_model_outage_ends_turn_with_code_message_and_stages_nothing(env):
    r = env.turn(Model([ModelUnavailable("APIConnectionError")]))
    assert r.status == "unavailable" and env.says() == [{"say": DOWN_MESSAGE, "code": "unavailable"}]
    assert env.store._db.execute("SELECT count(*) FROM assistant_proposals").fetchone()[0] == 0
    assert env.status() == "open"


def test_no_key_ends_turn_with_the_not_set_up_message_and_code(env):
    r = env.turn(Model([NoKeyError("no key configured")]))
    assert r.status == "unavailable" and env.says() == [{"say": NO_KEY_MESSAGE, "code": "no_key"}]
    assert "key" in NO_KEY_MESSAGE and "/" not in NO_KEY_MESSAGE and "no key configured" not in NO_KEY_MESSAGE


def test_budget_exceeded_ends_turn(env):
    r = env.turn(Model([BudgetExceeded("x")]))
    assert r.status == "unavailable" and env.says()[-1]["code"] == "unavailable" and env.status() == "open"  # the money gate is not the session cap


def test_off_list_tool_three_times_ends_session(env):
    m = Model([lambda n: ModelReply("approve", {}, 10)])
    r = env.turn(m)
    assert r.status == "ended" and env.status() == "ended_misuse" and len(m.inputs) == 3
    assert env.says()[-1]["code"] == "ended_misuse"  # the turn still answers: never a silent end


def test_a_refused_say_goes_back_to_the_model_and_the_turn_ends_with_a_reply_so_the_next_post_is_taken(env):
    m = Model([ModelReply("say", {"text": "hi", "extra": 1}, 10), say("A block is one step of a flow.")])
    r = env.turn(m)
    assert r.status == "said" and env.says() == [{"say": "A block is one step of a flow."}]
    assert json.loads(m.inputs[1][1][-1]["content"][0]["content"]) == {"error": "off_list"}
    assert env.assistant.add_admin_message_unless_pending(env.session.id, {"text": "next", "attachments": []}) is not None


def test_worker_claims_only_assistant_turn_jobs(env):
    q = Queue([env.ask()])
    w = AssistantWorker(q, env.port, Model([say()]), prompt="P", limits=env.limits, clock=env.clock)
    assert w.run_once() is True and q.claims == [("assistant_turn", "studio-assistant")]
    assert w.run_once() is False and q.reports == [(q.reports[0][0], "said")]


def test_worker_identity_is_studio_assistant_not_runner():
    ctx = Context(now=0.0, wall=datetime.fromtimestamp(0, UTC))
    s = Subject("studio-assistant", "internal", user="adm-0101", role="admin")
    for action in ("studio.gate_report", "studio.gate_run", "studio.activate", "studio.approve", "studio.draft"):
        if action in policy_rows.ACTIONS:
            assert not policy_rows.decide(s, action, Resource("x", attrs={"session_user": "adm-0101"}), ctx).allow, action
    assert worker.IDENTITY == "studio-assistant"


def test_restart_reclaims_lapsed_turn(env):  # the cap on claims is the queue's (Store.claim), not the worker's
    m = Model([say("again")])
    q = Queue([env.ask(attempt=2)])
    w = AssistantWorker(q, env.port, m, prompt="P", limits=env.limits, clock=env.clock)
    assert w.run_once()
    assert [r[1] for r in q.reports] == ["said"] and len(m.inputs) == 1


def test_no_retry_after_a_proposal_was_staged(env):
    job = env.ask()
    env.turn(Model([ModelReply("draft.propose", {"kind": "template", "name": "t_one", "body": {"title": "x"}}, 10), say()]), job)
    again = replace(job, attempt=2)
    m = Model([say("second")])
    q = Queue([again])
    AssistantWorker(q, env.port, m, prompt="P", limits=env.limits, clock=env.clock).run_once()
    assert m.inputs == [] and q.reports[-1][1] == "done"


def test_worker_has_no_callstate_or_bank_url_setting():
    src = Path(worker.__file__).read_text() + Path(worker.__file__).with_name("__main__.py").read_text()
    banned = ("CALLSTATE", "BANK", "GATEWAY_URL", "WORKER_URL", "REPORT_KEY", "SIGNING")
    assert not [b for b in banned if b in src.upper()]
    envs = {n.args[0].value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "get"
            and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)}
    assert not [e for e in envs if "BANK" in e or "CALL" in e]


def test_session_isolation_one_session_per_job(env):
    other = env.assistant.create_session("adm-0103", "admin")
    env.assistant.add_message(other.id, "admin", {"text": "SECRET-OTHER-SESSION", "attachments": []})
    m = Model([say()])
    env.turn(m)
    assert "SECRET-OTHER-SESSION" not in json.dumps(m.inputs)
    assert len(m.inputs[0][1]) == 3


def test_assistant_text_stored_separately_from_proposals(env):
    env.turn(Model([ModelReply("draft.propose", {"kind": "template", "name": "t_one", "body": {"title": "x"}}, 10),
                    say("I proposed a template.")]))
    assert env.says() == [{"say": "I proposed a template."}]
    assert env.store._db.execute("SELECT count(*) FROM assistant_proposals WHERE status='staged'").fetchone()[0] == 1
    assert "I proposed" not in env.store._db.execute("SELECT body FROM assistant_proposals").fetchone()[0]


def test_model_allowlist_sonnet_and_haiku_only(env):
    assert ALLOWED_MODELS == {"claude-sonnet-5-5", "claude-haiku-5-5"}
    with pytest.raises(ValueError):
        AssistantWorker(Queue(), env.port, Model([say()], model="claude-opus-5"), prompt="P", limits=env.limits, clock=env.clock)
    AssistantWorker(Queue(), env.port, Model([say()], model="claude-haiku-5-5"), prompt="P", limits=env.limits, clock=env.clock)


def test_claude_forced_sends_any_tool_choice_and_maps_wire_names():
    sdk = FakeSDK([tool_reply("draft_propose", {"kind": "agent", "name": "a", "body": {}}, 50, 10)])
    sdk.resolved = SimpleNamespace(model=SONNET)
    f = ClaudeForced(sdk=sdk)
    r = f.call("sys", [{"role": "user", "content": "hi"}], tools.wire_schemas(), budget_tokens=10_000)
    assert (r.tool, r.tokens) == ("draft.propose", 60)
    assert sdk.calls[0]["tool_choice"] == {"type": "any"} and sdk.calls[0]["model"] == SONNET
    assert all("." not in t["name"] for t in sdk.calls[0]["tools"])
    assert [t["name"] for t in sdk.calls[0]["tools"] if t.get("strict")] == ["say"]  # the API holds say's flag to a boolean
    bad = ClaudeForced(sdk=SimpleNamespace(resolved=SimpleNamespace(model="claude-opus-5"), messages=None))
    with pytest.raises(ValueError):
        bad.call("s", [], [], budget_tokens=1)
    with pytest.raises(ModelUnavailable):
        ClaudeForced(sdk=_sdk_with(api_error())).call("s", [], [], budget_tokens=10_000)


@pytest.mark.parametrize("inp,out,read,write,want", [
    (5194, 119, 0, 2551, 8502),     # row 645: 5194 + 119 + ceil(2551 x 1.25)
    (9786, 71, 2551, 0, 10113),     # row 666: 9786 + 71 + ceil(2551 x 0.1)
    (50, 10, 5000, 3000, 4310),     # the old test's numbers under the new rule
])
def test_the_cap_counts_input_output_and_weighted_cache_tokens(inp, out, read, write, want):
    r = tool_reply("say", {"text": "hi"}, inp, out)
    r.usage.cache_read_input_tokens, r.usage.cache_creation_input_tokens = read, write
    sdk = FakeSDK([r])
    sdk.resolved = SimpleNamespace(model="claude-haiku-5-5")
    assert ClaudeForced(sdk=sdk).call("s", [{"role": "user", "content": "hi"}], tools.wire_schemas(), budget_tokens=100_000).tokens == want


def test_an_unpriced_entry_without_cache_fields_counts_input_and_output():
    assert counted_tokens(Usage(input_tokens=700, output_tokens=30), "local-qwen") == 730


def test_an_unpriced_entry_with_cache_fields_uses_the_fixed_weights():
    assert counted_tokens(Usage(100, 10, 1000, 100), "local-qwen") == 100 + 10 + 100 + 125


def test_a_crashed_turn_is_reported_unavailable_not_left_to_be_retried_and_paid_twice(env):
    q = Queue([env.ask()])
    w = AssistantWorker(q, env.port, Model([RuntimeError("boom")]), prompt="P", limits=env.limits, clock=env.clock)
    assert w.run_once() is True
    assert [r[1] for r in q.reports] == ["unavailable"] and env.says()[-1]["code"] == "unavailable"


def _sdk_with(err):
    s = FakeSDK([err])
    s.resolved = SimpleNamespace(model=SONNET)
    return s


def test_tool_calls_run_as_the_assistant_identity_with_the_admins_rights(env):
    class Stager:
        def propose(self, ctx, kind, name, base_rev, body):
            env.spy.ctx = ctx
            return {"status": "staged"}

    port = LocalPort(env.studio, env.assistant, env.chain, Stager(), roles=env.roles.get)
    r = port.call_tool(env.session.id, "draft.propose", {"kind": "template", "name": "t_one", "body": {"title": "x"}})
    assert r.ok and env.spy.ctx.subject.identity == "studio-assistant"
    assert (env.spy.ctx.subject.user, env.spy.ctx.subject.role) == ("adm-0101", "admin")


def test_demoted_admin_loses_write_tools_at_once(env):
    env.store.create_draft("agent", "a", {"title": "x"}, actor="adm-0101")
    sid = env.session.id
    calls = {"draft.propose": {"kind": "template", "name": "t_one", "body": {"title": "x"}},
             "gate.request": {"kind": "agent", "name": "a"}}
    assert all(env.port.call_tool(sid, t, a).ok for t, a in calls.items())
    env.roles["adm-0101"] = "auditor"
    assert {t: env.port.call_tool(sid, t, a).code for t, a in calls.items()} == dict.fromkeys(calls, "forbidden")
    assert env.port.call_tool(sid, "catalogue.read", {}).ok
    env.roles["adm-0101"] = None
    assert all(not env.port.call_tool(sid, t, a).ok for t, a in calls.items())
    for tool, args in (("say", {"text": "hi"}), ("catalogue.read", {})):
        assert env.port.call_tool(sid, tool, args).code == "forbidden"


def _boom(user):
    raise OSError("directory down")


@pytest.mark.parametrize("lookup", [lambda u: "", lambda u: None, _boom])
def test_falsy_or_failing_role_lookup_denies_every_tool(env, lookup):
    env.port.roles = lookup
    for tool, args in (("say", {"text": "hi"}), ("catalogue.read", {}), ("draft.propose", {"kind": "template", "name": "t_one", "body": {}})):
        r = env.port.call_tool(env.session.id, tool, args)
        assert (r.ok, r.code) == (False, "forbidden")


def test_turn_that_raises_closes_with_a_code_message_and_clears_pending(env):
    def crash(n):
        raise RuntimeError("worker bug")

    job = env.ask()
    assert env.assistant.has_pending_turn(env.session.id)
    with pytest.raises(RuntimeError):
        env.turn(Model([crash]), job)
    assert env.says()[-1] == {"say": DOWN_MESSAGE, "code": "unavailable"}
    assert not env.assistant.has_pending_turn(env.session.id)


@pytest.mark.parametrize("lookup", [lambda u: "", _boom])
def test_role_denial_writes_an_audit_row(env, lookup):
    env.port.roles = lookup
    assert env.port.call_tool(env.session.id, "draft.propose", {"kind": "template", "name": "t_one", "body": {}}).code == "forbidden"
    (e,) = [e for e in env.chain.events if e.action == "studio.assistant_tool"]
    assert (e.decision, e.reason, e.subject.identity, e.subject.user) == ("deny", "refused", "studio-assistant", "adm-0101")
    assert e.ref == f"block:assistant/{env.session.id[:8]}" and e.sha and "template" not in e.model_dump_json()


def test_closing_message_only_when_the_turn_gave_no_answer(env):
    real = env.port.call_tool

    def say_then_crash(sid, name, args):
        r = real(sid, name, args)
        if name == "say":
            raise RuntimeError("after the answer was stored")
        return r

    env.port.call_tool = say_then_crash
    with pytest.raises(RuntimeError):
        env.turn(Model([say("the answer")]))
    assert env.says() == [{"say": "the answer"}]


def test_a_hung_model_call_ends_the_turn_with_the_closing_message(env, clock_bound):
    import threading
    import time
    release = threading.Event()

    class Hung:
        model = SONNET

        def call(self, system, messages, tools, *, budget_tokens):
            release.wait(10)
            return say()

    t0 = time.monotonic()
    r = env.turn(Hung(), limits=AssistantLimits(model_timeout_s=0.2))
    release.set()
    assert r.status == "unavailable"
    assert not clock_bound or time.monotonic() - t0 < 5
    assert env.says() == [{"say": DOWN_MESSAGE, "code": "unavailable"}] and not env.assistant.has_pending_turn(env.session.id)
    assert AssistantLimits().model_timeout_s == 60


def test_daily_cap_is_an_env_setting():
    assert AssistantLimits.from_env({}).daily_tokens_per_admin == 200_000
    assert AssistantLimits.from_env({"ASSISTANT_DAILY_TOKENS_PER_ADMIN": "2000000"}).daily_tokens_per_admin == 2_000_000
    for bad in ("0", "-5", "lots", ""):
        with pytest.raises(ValueError):
            AssistantLimits.from_env({"ASSISTANT_DAILY_TOKENS_PER_ADMIN": bad})


def test_soft_above_hard_stops_startup():
    for soft, hard in (("ASSISTANT_SESSION_TOKENS_SOFT", "ASSISTANT_SESSION_TOKENS"), ("ASSISTANT_DAILY_TOKENS_PER_ADMIN_SOFT", "ASSISTANT_DAILY_TOKENS_PER_ADMIN")):
        with pytest.raises(ValueError, match=f"{soft} must not be above {hard}"):
            AssistantLimits.from_env({soft: "300000", hard: "250000"})
    with pytest.raises(ValueError):
        AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS_SOFT": "60001"})  # against the shipped default
    assert AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS_SOFT": "60000"}).session_tokens_soft == 60_000


def test_an_empty_soft_value_is_unset():
    got = AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS_SOFT": "", "ASSISTANT_DAILY_TOKENS_PER_ADMIN_SOFT": ""})
    assert got == AssistantLimits() and got.session_tokens_soft is None and got.daily_tokens_per_admin_soft is None
    with pytest.raises(ValueError):
        AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS_SOFT": "0"})


def test_session_cap_is_an_env_setting():
    assert AssistantLimits.from_env({}).session_tokens == 60_000
    assert AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS": "200000"}).session_tokens == 200_000
    for bad in ("0", "-5", "lots", "", "9e5"):
        with pytest.raises(ValueError) as e:
            AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS": bad})
        assert bad not in str(e.value) or bad == ""


def test_history_renders_a_stored_message_that_masking_made_longer_than_the_intake_limit(env):
    """Masking can grow a 2000 character paste past MAX_TEXT; the stored row must not crash every later turn."""
    stored = ("x@y.zz and 1234567 " * 400)[:2000]
    from synapse.studio.assistant.intake import intake, parse_message
    masked = intake(parse_message({"text": stored})).payload()
    assert len(masked["text"]) > 2000
    env.assistant.add_message(env.session.id, "admin", masked)
    assert "withheld" in json.dumps(env.port.history(env.session.id)[-1])


def test_builder_rows_carry_the_session_and_turn_through_the_timed_thread(env):
    rows = []

    def call(n):  # runs in _timed's worker thread: the row is built there, as BoundSDK builds it
        rows.append(usage.event_of(role="builder", entry="e", model=SONNET, kind="anthropic", input=1, cache_read=0, cache_write=0, output=1))
        return read() if n == 1 else say()
    env.turn(Model([call]))
    assert {(e.run_id, e.turn) for e in rows} == {(env.session.id, 1)} and len(rows) == 2
    assert usage.current_scope().run_id is None  # the scope does not leak out of the turn

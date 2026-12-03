import ast
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from fake_claude import FakeSDK, api_error, tool_reply
from synapse.evals.client import BudgetExceeded
from synapse.policy.model import Context, Resource, Subject
from synapse.providers.errors import ModelUnavailable
from synapse.studio import policy_rows
from synapse.studio.activeset import builtin_activeset
from synapse.studio.assistant import tools, worker
from synapse.studio.assistant.staging import Staging
from synapse.studio.assistant.store import AssistantStore
from synapse.studio.assistant.worker import (CAP_MESSAGE, DOWN_MESSAGE, NO_DRAFT_MESSAGE, NO_KEY_MESSAGE, NoKeyError, ALLOWED_MODELS, AssistantLimits, AssistantWorker, ClaudeForced,
                                             Job, LocalPort, ModelReply, run_turn)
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


class FakeJobs:
    def enqueue(self, kind, payload, *, user):
        return "j1"


class Spy:
    def __init__(self):
        self.ctx = None


class Env:
    def __init__(self, tmp_path, user="alice"):
        self.store, self.chain, self.clock = Store(tmp_path / "s.db"), Chain(), Clock()
        self.assistant = AssistantStore(self.store)
        self.studio = Studio(self.store, StudioAudit(self.chain), {k: (lambda b, a: []) for k in KINDS}, lambda: frozenset(),
                             builtin_activeset, owner_os_user="user", clock=lambda: 10_000.0)
        self.roles = {"alice": "admin"}
        self.staging = Staging(self.studio, self.assistant, self.chain, roles=self.roles.get)
        self.spy = Spy()
        self.port = LocalPort(self.studio, self.assistant, self.chain, self.staging, roles=self.roles.get, jobs=FakeJobs())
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
        return self.assistant.get_session(self.session.id, user="alice").status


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
    sys_, msgs, names = m.inputs[1]  # the tool result went back quoted-and-rendered, as a tool_result block
    assert "PROMPT" in sys_ and "untrusted" in sys_ and "draft_propose" in names and "catalogue_read" in names
    assert msgs[-1]["content"][0]["type"] == "tool_result" and "impls" in msgs[-1]["content"][0]["content"]
    assert env.assistant.get_session(env.session.id, user="alice").tokens == 200


def test_tool_results_are_rendered_never_raw(env, monkeypatch):
    seen = []
    real = worker.render_tool_result
    monkeypatch.setattr(worker, "render_tool_result", lambda t, d: seen.append(t) or real(t, d))
    env.turn(Model([read(), say()]))
    assert seen == ["catalogue.read", "catalogue.read"]  # the preloaded read, then the model's own


@pytest.mark.parametrize("cap", ["tool_calls", "turns", "session_tokens", "mid_turn_tokens", "daily", "wall"])
def test_loop_stops_at_each_cap(env, cap):
    other = env.assistant.create_session("alice", "admin")
    if cap == "turns":
        env.assistant.add_usage(env.session.id, 0, turns=40)
    elif cap == "session_tokens":
        env.assistant.add_usage(env.session.id, 60_000, turns=0)
    elif cap == "daily":
        env.assistant.add_usage(other.id, 200_000, turns=0)  # another session of the same admin, same day
    model = {"tool_calls": lambda n: read(), "mid_turn_tokens": lambda n: read(61_000),
             "wall": lambda n: (setattr(env.clock, "t", env.clock.t + 121) or read())}.get(cap, lambda n: read())
    m = Model([model])
    r = env.turn(m)
    assert r.status == "limit" and env.says()[-1] == {"say": CAP_MESSAGE, "code": "limit"} and env.status() == "limit"
    if cap == "wall":  # the clock ran out during the model call: its tool call is not made
        assert [m for m in env.assistant.messages(env.session.id).items if m["role"] == "tool"] == []
    assert len(m.inputs) == {"tool_calls": 8, "mid_turn_tokens": 1, "wall": 1}.get(cap, 0)


def test_a_create_request_stages_a_valid_flow_from_the_preloaded_context(env):
    """The live failure: a create spent all its calls on reads. The catalogue (block index, flow agents and an example) is
    read for the model before its first call, so a flow is proposed on the first call, against the real validators."""
    _real_validators(env)

    def propose(n):  # a model that builds only from what the first call shows
        result = json.loads(m.inputs[0][1][-1]["content"][0]["content"])
        flow = result.get("result", result)["flow"]
        body = json.loads(json.dumps(flow["example"]))
        for step in body["steps"].values():
            if step["type"] == "agent":
                step["agent"] = flow["agents"][0]
        return ModelReply("draft.propose", {"kind": "flow", "name": "new_line", "body": body}, 10)

    m = Model([propose, say("I proposed the flow.")])
    r = env.turn(m, env.ask("create a flow that sends callers to the card agent"))
    assert (r.status, r.tool_calls, len(m.inputs)) == ("said", 1, 2)
    assert not {"bindings_read", "tags_read", "sandbox_run"} & set(m.inputs[0][2])
    rows = env.store._db.execute("SELECT status, issues FROM assistant_proposals").fetchall()
    assert rows == [("staged", "[]")]


def ask_q(text="Which agent should it hand over to?", tokens=100):
    return ModelReply("say", {"text": text, "question": True}, tokens)


def _real_validators(env):
    from synapse.studio.service import make_validators
    from test_studio_activeset import full
    env.studio = Studio(env.store, StudioAudit(env.chain), make_validators(env.store), lambda: frozenset(), full,
                        owner_os_user="user", clock=lambda: 10_000.0)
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
    """The live run: the model staged a flow, then asked for the gate on it before the admin accepted it. There is no saved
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
    assert env.says() == [{"say": said}]  # not marked a question: the draft is there to react to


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
    sent = m.inputs[1][1][-1]["content"][0]  # the refusal went back to the model as the say call's result
    assert sent["type"] == "tool_result" and json.loads(sent["content"]) == {"error": "propose_first"}
    assert env.status() == "open"  # a refused question is not misuse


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
    assert env.says()[-1]["say"] == "I have reached my limit for this chat. You can keep editing by hand."


def test_model_outage_ends_turn_with_code_message_and_stages_nothing(env):
    r = env.turn(Model([ModelUnavailable("APIConnectionError")]))
    assert r.status == "unavailable" and env.says() == [{"say": DOWN_MESSAGE, "code": "unavailable"}]
    assert env.store._db.execute("SELECT count(*) FROM assistant_proposals").fetchone()[0] == 0
    assert env.status() == "open"


def test_no_key_ends_turn_with_the_not_set_up_message_and_code(env):  # mutant: NoKeyError arm removed => generic unavailable
    r = env.turn(Model([NoKeyError("no key configured")]))
    assert r.status == "unavailable" and env.says() == [{"say": NO_KEY_MESSAGE, "code": "no_key"}]
    assert "key" in NO_KEY_MESSAGE and "/" not in NO_KEY_MESSAGE and "no key configured" not in NO_KEY_MESSAGE


def test_budget_exceeded_ends_turn(env):
    r = env.turn(Model([BudgetExceeded("x")]))
    assert r.status == "unavailable" and env.says()[-1]["code"] == "unavailable"


def test_off_list_tool_three_times_ends_session(env):
    m = Model([lambda n: ModelReply("approve", {}, 10)])
    r = env.turn(m)
    assert r.status == "ended" and env.status() == "ended_misuse" and len(m.inputs) == 3


def test_worker_claims_only_assistant_turn_jobs(env):
    q = Queue([env.ask()])
    w = AssistantWorker(q, env.port, Model([say()]), prompt="P", limits=env.limits, clock=env.clock)
    assert w.run_once() is True and q.claims == [("assistant_turn", "studio-assistant")]
    assert w.run_once() is False and q.reports == [(q.reports[0][0], "said")]


def test_worker_identity_is_studio_assistant_not_runner():
    ctx = Context(now=0.0, wall=datetime.fromtimestamp(0, UTC))
    s = Subject("studio-assistant", "internal", user="alice", role="admin")
    for action in ("studio.gate_report", "studio.gate_run", "studio.activate", "studio.approve", "studio.draft"):
        if action in policy_rows.ACTIONS:
            assert not policy_rows.decide(s, action, Resource("x", attrs={"session_user": "alice"}), ctx).allow, action
    assert worker.IDENTITY == "studio-assistant"


def test_restart_reclaims_lapsed_turn_once(env):
    m = Model([say("again")])
    q = Queue([env.ask(attempt=2), env.ask(attempt=3)])
    w = AssistantWorker(q, env.port, m, prompt="P", limits=env.limits, clock=env.clock)
    assert w.run_once() and w.run_once()
    assert [r[1] for r in q.reports] == ["said", "abandoned"] and len(m.inputs) == 1


def test_no_retry_after_a_proposal_was_staged(env):
    job = env.ask()
    env.turn(Model([ModelReply("draft.propose", {"kind": "template", "name": "t_one", "body": {"title": "x"}}, 10), say()]), job)
    again = replace(job, attempt=2)
    m = Model([say("second")])
    q = Queue([again])
    AssistantWorker(q, env.port, m, prompt="P", limits=env.limits, clock=env.clock).run_once()
    assert m.inputs == [] and q.reports[-1][1] == "done"  # the staged proposal stands; the turn is not run again


def test_worker_has_no_callstate_or_bank_url_setting():
    src = Path(worker.__file__).read_text() + Path(worker.__file__).with_name("__main__.py").read_text()
    banned = ("CALLSTATE", "BANK", "GATEWAY_URL", "WORKER_URL", "REPORT_KEY", "SIGNING")
    assert not [b for b in banned if b in src.upper()]
    envs = {n.args[0].value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "get"
            and n.args and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str)}
    assert not [e for e in envs if "BANK" in e or "CALL" in e]


def test_session_isolation_one_session_per_job(env):
    other = env.assistant.create_session("bob", "admin")
    env.assistant.add_message(other.id, "admin", {"text": "SECRET-OTHER-SESSION", "attachments": []})
    m = Model([say()])
    env.turn(m)
    assert "SECRET-OTHER-SESSION" not in json.dumps(m.inputs)
    assert len(m.inputs[0][1]) == 3  # this session's one message, then the preloaded catalogue read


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
    assert all("." not in t["name"] for t in sdk.calls[0]["tools"])  # the API refuses dots in tool names
    bad = ClaudeForced(sdk=SimpleNamespace(resolved=SimpleNamespace(model="claude-opus-5"), messages=None))
    with pytest.raises(ValueError):
        bad.call("s", [], [], budget_tokens=1)
    with pytest.raises(ModelUnavailable):
        ClaudeForced(sdk=_sdk_with(api_error())).call("s", [], [], budget_tokens=10_000)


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
    assert (env.spy.ctx.subject.user, env.spy.ctx.subject.role) == ("alice", "admin")


def test_demoted_admin_loses_write_tools_at_once(env):
    env.store.create_draft("agent", "a", {"title": "x"}, actor="alice")
    sid = env.session.id
    calls = {"draft.propose": {"kind": "template", "name": "t_one", "body": {"title": "x"}},
             "gate.request": {"kind": "agent", "name": "a"}, "sandbox.run": {"kind": "agent", "name": "a", "text": "hi"}}
    assert all(env.port.call_tool(sid, t, a).ok for t, a in calls.items())
    env.roles["alice"] = "auditor"  # demoted between two tool calls of one turn
    assert {t: env.port.call_tool(sid, t, a).code for t, a in calls.items()} == dict.fromkeys(calls, "forbidden")
    assert env.port.call_tool(sid, "catalogue.read", {}).ok  # an auditor still reads
    env.roles["alice"] = None  # no longer staff
    assert all(not env.port.call_tool(sid, t, a).ok for t, a in calls.items())
    for tool, args in (("say", {"text": "hi"}), ("catalogue.read", {})):  # not even a tool with no action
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
    assert (e.decision, e.reason, e.subject.identity, e.subject.user) == ("deny", "refused", "studio-assistant", "alice")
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
    assert env.says() == [{"say": "the answer"}]  # no second, closing message


def test_a_hung_model_call_ends_the_turn_with_the_closing_message(env):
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
    assert r.status == "unavailable" and time.monotonic() - t0 < 5
    assert env.says() == [{"say": DOWN_MESSAGE, "code": "unavailable"}] and not env.assistant.has_pending_turn(env.session.id)
    assert AssistantLimits().model_timeout_s == 60


def test_daily_cap_is_an_env_setting():
    assert AssistantLimits.from_env({}).daily_tokens_per_admin == 200_000
    assert AssistantLimits.from_env({"ASSISTANT_DAILY_TOKENS_PER_ADMIN": "2000000"}).daily_tokens_per_admin == 2_000_000
    for bad in ("0", "-5", "lots", ""):
        with pytest.raises(ValueError):
            AssistantLimits.from_env({"ASSISTANT_DAILY_TOKENS_PER_ADMIN": bad})


def test_session_cap_is_an_env_setting():
    assert AssistantLimits.from_env({}).session_tokens == 60_000
    assert AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS": "200000"}).session_tokens == 200_000
    for bad in ("0", "-5", "lots", "", "9e5"):
        with pytest.raises(ValueError) as e:
            AssistantLimits.from_env({"ASSISTANT_SESSION_TOKENS": bad})
        assert bad not in str(e.value) or bad == ""


def test_history_tells_the_model_what_a_saved_proposal_replaced(env):
    """An undo needs the old values (body and description): earlier tool rounds are not replayed, so code states them."""
    from synapse.studio.assistant.tools import ToolContext
    ctx = ToolContext(env.session, Subject("studio-assistant", "internal", user="alice", role="admin"), env.studio, env.assistant,
                      env.chain, stager=env.staging)
    first = {"title": "t", "description": "the first words"}
    env.studio.store.create_draft("agent", "card_agent", first, actor="alice")
    p = env.staging.propose(ctx, "agent", "card_agent", 1, {**first, "description": "the edited words"})
    env.staging.accept(Subject("staff-gateway", "internal", user="alice", role="admin"), p.id, ["c0"], if_match_rev=1)
    env.ask("undo that")
    last = env.port.history(env.session.id)[-1]["content"]
    text = " ".join(b.get("text", "") for b in last)
    assert "the first words" in text and "description" in text and "the edited words" not in text

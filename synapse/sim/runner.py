"""Run one scripted call in text mode: the real agent class and a fresh real call-state app in one process.

Every model call goes through the run's ClaudeClient (BudgetedLLM for the agent, SimCaller for the caller). The caller's
words go into the agent as text turns, the keypad is the service's own HTTP route, and the result is read back from the
service's state, the bank table and the audit file.

Ideas credited: the agents hotel example's text-mode session test (Apache-2.0)."""
import asyncio
import json
import os
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from pathlib import Path

import httpx

from livekit.agents import AgentSession, SessionConnectOptions, StopResponse, llm
from synapse.callstate.app import create_app
from synapse.errlog import warn_limited
from synapse.evals.client import ClaudeClient, ClaudeUnavailable, Usage
from synapse.prompts.registry import PROMPTS_ROOT, compose, read_shared
from synapse.sim.caller import SimCaller
from synapse.sim.llm import BudgetedLLM
from synapse.sim.scenario import Hangup, Keypad, Scenario
from synapse.sim.seed import credentials
from synapse.workers.agent import LLM_CONN
from synapse.workers.base import CallDeps, resolve
from synapse.workers.common import CallStateClient, TurnEvidence

CALL_TIMEOUT_S = 120.0
BASE = "http://127.0.0.1:8800"  # never contacted: the app is called in process
QUIET_POLLS = 10  # 10 ms polls with no speech and no unfinished confirmation before a turn counts as settled


class NoDispatch:
    """The call-state app's dispatcher: a simulated call has no room and no worker to start."""

    def dispatch(self, agent_name, room, metadata) -> None:
        pass


@dataclass
class CallRecord:
    call_id: str
    transcript: list[tuple[str, str]]  # ("caller" | "agent", text), the greeting first
    replies: list[str]  # what the agent said after the caller's turns, not the greeting
    call: dict  # state, customer_id, active, hops
    cards_before: dict[str, str]
    cards_after: dict[str, str]
    audit: list[dict]
    usage: Usage  # what this call's model requests cost, the agent's and the caller's
    tool_calls: list[str] = field(default_factory=list)  # the agent's tool calls by name, in order (audit rows show only the service's side)


def compose_prompt(agent: str, raw: str, root: Path = PROMPTS_ROOT) -> str:
    """The text the model gets for a version's raw text that is not in the registry: shared rules, then the version."""
    return compose(agent, "v000", raw.encode(), read_shared(root), root).text


def _cards(app) -> dict[str, str]:
    return dict(app.state.bank.execute("SELECT card_id, status FROM cards ORDER BY card_id").fetchall())


def _spent(client: ClaudeClient, case_id: str) -> Usage:
    u = client.usage.get(case_id, Usage())
    return Usage(**{f.name: getattr(u, f.name) for f in fields(Usage)})


def _assistant_texts(session) -> list[str]:
    return [i.text_content for i in session.history.items
            if i.type == "message" and i.role == "assistant" and i.text_content]


async def _settle(session) -> None:
    """Wait until the turn's speech is done and no confirmation has just finished and is handing the call back."""
    from livekit.agents import AgentTask
    quiet = 0
    for _ in range(3000):
        await asyncio.sleep(0.01)
        agent = session.current_agent
        busy = (isinstance(agent, AgentTask) and agent.done()) or session.current_speech is not None
        quiet = 0 if busy else quiet + 1
        if quiet >= QUIET_POLLS:
            return


async def _turn(session, text: str) -> None:
    """One caller turn. A text turn skips the agent's on_user_turn_completed hook (only a spoken turn runs it), so it is
    run here first, as the framework does for speech: the guard, the verification note, the cards for the instructions.
    A hook that raises StopResponse (a confirmation taking the answer) ends the turn there."""
    msg = llm.ChatMessage(role="user", content=[text])
    try:
        await session.current_agent.on_user_turn_completed(session.history.copy(), msg)
    except StopResponse:
        await _settle(session)
        return
    await session.run(user_input=text)
    await _settle(session)


async def _keypad(http, call_id: str, keypad: dict, step: Keypad) -> None:
    pin, last4 = credentials(step.customer, step.card)
    r = await http.post(f"/calls/{call_id}/verify", headers=keypad,
                        json={"customer_id": step.customer, "pin": pin, "card_last4": last4})
    if r.status_code != 200:
        raise RuntimeError(f"keypad verification refused: HTTP {r.status_code}")


async def run_call(client: ClaudeClient, scenario: Scenario, raw: str | None, audit_dir: Path,
                   llm_factory: Callable[[], llm.LLM] | None = None) -> CallRecord:
    """raw: a version's text to grade without activating it; None runs the active version."""
    # the app only checks that these exist; no LiveKit server is ever contacted (NoDispatch, no room)
    os.environ.setdefault("LIVEKIT_API_KEY", "sim-key")
    os.environ.setdefault("LIVEKIT_API_SECRET", "s" * 32)
    audit_dir.mkdir(parents=True, exist_ok=True)
    audit_path = audit_dir / f"{scenario.id}-{secrets.token_hex(4)}.jsonl"
    os.close(os.open(audit_path, os.O_CREAT | os.O_WRONLY, 0o600))
    app = create_app(dispatcher=NoDispatch(), audit_path=str(audit_path),
                     state_db=str(audit_path.with_suffix(".db")))  # the store is durable: one fresh bank per call
    transport = httpx.ASGITransport(app=app)
    http = httpx.AsyncClient(transport=transport, base_url=BASE, headers={"Origin": BASE})
    csc = session = None
    model = (llm_factory or (lambda: BudgetedLLM(client, scenario.id)))()
    spent_before = _spent(client, scenario.id)
    try:
        async with asyncio.timeout(CALL_TIMEOUT_S):
            call = (await http.post("/calls")).json()
            call_id, keypad = call["call_id"], {"X-Keypad-Token": call["keypad_token"]}
            evidence = TurnEvidence()
            csc = CallStateClient(call_id, app.state.calls[call_id]["worker_token"], agent="front_door", base_url=BASE,
                                  transport=transport, evidence=evidence)
            csc.caller_sid = "sim-participant-" + secrets.token_hex(4)  # an obviously fake sid; the real worker reports the room's
            await csc.caller_joined(csc.caller_sid)
            steps = list(scenario.steps)
            while steps and isinstance(steps[0], Keypad):  # a specialist's entry tier is strong_verified: verify first, as the front door does
                await _keypad(http, call_id, keypad, steps.pop(0))
            rec = app.state.calls[call_id]["record"]
            entry_tier = rec.tier
            if rec.tier != "strong_verified":
                # shortcut: the service refuses an unverified caller entry to a specialist (tier too low), as a real call would.
                # To grade a specialist facing a caller who is unverified there (verification lapsed, or it comes mid-call), the
                # throwaway in-process app admits the hop at the strong tier and puts the tier back once the specialist is joined.
                # Upgrade if the service gets a test-entry route
                rec.tier = "strong_verified"
            try:
                assert await csc.request_handoff(scenario.agent) == {"allowed": True}  # through the real service
                await csc.mark_joined(scenario.agent)
            finally:
                rec.tier = entry_tier  # restored even when the handoff or join fails
            instructions = compose_prompt(scenario.agent, raw) if raw is not None else None
            deps = CallDeps(call_id, csc, None, evidence=evidence)
            session = AgentSession(llm=model, conn_options=SessionConnectOptions(llm_conn_options=LLM_CONN), userdata=deps)
            tool_calls: list[str] = []  # from the event: a text session's history does not keep function calls
            session.on("function_tools_executed", lambda ev: tool_calls.extend(c.name for c in ev.function_calls))
            await session.start(agent=resolve(scenario.agent)(instructions=instructions))
            await _settle(session)  # the greeting is spoken by code
            transcript = [("agent", t) for t in _assistant_texts(session)]
            replies: list[str] = []
            cards_before = _cards(app)
            caller = SimCaller(client, scenario.id, scenario.persona)
            for step in steps:
                if isinstance(step, Keypad):
                    await _keypad(http, call_id, keypad, step)
                elif isinstance(step, Hangup):
                    (await http.post(f"/calls/{call_id}/end", headers=keypad)).raise_for_status()
                else:
                    text = await caller.utter(step, transcript)
                    seen = len(_assistant_texts(session))
                    await _turn(session, text)
                    if (stopped := getattr(model, "stopped", None)) is not None:
                        raise stopped
                    if deps.failures.streak or deps.failures.deadlines:  # the worker swallowed a model error and said its trouble line
                        raise ClaudeUnavailable("agent model")
                    said = _assistant_texts(session)[seen:]
                    transcript += [("caller", text), *(("agent", t) for t in said)]
                    replies += said
            state = app.state.calls[call_id]
            rec = state["record"].model_dump()
            snapshot = {"state": state.get("state"), "customer_id": state.get("customer_id"),
                        "active": rec.get("active"), "hops": rec.get("hops")}
            return CallRecord(call_id, transcript, replies, snapshot, cards_before, _cards(app),
                              [json.loads(line) for line in audit_path.read_text().splitlines()],
                              _delta(spent_before, _spent(client, scenario.id)),
                              tool_calls)
    finally:
        for what, c in (("session", session), ("call-state client", csc), ("http client", http)):
            if c is not None:
                try:
                    await c.aclose()
                except Exception as e:  # closing must not hide the result or the real error
                    warn_limited(f"sim {what} close", e)


def _delta(before: Usage, after: Usage) -> Usage:
    return Usage(**{f.name: getattr(after, f.name) - getattr(before, f.name) for f in fields(Usage)})

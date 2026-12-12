"""Call-state's check of the agent a worker request claims against the call's server-held `record.active`.

The worker presents one certificate (`agent`) for every AI agent, so the certificate says "the worker" and the
X-Synapse-Agent header says which agent it acts as now (the clients' set_agent moves it). That claim is checked here and
never trusted further: a request claiming an agent that is not the one the call has right now is refused in `strict`. A
missing claim is refused too. The audit names the server-held agent, never the claim. Pure: no I/O, no request.

What a worker request may claim, by action (anything from another peer is left to the route table):
- call.joined: the INCOMING agent (body.agent).
- bank.* relayed by the MCP server (peer `mcp`, catalogue.RELAYED) is checked as if the worker had sent it.
- call.handoff, bank.*, tool.connector_call, tool.connector_result, tool.write, tool.confirm: the ACTIVE agent only (a handoff is asked for by the outgoing one).
- every other worker route (state, flow, transcript, verification, end, ...): the active agent, or the agent a handoff
  is pending for (its on_enter retargets the clients before it sends `joined`, and the session's own posts follow).
- PRE_SESSION routes also take front_door: a resumed or re-dispatched worker builds its clients as front_door and
  moves them to the record's active agent once it has read the record.
- FAIL_SAFE routes take the active agent, the pending one and front_door: they only lock the call, report its end, or hand
  it to a person, so a worker that never read the record (ResumeFailed) or is mid-swap still reaches a person. The
  escalation names the server-held active agent, never the claim.
"""
import os

from synapse.pki.spec import AGENTS
from synapse.entry_agent import FRONT_DOOR

MODES = ("off", "log", "strict")
PRE_SESSION = frozenset({"call.read_state", "call.read_record", "call.flow_read", "call.flow_graph_read", "call.chat_read",
                         "call.caller_joined"})
# the swap window: what the agent a handoff is pending for may do before it has joined (its session's reads and
# posts that follow set_agent). Verification, forget and enrol routes are NOT here: only the active agent runs them.
PENDING_OK = frozenset({"call.read_state", "call.read_record", "call.flow_read", "call.flow_graph_read", "call.flow_event",
                        "call.flow_turn", "call.flow_entered", "call.flow_spoken", "call.flow_hold", "call.transcript_write", "call.transcript_live",
                        "call.summary_write", "call.chat_read", "call.chat_ack"})
FAIL_SAFE = frozenset({"call.guard_flag", "call.closed", "escalation.raise", "escalation.read"})
REDACTED = "call.chat_read"  # returns the caller's typed secret text: another agent than the active one gets the placeholder only


def settings(env=os.environ) -> str:
    """off | log | strict, strict unless set. A value that is not a mode stops startup rather than silently running another mode."""
    mode = env.get("SYNAPSE_AGENT_IDENTITY_CHECK", "strict").strip().lower()
    if mode not in MODES:
        raise ValueError("SYNAPSE_AGENT_IDENTITY_CHECK must be off, log or strict")
    return mode


def mismatch(peer: str | None, claim: str | None, action: str, active: str, pending: str | None, *,
             incoming: str | None = None) -> str | None:
    """None when the worker may act as `claim` for this action now; else the agent it should have claimed ("" when none could be)."""
    if peer not in AGENTS and not (peer == "mcp" and action.startswith("bank.")):  # the server relays the worker's claim
        return None
    if action == "call.joined":
        want = {incoming}
    elif action in ("call.handoff", "tool.connector_call", "tool.connector_result", "tool.write", "tool.confirm") or action.startswith("bank."):
        want = {active}
    else:
        want = {active, pending if action in PENDING_OK | FAIL_SAFE else None}
        if action in PRE_SESSION | FAIL_SAFE:
            want.add(FRONT_DOOR)
    want.discard(None)
    if claim and claim in want:
        return None
    if action == "call.joined":  # body.agent is the request's own text: named only when the call's state names it too
        return incoming if incoming in (active, pending) else ""
    return active or ""


def redacted(peer: str | None, claim: str | None, action: str, active: str) -> bool:
    """True when a worker request acting as another agent than the active one reads the chat inbound: it must not see secret/raw."""
    return action == REDACTED and peer in AGENTS and claim != active

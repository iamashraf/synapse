"""Call-state's cross-check of the agent identity in the peer certificate against the call's server-held `record.active`.

The certificate is the only trusted source (X-Synapse-Agent is a forgeable label and is never read here). A worker
process holds every agent's key, so mTLS alone is attribution; this check makes call-state refuse, from its own state,
a request signed as an agent that is not the one the call has right now. Pure: no I/O, no request.

Who may sign what, for a peer whose identity is an agent identity (anything else is left to the route table):
- call.joined: the INCOMING agent (body.agent), who presents its own certificate.
- call.handoff, bank.*, tool.connector_call, tool.connector_result: the ACTIVE agent only (a handoff is asked for by the outgoing one).
- every other worker route (state, flow, transcript, verification, end, ...): the active agent, or the agent a handoff
  is pending for (its on_enter retargets the clients before it sends `joined`, and the session's own posts follow).
- PRE_SESSION routes also take front_door: a resumed or re-dispatched worker builds its clients as front_door and
  only on_enter's set_agent moves them to the stored active agent, after it has read the record and reported the caller.
- the bare `agent` (process, legacy identity): always in `log`; in `strict` only with SYNAPSE_AGENT_IDENTITY_LEGACY=1.
"""
import os

from synapse.pki.spec import AGENTS
from synapse.specialists import FRONT_DOOR
from synapse.tls.clients import agent_identity

MODES = ("off", "log", "strict")
LEGACY = "agent"
PRE_SESSION = frozenset({"call.read_state", "call.read_record", "call.flow_read", "call.flow_graph_read", "call.chat_read",
                         "call.caller_joined"})
# the swap window: what the agent a handoff is pending for may do before it has joined (its session's reads and
# posts that follow set_agent). Verification, forget and enrol routes are NOT here: only the active agent runs them.
PENDING_OK = frozenset({"call.read_state", "call.read_record", "call.flow_read", "call.flow_graph_read", "call.flow_event",
                        "call.flow_turn", "call.flow_entered", "call.flow_spoken", "call.flow_hold", "call.transcript_write", "call.transcript_live",
                        "call.summary_write", "call.chat_read", "call.chat_ack"})
REDACTED = "call.chat_read"  # returns the caller's typed secret text: another agent than the active one gets the placeholder only


def settings(env=os.environ) -> tuple[str, bool]:
    """(mode, legacy_ok). A value that is not a mode stops startup rather than silently running another mode."""
    mode = env.get("SYNAPSE_AGENT_IDENTITY_CHECK", "log").strip().lower()
    if mode not in MODES:
        raise ValueError("SYNAPSE_AGENT_IDENTITY_CHECK must be off, log or strict")
    flag = env.get("SYNAPSE_AGENT_IDENTITY_LEGACY", "0").strip()
    if flag not in ("0", "1"):
        raise ValueError("SYNAPSE_AGENT_IDENTITY_LEGACY must be 0 or 1")
    return mode, mode == "log" or flag == "1"


def _identity(label: str | None) -> str | None:
    try:
        return agent_identity(label) if label else None
    except ValueError:
        return None


def mismatch(identity: str | None, action: str, active: str, pending: str | None, *, incoming: str | None = None,
             legacy_ok: bool = True) -> str | None:
    """None when the identity may sign this action now; else the identity it should have been ("" when none could be)."""
    if identity is None or identity not in AGENTS:
        return None  # not an agent peer (console, memory, ...) or no certificate: unchanged
    if identity == LEGACY:
        return None if legacy_ok else _identity(incoming if action == "call.joined" else active) or ""
    if action == "call.joined":
        want = {_identity(incoming)}
    elif action in ("call.handoff", "tool.connector_call", "tool.connector_result") or action.startswith("bank."):
        want = {_identity(active)}
    else:
        want = {_identity(active), _identity(pending) if action in PENDING_OK else None}
        if action in PRE_SESSION:
            want.add(_identity(FRONT_DOOR))
    want.discard(None)
    if identity in want:
        return None
    return _identity(incoming if action == "call.joined" else active) or ""


def redacted(identity: str | None, action: str, active: str) -> bool:
    """True when an agent certificate that is not the active agent's reads the chat inbound: it must not see secret/raw."""
    return action == REDACTED and identity in AGENTS and identity != LEGACY and identity != _identity(active)

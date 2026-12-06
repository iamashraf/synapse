"""Who may hold a certificate, and for how long. No third-party imports: the runtime reads these names too."""
import os
from dataclasses import dataclass
from datetime import timedelta

from synapse.specialists import FRONT_DOOR, SPECIALISTS  # standard library only

TRUST_DOMAIN = "synapse.internal"
CA_LIFETIME = timedelta(days=90)
CA_ROLL_BEFORE = timedelta(days=30)


def leaf_lifetime(raw: str | None) -> timedelta:
    """24 h unless SYNAPSE_PKI_LEAF_HOURS is set (a demo that runs for days with no renewer). Bounded: 9 h (above the 8 h renew window, or the watcher would renew every pass) to 30 days."""
    if not raw:
        return timedelta(hours=24)
    hours = float(raw)
    if not 9 <= hours <= 720:
        raise ValueError(f"SYNAPSE_PKI_LEAF_HOURS must be 9 to 720, got {raw!r}")
    return timedelta(hours=hours)


LEAF_LIFETIME = leaf_lifetime(os.environ.get("SYNAPSE_PKI_LEAF_HOURS"))
LEAF_RENEW_BEFORE = timedelta(hours=8)
BACKDATE = timedelta(minutes=5)  # a Podman VM clock can lag the Mac after sleep


@dataclass(frozen=True)
class IdentitySpec:
    name: str
    dns: tuple[str, ...] = ()
    ip: tuple[str, ...] = ()
    server: bool = False
    client: bool = False
    public_trust: bool = False  # the client folder also gets trust.pem: public CAs plus the local CA


def _spec(name: str, dns: tuple[str, ...] = (), *, ip: bool = False, server: bool = False, client: bool = False, public_trust: bool = False) -> IdentitySpec:
    return IdentitySpec(name, dns, ("127.0.0.1",) if ip else (), server, client, public_trust)


# one client identity per AI agent (dashes: identity names allow no underscore): front_door -> agent-front-door
AGENT_IDENTITIES = tuple("agent-" + n.replace("_", "-") for n in (FRONT_DOOR, *(s.name for s in SPECIALISTS)))
AGENTS = frozenset({"agent", *AGENT_IDENTITIES})  # `agent` stays the process identity during the rollout

IDENTITIES: dict[str, IdentitySpec] = {s.name: s for s in (
    _spec("callstate", ("callstate", "call.localhost"), ip=True, server=True, client=True),
    _spec("memory", ("memory",), server=True, client=True),
    _spec("knowledge", ("knowledge",), server=True, client=True),
    _spec("tts", ("tts",), server=True, client=True),
    _spec("stt", ("egress", "host.containers.internal"), ip=True, server=True),
    _spec("agent", client=True, public_trust=True),
    *(_spec(n, client=True) for n in AGENT_IDENTITIES),
    _spec("livekit", ("livekit", "call.localhost"), ip=True, server=True),
    _spec("langfuse", ("langfuse-web",), ip=True, server=True, client=True),
    _spec("langfuse-redis", ("langfuse-redis",), server=True, client=True),
    _spec("langfuse-postgres", ("langfuse-postgres",), server=True),
    _spec("langfuse-clickhouse", ("langfuse-clickhouse",), server=True),
    _spec("langfuse-minio", ("langfuse-minio",), server=True),
    _spec("ops", client=True),
    _spec("retention", client=True),
    _spec("console", ("console", "console.localhost", "traces.localhost"), server=True, client=True),
    _spec("owner-cli", client=True),
    _spec("studio", ("studio",), server=True, client=True),
    _spec("studio-runner", client=True),
    _spec("studio-assistant", client=True),
    _spec("control", ("control",), server=True, client=True),
    _spec("egress", client=True),
    _spec("optimiser", client=True),
    _spec("e2e", client=True),
    _spec("staff-gateway", client=True),  # the console's identity toward the studio, which trusts X-Synapse-Staff only from this peer
    _spec("observer", client=True),  # the observer service: reads the event feed, writes signals, coverage, intervention proposals and post-call reviews
    # call-state's Postgres. A name under callstate: a CA permits only the names IDENTITIES had when it was made, and a new top-level name would fail every renew until the next CA
    _spec("callstate-postgres", ("db.callstate",), server=True),
)}


def spiffe_id(name: str) -> str:
    return f"spiffe://{TRUST_DOMAIN}/{name}"

"""Who may hold a certificate, and for how long. No third-party imports: the runtime reads these names too."""
import os
from dataclasses import dataclass
from datetime import timedelta

from synapse.pki.leafhours import validate_hours

TRUST_DOMAIN = "synapse.internal"
CA_LIFETIME = timedelta(days=90)
CA_ROLL_BEFORE = timedelta(days=30)


def leaf_lifetime(raw: str | None) -> timedelta:
    """24 h unless SYNAPSE_PKI_LEAF_HOURS is set (a demo that runs for days with no renewer). Bounded: 9 h (above the 8 h renew window, or the watcher would renew every pass) to 30 days."""
    if not raw:
        return timedelta(hours=24)
    return timedelta(hours=validate_hours(raw))


LEAF_LIFETIME = leaf_lifetime(os.environ.get("SYNAPSE_PKI_LEAF_HOURS"))
LEAF_RENEW_BEFORE = timedelta(hours=8)
BACKDATE = timedelta(minutes=5)


@dataclass(frozen=True)
class IdentitySpec:
    name: str
    dns: tuple[str, ...] = ()
    ip: tuple[str, ...] = ()
    server: bool = False
    client: bool = False
    public_trust: bool = False


def _spec(name: str, dns: tuple[str, ...] = (), *, ip: bool = False, server: bool = False, client: bool = False, public_trust: bool = False) -> IdentitySpec:
    return IdentitySpec(name, dns, ("127.0.0.1",) if ip else (), server, client, public_trust)


# the worker's one client identity, for every AI agent: call-state checks which agent a request acts as (policy/agent_identity.py)
AGENTS = frozenset({"agent"})

IDENTITIES: dict[str, IdentitySpec] = {s.name: s for s in (
    _spec("callstate", ("callstate", "call.localhost"), ip=True, server=True, client=True),
    _spec("memory", ("memory",), server=True, client=True),
    _spec("knowledge", ("knowledge",), server=True, client=True),
    _spec("tts", ("tts",), server=True, client=True),
    _spec("stt", ("egress", "host.containers.internal"), ip=True, server=True),
    _spec("agent", client=True, public_trust=True),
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
    _spec("observer", client=True),
    # call-state's Postgres. A name under callstate: a CA permits only the names IDENTITIES had when it was made, and a new top-level name would fail every renew until the next CA
    _spec("callstate-postgres", ("db.callstate",), server=True),
    # the MCP server. Last on purpose: a new top-level name is refused by a CA made before it, and renew stops at the first
    # refusal, so every identity above still renews until the CA is rotated (deploy-mcp runbook)
    _spec("mcp", ("mcp",), server=True, client=True),
    # Grafana's TLS sidecar (profile otel). Last, after mcp, for the same reason. No DNS name, only the IP SAN 127.0.0.1 (already permitted by the
    # livekit and langfuse names) and the SPIFFE URI, so a CA made before it signs it and no CA rotation is needed
    _spec("grafana", ip=True, server=True),
    # the operators' collector (profile otel): its client certificate toward langfuse-tls, to forward the Builder chat spans. Client only,
    # no DNS or IP name (the SPIFFE URI only), so a CA made before it signs it too
    _spec("otel-collector", client=True),
    # the host recovery gate's server certificate (IP SAN 127.0.0.1 only) and the A2A recovery agent's client certificate. Last, no DNS names,
    # so a CA made before them signs both
    _spec("recovery", ip=True, server=True),
    _spec("recovery-agent", client=True),
    # the host-native grounding provider's own server certificate (docs/tech/ground-provider.md). Last, and only names the stt identity already
    # holds (host.containers.internal, 127.0.0.1): a CA made before it signs it. Its own key and SPIFFE URI, so the ground client can pin it.
    _spec("ground-provider", ("host.containers.internal",), ip=True, server=True),
    # knowledge's write identity toward a grounding provider's ingest: a second client certificate with its own SPIFFE URI, so the provider can
    # allow writes from it and reads from "knowledge" and never both (citetrail's --tls-ingest-san and --tls-client-san may not share an identity).
    # Last, client only, no names: a CA made before it signs it.
    _spec("knowledge-ingest", client=True),
    # citesearch's own server certificate: the names ground-provider holds, its own key and SPIFFE URI, so a leak of one provider's key cannot
    # pose as the other (the relay's per-provider `peer` pins it). Last, only names already permitted: a CA made before it signs it, no CA roll.
    _spec("ground-provider-citesearch", ("host.containers.internal",), ip=True, server=True),
)}


def spiffe_id(name: str) -> str:
    return f"spiffe://{TRUST_DOMAIN}/{name}"

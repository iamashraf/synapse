"""The provider layer's metrics (docs/ops/observability.md): one sample per provider call, none for a cache hit. Labels are fixed names and codes."""
from synapse import otel

SKIPPED = frozenset({"breaker_open", "no_time", "caps_unknown", "query_too_long"})   # refused before the provider was asked: no latency to record


def provider_call(provider: str, route: str | None, outcome: str, code: str, seconds: float) -> None:
    """outcome: found, none or unavailable. code: ok, or the fixed reason an unavailable call failed with."""
    attrs = {"synapse.knowledge.provider": provider, "synapse.knowledge.route": route or "-", "synapse.knowledge.outcome": outcome}
    otel.count(__name__, "synapse.knowledge.provider.requests", attrs=attrs | {"synapse.knowledge.code": code}, unit="{request}")
    if code not in SKIPPED:
        otel.observe(__name__, "synapse.knowledge.provider.duration", seconds, attrs, unit="s", buckets=otel.FAST_BUCKETS)
    if code == "breaker_open":
        otel.count(__name__, "synapse.knowledge.provider.breaker_open", attrs={"synapse.knowledge.provider": provider}, unit="{call}")

"""The provider layer's metrics (docs/ops/observability.md): one sample per provider call, none for a cache hit. Labels are fixed names and codes."""
from synapse import otel

SKIPPED = frozenset({"breaker_open", "no_time", "caps_unknown", "query_too_long"})   # refused before the provider was asked: no latency to record


def evidence_rejected(provider: str, code: str, n: int) -> None:
    """Items of a provider's answer that failed verification, by the fixed code (text_mismatch, negation_in_quote, not_routed, labels, document_unavailable)."""
    otel.count(__name__, "synapse.knowledge.evidence.rejected", n, {"synapse.knowledge.provider": provider, "synapse.knowledge.code": code}, unit="{item}")


def busy_wait(provider: str, code: str, outcome: str) -> None:
    """One wait on a busy or shed provider. code: busy or overloaded; outcome: ok, the code the retry failed with, or cancelled."""
    otel.count(__name__, "synapse.knowledge.provider.busy_waits", attrs={"synapse.knowledge.provider": provider, "synapse.knowledge.code": code,
                                                                       "synapse.knowledge.wait_outcome": outcome}, unit="{wait}")


def provider_call(provider: str, route: str | None, outcome: str, code: str, seconds: float) -> None:
    """outcome: found, none or unavailable. code: ok, or the fixed reason an unavailable call failed with."""
    attrs = {"synapse.knowledge.provider": provider, "synapse.knowledge.route": route or "-", "synapse.knowledge.outcome": outcome}
    otel.count(__name__, "synapse.knowledge.provider.requests", attrs=attrs | {"synapse.knowledge.code": code}, unit="{request}")
    if code not in SKIPPED:
        otel.observe(__name__, "synapse.knowledge.provider.duration", seconds, attrs, unit="s", buckets=otel.FAST_BUCKETS)
    if code == "breaker_open":
        otel.count(__name__, "synapse.knowledge.provider.breaker_open", attrs={"synapse.knowledge.provider": provider}, unit="{call}")

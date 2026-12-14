"""Whether a log line may name the current trace: only when Langfuse gets that trace, so no line points at a trace that
does not exist. The OTel API only: the log setup and the TLS sidecars must not import synapse.tracing."""
from contextvars import ContextVar

from opentelemetry.trace import SpanContext

# Set on every call request (tracing._TraceRequests): [True] while the current span's trace is one nothing exports (a
# creation not yet naming its call, a request under no call's root), [False] under a call's root. None elsewhere.
UNEXPORTED: ContextVar[list | None] = ContextVar("synapse_unexported", default=None)


def exported_trace(span_context: SpanContext, unexported_flag: list | None) -> bool:
    """Inside a call request the flag decides: its scratch span is unsampled yet lies in the call's trace. Elsewhere the
    sampled bit: a span UNDER_CALL drops (no sampled parent) has a valid context that is never exported."""
    return span_context.is_valid and (
        not unexported_flag[0] if unexported_flag is not None else bool(span_context.trace_flags.sampled))

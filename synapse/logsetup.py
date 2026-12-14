"""The one logging setup. It lives apart from synapse.tracing because the TLS sidecars (128 MB) must not import the
whole tracing stack to get it."""
import logging

from opentelemetry import trace

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s trace=%(trace_id)s %(message)s"


class TraceIds(logging.Filter):
    """Sets record.trace_id and record.span_id from the current span: the Langfuse trace id, or "-" outside a span."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        record.trace_id = format(ctx.trace_id, "032x") if ctx.is_valid else "-"
        record.span_id = format(ctx.span_id, "016x") if ctx.is_valid else "-"
        return True


_TRACE_IDS = TraceIds()


def configure_logging(level: int = logging.INFO, stream=None) -> None:
    """The one logging setup for every service: a root handler whose lines carry the trace id. Safe to call twice."""
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "_synapse", False) for h in root.handlers):
        h = logging.StreamHandler(stream)
        h.setFormatter(logging.Formatter(LOG_FORMAT))
        h.addFilter(_TRACE_IDS)
        h._synapse = True
        root.addHandler(h)


def stamp_trace_ids() -> None:
    """Add the trace id to every root handler as it is (livekit installs its own); no format changes."""
    for h in logging.getLogger().handlers:
        if _TRACE_IDS not in h.filters:
            h.addFilter(_TRACE_IDS)

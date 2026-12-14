"""The one logging setup. It lives apart from synapse.tracing because the TLS sidecars (128 MB) must not import the
whole tracing stack to get it."""
import logging

from opentelemetry import trace

from synapse.logtrace import UNEXPORTED, exported_trace

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s trace=%(trace_id)s %(message)s"


class TraceIds(logging.Filter):
    """Sets record.trace_id and record.span_id from the current span: the Langfuse trace id, or "-" outside a span or
    inside one that is never exported."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = trace.get_current_span().get_span_context()
        ok = exported_trace(ctx, UNEXPORTED.get())
        record.trace_id = format(ctx.trace_id, "032x") if ok else "-"
        record.span_id = format(ctx.span_id, "016x") if ok else "-"
        return True


TRACE_IDS = TraceIds()


def configure_logging(level: int = logging.INFO, stream=None) -> None:
    """The one logging setup for every service: a root handler whose lines carry the trace id. Safe to call twice."""
    root = logging.getLogger()
    root.setLevel(level)
    if not any(getattr(h, "_synapse", False) for h in root.handlers):
        h = logging.StreamHandler(stream)
        h.setFormatter(logging.Formatter(LOG_FORMAT))
        h.addFilter(TRACE_IDS)
        h._synapse = True
        root.addHandler(h)


def stamp_trace_ids() -> None:
    """Add the trace id to every root handler as it is (livekit installs its own); no format changes."""
    for h in logging.getLogger().handlers:
        if TRACE_IDS not in h.filters:
            h.addFilter(TRACE_IDS)

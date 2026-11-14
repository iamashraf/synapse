"""Keep a provider's HTTP error body out of livekit's own log lines.

livekit.agents logs the error text of a failed model call ("failed to generate LLM completion: <error>", "LLM failed,
switching to next LLM: <error>", "recovery failed: <error>"), and the error text carries the provider's reply body. A
local server may fill that body with the request, which is the caller's speech. The filter cuts everything from the
error's own text on and keeps the class and the status code; message, args and exception text are replaced."""
import logging
import re
import sys

LOGGER = "livekit.agents"
_ERROR = re.compile(r"message=.*?status_code=(-?\d+)", re.S)  # how livekit's APIStatusError prints itself
_CAUSED = re.compile(r" \(caused by (\w+)(?:: .*?)?\)(?=, retrying in [0-9.]+s$|$)", re.S)  # how APIConnectionError prints its cause
_RETRY = re.compile(r", retrying in [0-9.]+s$")  # the one thing livekit appends after the error; anchored at the end


def _bodied(exc: BaseException | None) -> BaseException | None:
    """The first exception in the chain that carries a provider reply body."""
    while exc is not None:
        if getattr(exc, "body", None) is not None:
            return exc
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return None


class ErrorBodyFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        raised = record.exc_info[1] if record.exc_info else sys.exc_info()[1]  # livekit logs from inside its except block
        text = record.getMessage()
        m, c = _ERROR.search(text), _CAUSED.search(text)
        if not (m or c or _bodied(raised)):
            return True
        if c and not m:  # keep the line, drop what the cause printed
            record.msg = text[:c.start()] + f" (caused by {c.group(1)})" + text[c.end():]
            record.args, record.exc_info, record.exc_text, record.stack_info = None, None, None, None
            return True
        shown = _bodied(raised)
        name = type(shown).__name__ if shown else "APIStatusError"
        status = getattr(shown, "status_code", None) if shown else None
        status = int(m.group(1)) if status is None and m else status
        retry = _RETRY.search(text)
        head = text[:m.start()] if m else ""
        record.msg = f"{head}{name}" + (f" status {status}" if status is not None else "") + (retry.group(0) if retry else "")
        record.args, record.exc_info, record.exc_text, record.stack_info = None, None, None, None
        return True


def install() -> None:
    """Idempotent: one filter on the livekit.agents logger."""
    log = logging.getLogger(LOGGER)
    if not any(isinstance(f, ErrorBodyFilter) for f in log.filters):
        log.addFilter(ErrorBodyFilter())

"""A warning for a failure that must never stop the work around it (an exporter, a background post, a per-frame hook):
one line per site and exception class per minute, so a fault that repeats on every request is seen, never a flood."""
import logging
import threading
import time

log = logging.getLogger(__name__)
WINDOW = 60.0
_last: dict[tuple[str, str], float] = {}
_lock = threading.Lock()


def warn_limited(site: str, e: BaseException, *, clock=time.monotonic) -> None:
    """The site and the exception's class only: its message can carry customer data, a token or a URL."""
    key, now = (site, type(e).__name__), clock()
    with _lock:
        if now - _last.get(key, now - WINDOW) < WINDOW:
            return
        _last[key] = now
    log.warning("%s failed: %s", *key)


def task_failed(site: str):
    """A done-callback for a background task: a failure (not a cancel) is logged by class, never lost unseen."""
    def seen(t) -> None:
        if not t.cancelled() and (e := t.exception()) is not None:
            warn_limited(site, e)
    return seen

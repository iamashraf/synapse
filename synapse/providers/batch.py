"""Message Batches: submit independent requests, wait with backoff until a deadline, map each result back by custom_id.
Every submitted id comes back as a Message or a ClaudeUnavailable (errored, expired, canceled, deadline, missing): none is dropped."""
import logging
import time
from typing import Any

from synapse.providers.errors import ModelUnavailable

log = logging.getLogger(__name__)
# below the studio worker's heartbeat horizon (12 beats of 600 s), so a waiting job never lapses its lease
DEADLINE_S = 5400.0
MAX_POLL_S = 120.0


def run_batch(batches: Any, requests: dict[str, dict], *, poll_s: float = 15.0, deadline_s: float = DEADLINE_S,
              sleep=time.sleep, clock=time.monotonic) -> dict[str, Any]:
    """`batches` is the SDK's messages.batches; `requests` maps custom_id to messages.create kwargs (model included)."""
    sent = batches.create(requests=[{"custom_id": cid, "params": p} for cid, p in requests.items()])
    log.info("batch %s submitted: %d requests, ids %s", sent.id, len(requests), sorted(requests))  # ids only, never content
    start, wait = clock(), poll_s
    while batches.retrieve(sent.id).processing_status != "ended":
        if clock() - start >= deadline_s:
            batches.cancel(sent.id)
            return {cid: ModelUnavailable("batch deadline") for cid in requests}
        sleep(wait)
        wait = min(wait * 2, MAX_POLL_S)
    out: dict[str, Any] = {cid: ModelUnavailable("batch result missing") for cid in requests}
    for row in batches.results(sent.id):
        if row.custom_id in out:
            kind = row.result.type
            out[row.custom_id] = row.result.message if kind == "succeeded" else ModelUnavailable(f"batch item {kind}")
    return out

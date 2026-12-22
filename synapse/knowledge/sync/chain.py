"""The hash link of the sync event log, shared by the knowledge service that writes it and the console that checks it. Pure."""
import hashlib
import json

EVENT_FIELDS = ("seq", "ts", "doc_id", "provider", "op", "result", "code", "sha", "index_version", "withdrawn_index_version")
GENESIS = "0" * 64


def chain_hash(prev: str, event: dict) -> str:
    """The hash of an event: the previous event's hash and the event's fields in a fixed order."""
    return hashlib.sha256((prev + json.dumps([event[f] for f in EVENT_FIELDS], separators=(",", ":"))).encode()).hexdigest()

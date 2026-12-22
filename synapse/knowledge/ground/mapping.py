"""The edge between a grounding provider's evidence and Synapse's own types: tier to labels, evidence to Passage.

Anything a provider sends that Synapse cannot trust becomes Unavailable, never a refusal: a refusal says the documents hold
no answer, and a provider that leaks a label or garbles a quote has told us nothing about the documents."""
import hashlib
import json
from dataclasses import dataclass
from datetime import date

from synapse.knowledge import search
from synapse.knowledge.passages import DOMAIN_TAGS, Passage
from synapse.knowledge.search import SearchResult

TIER_LABELS = {"unverified": ("public",), "verified": ("public", "verified")}
TRANSIENT = frozenset({"deadline", "step_limit"})   # a none that says nothing about the corpus


class Unavailable(Exception):
    """Any outcome that is not an answer: 5xx, 429, timeout, transport error, a body that breaks the contract. The reason is a fixed code."""

    def __init__(self, reason: str, retry_after_s: float = 0.0):
        super().__init__(reason)
        self.reason, self.retry_after_s = reason, retry_after_s


@dataclass(frozen=True)
class Grounded:
    result: SearchResult
    index_version: str
    cacheable: bool


def _str(v) -> bool:
    return isinstance(v, str) and bool(v)


def _passage(item, labels: frozenset[str], allow_old: bool) -> Passage:
    if not isinstance(item, dict) or not all(_str(item.get(k)) for k in ("id", "text", "sha256", "document_id")):
        raise Unavailable("schema")
    have = item.get("labels")
    if not isinstance(have, list) or not have or not all(_str(x) for x in have):
        raise Unavailable("labels")   # unlabelled is visible to nobody
    if not set(have) <= labels:
        raise Unavailable("labels")
    if hashlib.sha256(item["text"].encode("utf-8", "surrogatepass")).hexdigest() != item["sha256"].lower():
        raise Unavailable("sha256")
    try:
        effective = date.fromisoformat(item.get("effective_date"))   # the worker's currency check needs a real date
    except (TypeError, ValueError):
        raise Unavailable("date") from None
    old = item.get("superseded_by")
    if old is not None and not _str(old):
        raise Unavailable("schema")
    if old and not allow_old:
        raise Unavailable("currency")
    title, heading, tags = item.get("title", ""), item.get("heading_path", ""), item.get("tags", [])
    if not (isinstance(title, str) and isinstance(heading, str) and isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        raise Unavailable("schema")
    return Passage(item["id"], item["document_id"], title or item["document_id"], heading or title or item["document_id"],
                   "verified" if "verified" in have else "public", item["text"], old, effective.isoformat(), "",
                   tuple(t for t in tags if t in DOMAIN_TAGS))   # the answer record accepts only the closed tag set


def parse(raw: bytes, labels: frozenset[str], top_k: int, allow_old: bool) -> Grounded:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise Unavailable("json") from None
    if not isinstance(body, dict) or body.get("status") not in ("found", "none") or not _str(body.get("index_version")) \
            or not isinstance(body.get("provider"), dict) or not isinstance(body.get("evidence"), list):
        raise Unavailable("schema")
    flags = [body.get(k, False) for k in ("degraded", "low_confidence")]
    if not all(isinstance(f, bool) for f in flags):
        raise Unavailable("schema")
    degraded, low = flags
    if body["status"] == "none":
        if body["evidence"]:
            raise Unavailable("schema")
        if body.get("reason") in TRANSIENT:
            raise Unavailable(body["reason"])
        # any other reason, an unknown one too, is a final none
        return Grounded(SearchResult("not_in_context", 0.0, []), body["index_version"], not degraded)
    if not body["evidence"]:
        raise Unavailable("empty")
    passages = [_passage(e, labels, allow_old) for e in body["evidence"]][:top_k]
    # a low or degraded answer sits at the gate, so the reply offers the caller a human
    score = search.effective_threshold() if degraded or low else 1.0
    return Grounded(SearchResult("ok", score, [(p, score) for p in passages]), body["index_version"], not degraded)

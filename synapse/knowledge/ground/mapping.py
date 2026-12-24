"""The edge between a grounding provider's evidence and Synapse's own types: tier and agent to labels, evidence to Passage.

Anything a provider sends that Synapse cannot trust becomes Unavailable, never a refusal: a refusal says the documents hold
no answer, and a provider that leaks a label or garbles a quote has told us nothing about the documents."""
import hashlib
import json
import re
import unicodedata
import logging
from dataclasses import dataclass
from datetime import date

from synapse.knowledge.domain_pack import tags as domain_tags
from synapse.knowledge.passages import SHARED, Passage
from synapse.knowledge.result import SearchResult, effective_threshold

TIER_LABELS = {"unverified": ("public",), "verified": ("public", "verified")}
TRANSIENT = frozenset({"deadline", "step_limit"})   # a none that says nothing about the corpus
EVIDENCE_ID = re.compile(r"[A-Za-z0-9._:@#/-]{1,200}")   # no space or control character: the id reaches logs and spans
PREFIX = re.compile(r"[a-z][a-z0-9_-]{0,31}")   # a provider's declared name, the namespace of its ids
MAX_ITEM_CHARS = 50_000   # one evidence text; the body cap alone would let one item stall the trimming


class Unavailable(Exception):
    """Any outcome that is not an answer: 5xx, 429, timeout, transport error, a body that breaks the contract. The reason is a fixed
    code; "config_http_<status>" is a refusal of our own request (credentials, request shape), which is ours to fix, not an outage."""

    def __init__(self, reason: str, retry_after_s: float = 0.0, note: str = ""):
        super().__init__(reason)
        self.reason, self.retry_after_s, self.note = reason, retry_after_s, note   # note: a fixed sentence for the caller, built from dates only


@dataclass(frozen=True)
class Grounded:
    result: SearchResult
    index_version: str
    cacheable: bool
    low: bool = False   # the provider said low_confidence or degraded: the result sits at the gate
    confident: bool = False   # the reply carried low_confidence = false itself: an absent field is not confidence


def labels_for(tier: str, agent: str) -> tuple[str, ...]:
    """What the caller may read: the tier's labels, and the agent's own when call state names one (a document scoped to agent X is labelled agent:X)."""
    return (*TIER_LABELS[tier], *([f"agent:{agent}"] if agent else []))


def doc_labels(audience: str, scope: str) -> tuple[str, ...]:
    """The labels a document is written with (contract I6): a caller must hold ALL of them, so the audience's own label alone (a verified
    caller holds both public and verified), plus agent:<scope> when the document is scoped. The inverse of labels_for."""
    return (audience, *([f"agent:{scope}"] if scope and scope != SHARED else []))


def normalise(text: str) -> str:
    """The contract's text rule: NFKC, whitespace collapsed. The sha256 is over this."""
    return " ".join(unicodedata.normalize("NFKC", text).split())


def fold(text: str) -> str:
    """The form the host compares evidence in: normalise, with zero-width and other format characters (Unicode Cf) dropped first, as a provider
    may drop them from its quote. Only for comparison: the sha256 stays over normalise."""
    return normalise("".join(c for c in text if unicodedata.category(c) != "Cf"))


def _str(v) -> bool:
    return isinstance(v, str) and bool(v)


log = logging.getLogger("synapse.knowledge.ground")


def _passage(item, labels: frozenset[str], allow_old: bool, prefix: str, budget: int | None = None) -> Passage:
    if not isinstance(item, dict) or not all(_str(item.get(k)) for k in ("id", "text", "sha256", "document_id")):
        raise Unavailable("schema")
    if not EVIDENCE_ID.fullmatch(item["id"]):
        raise Unavailable("schema")
    have = item.get("labels")
    if not isinstance(have, list) or not have or not all(_str(x) for x in have):
        raise Unavailable("labels")   # unlabelled is visible to nobody
    if not set(have) <= labels:
        raise Unavailable("labels")
    text = normalise(item["text"])
    if not text or len(text) > MAX_ITEM_CHARS:
        raise Unavailable("oversize" if text else "schema")
    if hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() != item["sha256"].lower():
        raise Unavailable("sha256")
    try:
        effective = date.fromisoformat(item.get("effective_date"))   # the worker's currency check needs a real date
    except (TypeError, ValueError):
        raise Unavailable("date") from None
    old = item.get("superseded_by")
    if old is not None and not _str(old):
        raise Unavailable("schema")
    until = item.get("valid_until")
    if until is not None:
        try:
            until = date.fromisoformat(until).isoformat()
        except (TypeError, ValueError):
            raise Unavailable("date") from None
    if old and not allow_old:
        raise Unavailable("currency")
    sized = budget is not None
    if sized and len(text) > budget and item.get("exceeds_budget") is not True:   # the provider did not obey its budget: trim it as an unsized one
        log.warning("ground provider %s ignored evidence budget %d: item of %d chars, trimmed locally", prefix, budget, len(text))
        sized = False
    title, heading, tags = item.get("title", ""), item.get("heading_path", ""), item.get("tags", [])
    if not (isinstance(title, str) and isinstance(heading, str) and isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        raise Unavailable("schema")
    # namespaced, so two providers' ids never collide in a reply, the cache or the answer record
    return Passage(item["id"] if item["id"].startswith(f"{prefix}:") else f"{prefix}:{item['id']}", item["document_id"],
                   title or item["document_id"], heading or title or item["document_id"], "verified" if "verified" in have else "public",
                   text, old, effective.isoformat(), "", tuple(t for t in tags if t in domain_tags()),   # the answer record accepts only the closed tag set
                   valid_until=until, sized=sized,   # the two budget flags are advisory: a missing or non-bool value reads as false, never a refusal
                   evidence_truncated=sized and item.get("evidence_truncated") is True, exceeds_budget=sized and item.get("exceeds_budget") is True)


def parse(raw: bytes, labels: frozenset[str], top_k: int, allow_old: bool, prefix: str, budget: int | None = None) -> Grounded:
    """The one boundary: whatever shape the provider sends, the outcome is a Grounded or an Unavailable, never another exception.
    budget: the evidence budget the request carried; an item within it, or flagged exceeds_budget, is the provider's sized text."""
    try:
        return _parse(raw, labels, top_k, allow_old, prefix, budget)
    except Unavailable:
        raise
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        raise Unavailable("schema") from None


def _parse(raw: bytes, labels: frozenset[str], top_k: int, allow_old: bool, prefix: str, budget: int | None = None) -> Grounded:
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
        reason = body.get("reason")
        if isinstance(reason, str) and reason in TRANSIENT:
            raise Unavailable(reason)
        # any other reason, an unknown or a malformed one too, is a final none
        return Grounded(SearchResult("not_in_context", 0.0, []), body["index_version"], not degraded)
    if not body["evidence"]:
        raise Unavailable("empty")
    passages = [_passage(e, labels, allow_old, prefix, budget) for e in body["evidence"]]
    if len({p.passage_id for p in passages}) != len(passages):
        raise Unavailable("schema")   # two quotes under one id: the reply's citations would be ambiguous
    # a low or degraded answer sits at the gate, so the reply offers the caller a human
    score = effective_threshold() if degraded or low else 1.0
    return Grounded(SearchResult("ok", score, [(p, score) for p in passages[:top_k]]), body["index_version"], not degraded, degraded or low, body.get("low_confidence") is False)

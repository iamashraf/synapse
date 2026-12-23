"""What the host does with a provider's evidence before it can become a passage: each item must be part of an approved document that is routed to the provider and
that the caller may read, and a provider that does not judge keeps to its route's types. Pure: the lookup is given, and nothing here reads a file or logs text."""
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from synapse.knowledge.ground.mapping import doc_labels, fold
from synapse.knowledge.passages import SHARED, Passage

Scored = list[tuple[Passage, float]]
_NEGATION = re.compile(r"\b(?:not|no|never|none|cannot|without|neither|nor)\b|n['’]t\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?]\s|\|")   # a table cell ends a sentence too


@dataclass(frozen=True)
class ApprovedDoc:
    text: str   # the approved body, folded (mapping.fold)
    tags: frozenset[str]
    audience: str = "public"   # the host's own record: what the caller must hold to read it (labels come from here, not from the provider)
    scope: str = SHARED


Lookup = Callable[[str], ApprovedDoc | None]   # a document id to its approved text; None for a draft, a withdrawn or an unknown id
Routed = Callable[[ApprovedDoc], bool]   # whether the document is routed to the provider the evidence came from


def _is_part_of(quote: str, text: str) -> bool:
    """The quote is in the text, starts and ends on a word edge (not inside a word), and is not cut off from a negation earlier in its sentence.
    shortcut: a negation word list, not a parse; a negation far from the cut, or a qualifier after the quote's end, passes. The log-mode pass-rate run sets any further rule."""
    start = text.find(quote)
    while start != -1:
        end = start + len(quote)
        if ((start == 0 or not (quote[0].isalnum() and text[start - 1].isalnum()))
                and (end == len(text) or not (quote[-1].isalnum() and text[end].isalnum()))
                and not _NEGATION.search(_SENTENCE_END.split(text[:start])[-1])):
            return True
        start = text.find(quote, start + 1)
    return False


def verify(items: Scored, lookup: Lookup | None, routed: Routed, held: Iterable[str]) -> tuple[Scored, list[tuple[str, str]]]:
    """(the items whose text is part of their approved document, (passage id, reason) of the others). The document must be one the host can read, routed to
    the provider, and readable by the caller (`held`: the labels the caller holds). The text a provider quotes may start or end mid-sentence, so it is a part of
    the document, not the document."""
    kept, bad, held = [], [], set(held)
    for item in items:
        passage = item[0]
        doc = lookup(passage.doc_id) if lookup else None
        quote = fold(passage.text)
        if doc is None:
            bad.append((passage.passage_id, "document_unavailable"))
        elif not routed(doc):
            bad.append((passage.passage_id, "not_routed"))
        elif not set(doc_labels(doc.audience, doc.scope)) <= held:
            bad.append((passage.passage_id, "labels"))
        elif not quote or not _is_part_of(quote, doc.text):
            bad.append((passage.passage_id, "text_mismatch"))
        else:
            kept.append(item)
    return kept, bad


def in_scope(items: Scored, lookup: Lookup | None, tags: Iterable[str]) -> tuple[Scored, list[tuple[str, str]]]:
    """(the items whose document, by the host's own record and not the provider's claim, has at least one of the tags, (passage id, reason) of the others:
    document_unavailable when the host cannot read the document, else out_of_scope)."""
    wanted, kept, bad = set(tags), [], []
    for item in items:
        doc = lookup(item[0].doc_id) if lookup else None
        if doc is None:
            bad.append((item[0].passage_id, "document_unavailable"))
        elif doc.tags & wanted:
            kept.append(item)
        else:
            bad.append((item[0].passage_id, "out_of_scope"))
    return kept, bad

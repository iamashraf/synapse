"""What the host does with a provider's evidence before it can become a passage: each item must be part of an approved document, and a provider
that does not judge keeps to its route's types. Pure: the lookup is given, and nothing here reads a file or logs text."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from synapse.knowledge.ground.mapping import fold
from synapse.knowledge.passages import Passage

Scored = list[tuple[Passage, float]]


@dataclass(frozen=True)
class ApprovedDoc:
    text: str   # the approved body, folded (mapping.fold)
    tags: frozenset[str]


Lookup = Callable[[str], ApprovedDoc | None]   # a document id to its approved text; None for a draft, a withdrawn or an unknown id


def verify(items: Scored, lookup: Lookup | None) -> tuple[Scored, list[tuple[str, str]]]:
    """(the items whose text is part of their approved document, (passage id, reason) of the others). The text a provider quotes may start or end mid-sentence,
    so it is a substring of the document, not the document."""
    kept, bad = [], []
    for item in items:
        passage = item[0]
        doc = lookup(passage.doc_id) if lookup else None
        quote = fold(passage.text)
        if doc is None:
            bad.append((passage.passage_id, "document_unavailable"))
        elif not quote or quote not in doc.text:
            bad.append((passage.passage_id, "text_mismatch"))
        else:
            kept.append(item)
    return kept, bad


def in_scope(items: Scored, lookup: Lookup | None, tags: Iterable[str]) -> Scored:
    """The items whose document, by the host's own record and not the provider's claim, has at least one of the tags."""
    wanted = set(tags)
    return [i for i in items if lookup and (doc := lookup(i[0].doc_id)) is not None and doc.tags & wanted]

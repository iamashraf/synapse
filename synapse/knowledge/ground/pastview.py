"""A past-period answer as the host's own edition table dates it (contract v0.4 E16, E21). Split from the router: it reads no provider and sends nothing."""
import logging
from dataclasses import replace

from synapse.knowledge.editions import EditionTable
from synapse.knowledge.ground.mapping import Unavailable
from synapse.knowledge.ground.provider import Ask
from synapse.knowledge.pastrange import PastRange
from synapse.knowledge.result import SearchResult

log = logging.getLogger("synapse.knowledge.ground")


def overlaps(effective: str, until: str | None, window: PastRange) -> bool:
    """Whether an edition's period [effective, until) meets the asked one (E21). An old edition with no end is kept when it began by the end of the
    period; one that never was in force (an empty or inverted range) never is."""
    if until is not None and until <= effective:
        return False
    if window.end and effective > window.end.isoformat():
        return False
    return not (window.start and until is not None and until <= window.start.isoformat())


def in_range(name: str, retains: bool, ask: Ask, editions: EditionTable | None, result: SearchResult) -> SearchResult:
    """Each item takes the host's dates (a provider that differs is logged as drift). Only the editions of a lineage are held to the asked period (E21): a document
    that never changed (no link in the reply, none in the host's table) has no edition to choose between, so it is kept as it is. A provider that keeps no
    history, asked for a period and not for a date, answers only with an old edition it leaked, never with today's text as if it were the past. Nothing left is
    Unavailable, never a none, which says the documents hold no answer: no_edition_in_range, with a note of the earliest edition on file, only when the host's own
    table has no edition in the period; past_edition_missing when it has one the provider did not return."""
    if ask.window is None or not result.passages:
        return result
    items = []
    for ps, score in result.passages:
        if (ed := editions.get(ps.doc_id) if editions else None) and (ps.effective_date, ps.superseded_by, ps.valid_until) != (ed.effective, ed.superseded_by, ed.valid_until):
            log.warning("ground provider=%s drift on edition dates doc=%s", name, ps.doc_id)
        items.append((replace(ps, effective_date=ed.effective, superseded_by=ed.superseded_by, valid_until=ed.valid_until) if ed else ps, score))
    linked = {ps.doc_id for ps, _ in items if ps.superseded_by} | {ps.superseded_by for ps, _ in items if ps.superseded_by} | (editions.lineage_ids() if editions else frozenset())
    kept = [(ps, score) for ps, score in items if (overlaps(ps.effective_date, ps.valid_until, ask.window) if ps.doc_id in linked
                                                   else not (ask.as_of and ps.effective_date > ask.as_of.isoformat()))]   # a lone document is kept for a period, but never answers for a date before it existed
    if ask.as_of is None and not retains and not any(ps.superseded_by for ps, _ in kept):
        raise Unavailable("past_unsupported")
    if not kept:
        chain = editions.lineage_of({ps.doc_id for ps, _ in items}) if editions else []
        if any(overlaps(e.effective, e.valid_until, ask.window) for e in chain if not editions.store.is_purged(e.id)):   # on file, and the provider did not return it: a retry, never "no record". A purged edition is gone for good
            raise Unavailable("past_edition_missing")
        raise Unavailable("no_edition_in_range", note=f"The earliest edition on file is in force from {min([e.effective for e in chain] or [ps.effective_date for ps, _ in items])}.")
    if ask.window == PastRange():   # no period named ("it used to"): every edition, newest first
        kept.sort(key=lambda x: (x[0].effective_date, x[0].doc_id), reverse=True)
    return SearchResult(result.status, result.gate_score, kept)

"""The knowledge search of a hand-off, started before the new agent is up (HANDOFF_PRESEARCH=1, off by default).

A knowledge agent entered by a transfer answers the caller's earlier question in its first reply. Its transcript search
(knowledge_spec) cannot run for that reply: the hook sees only the agent's own speech-to-text, and the caller said the words to the
agent before it. Its own search would start only when its first reply begins, after the transfer line and the join. Here the
transfer tool call starts that search for the target, on the words the new agent will search, and parks it on the call. The new
agent's first look-up takes it (Grounding._carry) and its budget counts from the start; its PREFETCH_BUDGET and the client's
timeout are unchanged.

The search is the normal one (knowledge_search.ground: the same mask, past rule and scope). It is used only for the same target,
tags, words, masked query and past range, computed again when the new agent asks, so a policy or cue window that moved in between
sends nothing the normal path would not send. Any other search is cancelled and awaited before the new agent searches, and any search of the caller's later words waits for it: one search in flight per call, so a provider never gets two."""
import asyncio
import logging
import os
import time

from synapse.knowledge.answers import is_routing
from synapse.workers.base import CallDeps
from synapse.workers.common import scrub_ctx
from synapse.workers.knowledge_search import Searching, earlier_question, ground, last_user, masked_query, past_of
from synapse.workers.pinned import lookup

log = logging.getLogger(__name__)

ENV = "HANDOFF_PRESEARCH"
KNOWLEDGE = "search_knowledge"  # the grant of an agent that grounds its replies


def enabled() -> bool:
    return os.environ.get(ENV) == "1"


class Presearch:
    def __init__(self, key: tuple, task: asyncio.Task, at: float):
        self.key, self.task, self.at = key, task, at  # at: loop time the search started, which the prefetch budget counts from
        self.marks: dict[str, float] = {}  # the search's stages, for the turn that takes it
        self.into: dict[str, float] | None = None
        self.sent_n, self.count = 0, None  # /search requests so far; once the turn takes it, the turn's own counter

    def sent(self) -> None:
        if self.count is None:
            self.sent_n += 1
        else:
            self.count()

    def mark(self, stage: str) -> None:
        now = time.monotonic()
        self.marks.setdefault(stage, now)
        if self.into is not None:
            self.into.setdefault(stage, now)


def key(deps: CallDeps, label: str, tags: tuple[str, ...], raw: str) -> tuple:
    return label, tuple(tags), raw, masked_query(raw, deps), past_of(raw, deps)


def asked(items: list) -> str:
    """The words a handed-off knowledge agent's first reply searches: the caller's last line, or the question before it when
    that line only asks to be moved."""
    at = last_user(items)
    return "" if at is None else earlier_question(items[:at]) if is_routing(items[at].text_content or "") else items[at].text_content or ""


async def begin(deps: CallDeps, session, target: str) -> None:
    """The transfer to `target` is allowed by call-state: search for its first reply now, where the normal path would search for it.
    Called only after that allow, so a transfer call-state refuses never sends the caller's words to a provider."""
    await drop(deps)
    if not enabled() or deps.knowledge is None or KNOWLEDGE not in (pinned := lookup(target)).grants:  # transfer has checked the target is pinned
        return
    raw = asked(scrub_ctx(session.history, False).items)
    if not (raw and Searching._searches_for(raw)):
        return
    p = Presearch(key(deps, target, pinned.tags, raw), None, asyncio.get_running_loop().time())
    p.task = asyncio.create_task(ground(deps.knowledge, raw, deps, pinned.tags, "", p.mark, p.sent, speculative=True))
    p.task.add_done_callback(lambda t: t.cancelled() or t.exception())  # an unused one's error is not "never retrieved"
    deps.presearch = p


async def drop(deps: CallDeps) -> None:
    """The search is of no use (the agent it was for is gone, or another search is about to start): cancel it and wait for
    its task to end. That wait is the client's only: the service cancels the provider request when the connection closes."""
    p, deps.presearch = deps.presearch, None
    if p is not None:
        p.task.cancel()
        for e in await asyncio.gather(p.task, return_exceptions=True):
            if isinstance(e, Exception):
                log.debug("a dropped presearch ended with an error", exc_info=e)


async def claim(deps: CallDeps, want: tuple) -> Presearch | None:
    """The parked search when it is exactly `want`; any other is cancelled, and finished cancelling before the caller searches."""
    if (p := deps.presearch) is not None and p.key == want and not p.task.cancelled():
        deps.presearch = None
        return p
    await drop(deps)
    return None

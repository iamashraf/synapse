"""The repeat-caller offer (SYNAPSE_MEMORY_OFFER=1, off by default): once per call, right after the caller is verified, code
says one fixed line naming the open item of the caller's newest earlier call. The item is the code-written episode `pending`
string ("freeze debit card"), matched against a closed list; memory text and facts are never read. A yes only adds a hint to
the model's context: the normal tool still reads back and waits for its own yes."""
import asyncio
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from livekit.agents import llm

log = logging.getLogger("synapse.workers.memory_offer")
ITEM = re.compile(r"(freeze|replace) (debit|credit) card")  # exactly what call-state writes with set_pending
DEFAULT_DAYS = 7


def enabled() -> bool:
    return os.environ.get("SYNAPSE_MEMORY_OFFER") == "1"


def window() -> timedelta:
    try:
        return timedelta(days=float(os.environ.get("SYNAPSE_MEMORY_OFFER_DAYS", DEFAULT_DAYS)))
    except ValueError:
        return timedelta(days=DEFAULT_DAYS)


def pick(pack: dict, now: datetime | None = None) -> str | None:
    """The item to offer from a recall pack, or None. Only the newest episode counts (an older open one was followed by a
    later call), it must be open or dropped with exactly one pending item on the closed list, and young enough."""
    eps = pack.get("episodes") or []
    if not eps or eps[0].get("outcome") not in ("open", "dropped") or len(eps[0].get("pending") or []) != 1:
        return None
    if not ITEM.fullmatch(item := eps[0]["pending"][0]):
        return None
    try:
        ts = datetime.fromisoformat(eps[0]["ts"])
    except (KeyError, TypeError, ValueError):
        return None
    ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return item if (now or datetime.now(timezone.utc)) - ts <= window() else None


def code(item: str) -> str:  # the audit form: "freeze debit card" -> "freeze_debit_card"
    return item.replace(" ", "_")


async def report(deps, event: str, item: str) -> None:
    try:
        await deps.client.memory_offer(event, code(item))
    except Exception as e:  # the type only: the audit row must never stop the call
        log.warning("call %s: memory offer row not written: %s", deps.call_id, type(e).__name__)


async def offer_after_verify(deps, session) -> bool:
    """Say the offer once, when the caller has just verified. True when it was said (the caller's next words answer it)."""
    from synapse.workers.base import start_recall
    from synapse.workers.common import RECALL_WAIT
    if not enabled() or deps.offer_made or deps.forgotten or deps.memory is None:
        return False
    deps.offer_made = True  # once per call, whatever happens below
    try:
        start_recall(deps, await deps.client.get_record())
        if deps.recall_task is not None:
            await asyncio.wait_for(asyncio.shield(deps.recall_task), RECALL_WAIT)
    except Exception as e:  # no recall in time: no offer, the call goes on
        log.warning("call %s: no offer, recall not ready: %s", deps.call_id, type(e).__name__)
        return False
    if deps.forgotten or not deps.offer_item:
        return False
    item = deps.offer_item
    arm_when_heard(deps, session.say(deps.lines.memory_offer(item)), item)
    await report(deps, "made", item)
    return True


def arm_when_heard(deps, handle, item: str) -> None:
    """Open the offer once its question was heard: played to the end, or cut after the question (the played text). A
    line the caller cut before the question never makes their next words an answer to it."""
    def done(h) -> None:
        played = " ".join(getattr(i, "text_content", "") or "" for i in getattr(h, "chat_items", None) or []
                          if getattr(i, "role", None) == "assistant")
        if not getattr(h, "interrupted", False) or "?" in played:
            deps.offer_open = item
    if hasattr(handle, "add_done_callback"):
        handle.add_done_callback(done)
    else:
        deps.offer_open = item


async def answer_offer(deps, text: str, turn_ctx, agent_ctx) -> None:
    """The caller's first words after the offer. A plain yes (the same code decision as every confirmation) adds the hint;
    a no, 'something else' or any other request drops it for the call. One audit row either way."""
    from synapse.workers.common import answer
    item, deps.offer_open = deps.offer_open, None
    if item is None:
        return
    verdict = answer(text, "", "")
    await report(deps, {"yes": "accepted", "no": "declined"}.get(verdict, "ignored"), item)
    if verdict == "yes":
        note = llm.ChatMessage(role="system", content=[deps.lines.memory_offer_hint(item)])
        turn_ctx.items.append(note)
        agent_ctx.items.append(note)

"""The offer of a person a knowledge reply speaks: kept for the caller's next turn, and a plain yes to it escalates the
question with its passages. workers.knowledge.Grounding mixes it in."""
import json
import logging
import time

from livekit.agents import StopResponse, llm

from synapse.guard import mask_display
from synapse.knowledge.escalation import (
    AttachedPassage,
    KnowledgeAttachment,
    offer_trigger,
    regulated_topic,
)
from synapse.workers import lines
from synapse.workers.base import CallDeps
from synapse.workers.common import VAD_PREFIX_PADDING
from synapse.workers.escalation_lines import ESCALATION, escalation_line
from synapse.workers.human import speak_answer
from synapse.workers.knowledge_offer import _is_no, _is_yes, _Offer, _reply_speech

log = logging.getLogger("synapse.workers.knowledge")  # one logger for the grounding of a reply, whichever part logs


class Offering:
    """The offer half of Grounding. The host gives session, label, _asked, _low, _gate, _open, _speech, _can_escalate and
    _escalation_note."""

    def _init_offer(self) -> None:
        self._pending: _Offer | None = None  # the offer, until the next turn
        self._offer_ended = 0.0

    def _arm_offer(self, aid: str, status: str, passages, shown, spoken: str) -> str | None:
        """Keep the offer for the caller's next turn when this reply spoke one; it counts only if its line was in what was
        said, and is answerable only once its speech has finished playing (see _answer_offer)."""
        speech, self._speech = self._speech or _reply_speech(), None
        if speech is None or not self._can_escalate():
            return None
        topic = regulated_topic(self._asked)
        trigger = offer_trigger(status, topic, self._low)
        line = {"regulated_topic": lines.REGULATED_OFFER, "knowledge_refused": lines.HUMAN_OFFER, "low_confidence": lines.HUMAN_OFFER}.get(trigger)
        if line is None or line not in spoken:
            return None
        fields = dict(question=mask_display(self._asked)[:300], agent=self.label, status=status,
                      gate_score=self._gate, cited=list(passages)[:6])
        keys = ("passage_id", "document", "heading_path", "effective_date")
        try:
            att = KnowledgeAttachment(**fields, passages=[AttachedPassage(**{k: p[k] for k in keys}, text=p["text"][:1200]) for p in list(shown)[:6]])
        except ValueError:
            att = KnowledgeAttachment(**fields, passages=[])
        self._pending = _Offer(trigger, topic or trigger, att.model_dump(), speech, aid)
        speech.add_done_callback(self._offer_done)
        return "offered"

    def _offer_done(self, speech) -> None:
        self._offer_ended = time.time()

    async def _answer_offer(self, new_message: llm.ChatMessage) -> None:
        """The caller's turn after an offer: a plain yes escalates and ends the turn; anything else lets the offer lapse.
        A turn heard before the offer finished playing is not an answer to it, whatever it says."""
        pending, self._pending = self._pending, None
        if pending is None:
            return
        trigger, reason, attachment, speech, aid = pending
        started = (new_message.metrics or {}).get("started_speaking_at")
        heard = speech.done() and not speech.interrupted \
            and not (started is not None and started < self._offer_ended - VAD_PREFIX_PADDING)
        if not heard or not _is_yes(new_message.text_content or ""):
            self._escalation_note = "declined" if heard and _is_no(new_message.text_content or "") else "lapsed"
            return
        deps: CallDeps = self.session.userdata
        try:
            reply = await deps.client.escalate(trigger, reason, attachment)
            state, eid = reply.get("state"), reply.get("eid")
        except Exception as e:
            log.warning("call %s: escalation failed: %s", deps.call_id, type(e).__name__)
            status, line = "failed", lines.ESCALATION_FAILED
        else:
            if state != "unstaffed" and reply.get("mode") != "waiting":
                log.warning("call %s: escalation answered with state %s", deps.call_id, state)
            else:
                deps.unstaffed = True
            if self._open is not None and self._open["answer_id"] == aid:
                self._open["escalation_eid"] = eid
            status, line = "noted", None
            if any(escalation_line(d.get("key", "")) for d in reply.get("directives") or []):
                speak_answer(deps, self.session, reply)
            elif reply.get("mode") == "waiting":  # queued for a person, whatever the directives say: never "nobody is available"
                speak_answer(deps, self.session, reply)
                line = ESCALATION["queued"]
            else:
                status, line = ("noted", lines.ESCALATION_NOTED) if state == "unstaffed" else ("unclear", lines.UNAVAILABLE)
        log.info(json.dumps({"event": "knowledge_escalation", "call_id": deps.call_id, "agent": self.label, "escalation": status}))
        if line:
            self.session.say(line)
        raise StopResponse()

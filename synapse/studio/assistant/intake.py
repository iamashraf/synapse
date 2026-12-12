"""What an admin may send the assistant. A secret blocks the whole message before anything is stored. Text that only
looks like an injection is flagged, not blocked, so the quoting layer can say so."""
import re
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field, StringConstraints, ValidationError

from synapse.guard import mask_display, redact_keypad, screen
from synapse.studio.api.errors import ApiError
from synapse.studio.blocks.common import Strict

MAX_TEXT, MAX_ATTACHMENT, MAX_ATTACHMENTS = 2000, 8192, 3
_DIGITS = re.compile(r"[0-9](?:[ -]?[0-9]){7,}")  # 8 or more digits: covers every card number, Luhn-valid or not
_DATE = re.compile(r"\b(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\b(?![ -]?\d)")  # an ISO date is not a card number
_CUE = re.compile(r"(?i)\b(?:pin|passcode|cvv|cvc|csc)\b")
_PIN = re.compile(r"(?i)\b(?:pin|passcode|cvv|cvc|csc)\b[^\d\n]{0,20}\d{3}")
_JWT = re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+")
_KEY_BLOCK = re.compile(r"-----BEGIN")
_TOKEN = re.compile(r"(?i)\b(?:key|secret|token|password|bearer)\b[^A-Za-z0-9\n]{0,4}[A-Za-z0-9_\-+/=]{24,}")


class Attachment(Strict):
    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._ -]{1,60}$")]
    text: str = Field(max_length=MAX_ATTACHMENT)


class UserMessage(Strict):
    text: str = Field(max_length=MAX_TEXT)
    attachments: list[Attachment] = Field(default=[], max_length=MAX_ATTACHMENTS)


@dataclass(frozen=True)
class Part:
    name: str  # "text" for the typed text, else the attachment's name
    text: str
    flagged: bool


@dataclass(frozen=True)
class IntakeResult:
    text: str  # masked (guard.mask_display): what is stored and what the model reads
    flagged: bool
    attachments: tuple[Part, ...]

    def payload(self) -> dict:
        return {"text": self.text, "attachments": [{"name": a.name, "text": a.text} for a in self.attachments]}


def parse_message(raw: object) -> UserMessage:
    """Validate a request body. Too large is 413 (large pastes must be attachments); any other fault is 400."""
    if isinstance(raw, dict):
        if len(str(raw.get("text", ""))) > MAX_TEXT:
            raise ApiError(413, "too_large")
        atts = raw.get("attachments")
        if isinstance(atts, list) and any(isinstance(a, dict) and len(str(a.get("text", ""))) > MAX_ATTACHMENT for a in atts):
            raise ApiError(413, "too_large")
    try:
        return UserMessage.model_validate(raw)
    except ValidationError:
        raise ApiError(400, "bad_request") from None


def _secret(text: str) -> bool:
    return bool(_DIGITS.search(_DATE.sub(" ", text)) or _PIN.search(text) or _JWT.search(text) or _KEY_BLOCK.search(text)
                or _TOKEN.search(text) or (_CUE.search(text) and redact_keypad(text) != text))


def intake(msg: UserMessage) -> IntakeResult:
    """Raises ApiError(400, secret_in_message) with nothing of the text in it. What passes is masked by the shared chain
    (mask_display), so a number the block rules miss ("4_8_2_1", "four eight two one") never reaches the model or the store."""
    if any(_secret(t) for t in (msg.text, *(a.text for a in msg.attachments))):
        raise ApiError(400, "secret_in_message")
    return IntakeResult(mask_display(msg.text), screen(msg.text).flagged,
                        tuple(Part(a.name, mask_display(a.text), screen(a.text).flagged) for a in msg.attachments))


def stored(payload: dict) -> IntakeResult:
    """A stored admin message (already masked by `intake`) for the model: only the flags are worked out again. It is not
    checked against the size limits or the secret rules again, so one old row can never fail every later turn."""
    return IntakeResult(payload["text"], screen(payload["text"]).flagged,
                        tuple(Part(a["name"], a["text"], screen(a["text"]).flagged) for a in payload.get("attachments", [])))

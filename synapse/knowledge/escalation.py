"""When the bank offers a human, and what goes with the request. Pure on purpose: pydantic and the standard library
only, so call-state and the worker import it without the knowledge stack."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_ATTACHMENT_BYTES = 12_288  # call-state's cap on the attachment; the model enforces the same number

REGULATED_TOPICS: dict[str, re.Pattern] = {k: re.compile(rf"\b(?:{v})\b", re.I) for k, v in {
    "complaint": r"complain\w*|ombudsman",
    "bereavement": r"died|deaths?|passed away|deceased|bereave\w*|executor|probate",
    "fraud": r"scam\w*|(?:de)?fraud\w*|tricked|stolen money|unauthori[sz]ed",
    "financial_difficulty": r"can't pay|cannot pay|can't afford|arrears|in debt|missed (?:a )?payment|struggling to pay",
    "vulnerability": r"disabled|disabilit(?:y|ies)|carers?|mental health|vulnerab\w*",
    "legal": r"solicitor|lawyer|court|power of attorney|bankrupt",
    "investment": r"invest(?:s|ed|ing|ment|ments|or|ors)?|shares|stocks|pension transfer|crypto",
}.items()}

Trigger = Literal["caller_request", "knowledge_refused", "regulated_topic", "low_confidence"]


def regulated_topic(text: str) -> str | None:
    """The first regulated topic the caller's words touch. Every pattern is word-bounded; stems take suffixes ("complain\\w*") or an
    explicit list ("investing" and "investment", not "investigate"). shortcut: English forms only, widen when a real call shows a miss."""
    return next((k for k, p in REGULATED_TOPICS.items() if p.search(text.replace("’", "'"))), None)


def offer_trigger(status: str, topic: str | None, low_confidence: bool) -> Trigger | None:
    if status in ("replaced", "refused_in_code"):
        return "knowledge_refused"
    if status in ("ack", "unavailable"):
        return None
    if topic:
        return "regulated_topic"
    return "low_confidence" if low_confidence else None


class AttachedPassage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passage_id: str = Field(max_length=80)
    document: str = Field(max_length=120)
    heading_path: str = Field(max_length=200)
    effective_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    text: str = Field(max_length=1200)  # bank text, kept as data: nothing reads it as an instruction


class KnowledgeAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=300)  # already masked by the worker
    agent: str = Field(max_length=40)
    answer_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    status: str = Field(max_length=20)
    gate_score: float | None = None
    passages: list[AttachedPassage] = Field(max_length=6)
    cited: list[str] = Field(max_length=6)

    @model_validator(mode="after")
    def _small_enough(self):
        if attachment_json_size(self) > MAX_ATTACHMENT_BYTES:
            raise ValueError("attachment too large")
        return self


def attachment_json_size(a: KnowledgeAttachment) -> int:
    return len(a.model_dump_json().encode())


class EscalateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trigger: Trigger
    reason: str = Field(min_length=1, max_length=200)
    attachment: KnowledgeAttachment | None = None

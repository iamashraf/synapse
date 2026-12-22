"""When the bank offers a human, and what goes with the request. Pure on purpose: pydantic and the standard library
only, so call-state and the worker import it without the knowledge stack."""
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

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
    explicit list ("investing" and "investment", not "investigate")."""
    return next((k for k, p in REGULATED_TOPICS.items() if p.search(text.replace("’", "'"))), None)


def offer_trigger(status: str, topic: str | None, low_confidence: bool) -> Trigger | None:
    if status in ("replaced", "refused_in_code", "model_error", "unavailable"):   # a failed search is an error: errors go to a person
        return "knowledge_refused"
    if status in ("ack", "unclear"):
        return None
    if topic:
        return "regulated_topic"
    return "low_confidence" if low_confidence else None


def is_iso_date(v) -> bool:
    """A real calendar date as ASCII YYYY-MM-DD. The one check the model and the engine's masking exemption both use ([0-9], not
    \\d: Arabic-Indic and fullwidth digits are not dates), so a card or PIN cannot ride in the one field the mask lets through."""
    if not isinstance(v, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", v) is None:
        return False
    try:
        date.fromisoformat(v)
    except ValueError:
        return False
    return True


class AttachedPassage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    passage_id: str = Field(max_length=80)
    document: str = Field(max_length=120)
    heading_path: str = Field(max_length=200)
    effective_date: str = Field(max_length=10)
    text: str = Field(max_length=1200)  # bank text, kept as data: nothing reads it as an instruction

    @field_validator("effective_date")
    @classmethod
    def _a_real_date(cls, v: str) -> str:
        if not is_iso_date(v):
            raise ValueError("effective_date must be a real YYYY-MM-DD date")
        return v


class KnowledgeAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(max_length=300)  # already masked by the worker
    agent: str = Field(max_length=40)
    status: str = Field(max_length=20)
    gate_score: float | None = Field(None, ge=0, le=1, allow_inf_nan=False, strict=True)  # the worker clamps the cosine into [0, 1]
    passages: list[AttachedPassage] = Field(max_length=6)
    cited: list[str] = Field(max_length=6)

    @field_validator("gate_score")
    @classmethod
    def _coarse(cls, v: float | None) -> float | None:
        return None if v is None else round(v, 3)  # stored verbatim, a PAN would fit behind "0."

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

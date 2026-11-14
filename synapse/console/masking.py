"""Masking for everything that leaves the gateway about a call. Defence in depth: call-state masks too.

`Masked` fields run `mask_text` on validation; `Safe` fields are format-constrained (ids, times, enums).
`check_models` refuses a response model with any other `str` field, so new free text cannot slip through.
"""
import re
import typing
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, Field

_PIN = re.compile(r"(?i)(\b(?:pin|passcode)\b[^\d\n]{0,15})\d{3,8}\b")
_CARD = re.compile(r"\b\d(?:[ -]?\d){12,18}\b")
_TOKEN = re.compile(r"(?i)\b(?:bearer|token)\b([\s:=]+)[A-Za-z0-9._~+/=-]{8,}|\b(?:sk|tok|pk)_[A-Za-z0-9_]{8,}")
_CUST = re.compile(r"(?i)\bcust(?:omer)?(?:[ _-]?id)?[ :=_-]*[A-Za-z]{0,3}[-_]?\d{3,}\b")


def mask_text(text: str) -> str:
    text = _PIN.sub(lambda m: m.group(1) + "****", text)
    text = _TOKEN.sub("[token]", text)
    text = _CUST.sub("[customer]", text)
    return _CARD.sub(lambda m: "****" + re.sub(r"\D", "", m.group(0))[-4:], text)


def mask_value(v: Any) -> Any:
    if isinstance(v, str):
        return mask_text(v)
    if isinstance(v, dict):
        return {k: mask_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [mask_value(x) for x in v]
    return v


class _Safe:
    pass


Masked = Annotated[str, AfterValidator(mask_text), Field(max_length=2000)]
Safe = Annotated[str, _Safe(), Field(max_length=200)]


def _bare_str(ann) -> bool:
    if typing.get_origin(ann) is Annotated:
        base, *meta = typing.get_args(ann)
        if any(isinstance(m, _Safe) for m in meta) or any(isinstance(m, AfterValidator) and m.func is mask_text for m in meta):
            return False
        return _bare_str(base)
    if ann is str:
        return True
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return False  # checked as a model of its own
    return any(_bare_str(a) for a in typing.get_args(ann))


def check_models(models) -> None:
    seen, todo = set(), list(models)
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        seen.add(m)
        for name, f in m.model_fields.items():
            ann = typing.Annotated[(f.annotation, *f.metadata)] if f.metadata else f.annotation
            if _bare_str(ann):
                raise ValueError(f"{m.__name__}.{name} is free text not marked Masked or Safe")
            todo += [a for a in _walk(ann) if isinstance(a, type) and issubclass(a, BaseModel)]


def _walk(ann):
    yield ann
    for a in typing.get_args(ann):
        yield from _walk(a)

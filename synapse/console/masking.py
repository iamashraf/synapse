"""Masking for everything that leaves the gateway about a call. Defence in depth: call-state masks too.

ONE masker: the house `synapse.guard.mask_display`; `mask_text` is a thin wrapper and there is no second regex set.
`Masked` fields run it on validation. `safe(pattern)` fields are format-checked instead (ids, times, names, enums):
strict ones reject a bad value, lenient ones become null with one log line carrying the call id and never the value.
`check_models` refuses a response model with any other `str` field, or a Safe field declared without a pattern.
"""
import json
import logging
import re
import typing
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, BeforeValidator

from synapse.guard import PUBLIC_VALUE, mask_display, mask_keeping
from synapse.ids import STAFF_ID

log = logging.getLogger("synapse.console")


def mask_text(text: str) -> str:
    return text if STAFF_ID.fullmatch(text) else mask_display(text)  # a staff id is a key, not a number: the masker would eat its digits


_STAMP = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z"
# keys whose values are ids, times and enums: they pass ONLY when they fully match (or are None), never unchecked
FORMATS = {k: re.compile(p) for k, p in {
    "id": r"[0-9a-f]{32}", "trace_id": r"[0-9a-f]{32}", "trace_ref": r"trace:[0-9a-f]{32}", "sha256": r"[0-9a-f]{64}",
    "at": _STAMP, "started_at": _STAMP, "step_entered_at": _STAMP, "state": r"live|ended",
    "who": r"caller|agent|system|person", "next": r"[A-Za-z0-9_-]{1,64}", "can": r"[a-z]+\.[a-z]+"}.items()}


def _checked(key: str, v: Any) -> Any:
    rx = FORMATS[key]
    if key == "can":
        return [x for x in v if isinstance(x, str) and rx.fullmatch(x)] if isinstance(v, list) else None
    if v is None or (isinstance(v, str) and rx.fullmatch(v)):
        return v
    return mask_text(v) if isinstance(v, str) else None  # a non-matching string is masked, anything else dropped


def mask_value(v: Any, key: str | None = None) -> Any:
    if key == "flag":
        return None
    if key in FORMATS:
        return _checked(key, v)
    if isinstance(v, str):
        return mask_text(v)
    if isinstance(v, dict):
        return {k: mask_value(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [mask_value(x, key) for x in v]
    return v


class _Safe:
    def __init__(self, pattern: str | None):
        self.pattern = pattern


TEXT_MAX = 2000


def mask_capped(text: str) -> str:
    """Mask first, then cap: cutting first could leave half a secret that no longer matches."""
    return mask_text(text)[:TEXT_MAX]


def mask_doc_capped(text: str) -> str:
    """mask_capped for a document's title and preview (staff-facing, written by staff): a plain year stays readable."""
    return mask_display(text, years=True)[:TEXT_MAX]


def mask_kept(text: str, info) -> str:
    """mask_capped, except the declared-public values the model's `public` field (declared before this one) lists, which
    pass where they stand whole as a JSON value (guard.mask_keeping). No `public`: the same as mask_capped."""
    return mask_keeping(text, info.data.get("public") or [], mask_text)[:TEXT_MAX]


Masked = Annotated[str, AfterValidator(mask_capped)]
KeptMasked = Annotated[str, AfterValidator(mask_kept)]  # a model using it declares `public: list[PublicValue]` first
DocMasked = Annotated[str, AfterValidator(mask_doc_capped)]
Safe = Annotated[str, _Safe(None)]


def safe(pattern: str, *, lenient: bool = False, mask: bool = False):
    """A str that must fully match `pattern`. lenient: a mismatch becomes None (and one log line); else it is an error.
    mask: the matching value also goes through the house masker (a name such as pin_4821 still matches an identifier)."""
    rx = re.compile(pattern)

    def check(v, info):
        if v is None and lenient:
            return None
        if isinstance(v, str) and rx.fullmatch(v):
            return mask_text(v) if mask else v
        if not lenient:
            raise ValueError("format")
        call_id = (info.context or {}).get("call_id") or (info.data or {}).get("id")
        log.warning(json.dumps({"event": "unsafe_field", "field": info.field_name, "call_id": call_id}))
        return None
    return Annotated[str | None if lenient else str, _Safe(pattern), BeforeValidator(check)]


PublicValue = safe(PUBLIC_VALUE)  # one declared-public value the worker listed (workers/mcp_tools.py public_values)


def _bare_str(ann) -> bool:
    if typing.get_origin(ann) is Annotated:
        base, *meta = typing.get_args(ann)
        if any(isinstance(m, _Safe) for m in meta) or any(isinstance(m, AfterValidator) and m.func in (mask_capped, mask_doc_capped, mask_kept) for m in meta):
            return False
        return _bare_str(base)
    if ann is str:
        return True
    if isinstance(ann, type) and issubclass(ann, BaseModel):
        return False
    return any(_bare_str(a) for a in typing.get_args(ann))


def _walk(ann):
    yield ann
    for a in typing.get_args(ann):
        yield from _walk(a)
    if typing.get_origin(ann) is Annotated:
        yield from (m for m in typing.get_args(ann)[1:])


def check_models(models) -> None:
    seen, todo = set(), list(models)
    while todo:
        m = todo.pop()
        if m in seen:
            continue
        seen.add(m)
        for name, f in m.model_fields.items():
            ann = typing.Annotated[(f.annotation, *f.metadata)] if f.metadata else f.annotation
            nodes = list(_walk(ann))
            if any(isinstance(n, _Safe) and not n.pattern for n in nodes):
                raise ValueError(f"{m.__name__}.{name} is a Safe field without a pattern")
            if _bare_str(ann):
                raise ValueError(f"{m.__name__}.{name} is free text not marked Masked or Safe")
            todo += [a for a in nodes if isinstance(a, type) and issubclass(a, BaseModel)]

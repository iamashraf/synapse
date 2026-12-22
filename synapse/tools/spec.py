"""The typed definition of every tool an agent can call. No worker import, so flow/, studio/, call-state and the
console can all read it. The built-in specs derive from synapse.studio.catalogue; only the rows below are new data."""
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import AliasPath, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, create_model, field_validator, model_validator

from synapse import tiers
from synapse.flow.model import Name
from synapse.knowledge.timeout import knowledge_timeout_s
from synapse.studio.catalogue import IMPLS

if TYPE_CHECKING:
    from synapse.console.tools_api import Connector

Kind = Literal["lookup", "bank_action", "session", "memory", "knowledge", "connector", "control"]


class ToolSpec(BaseModel, frozen=True):
    model_config = ConfigDict(extra="forbid")

    name: Name
    kind: Kind
    title: Annotated[str, StringConstraints(max_length=60)]
    description: Annotated[str, StringConstraints(max_length=300, pattern=r"^[^\x00-\x1f\x7f]*$")] = ""  # one line, shown to the model
    input: type[BaseModel] | None = None  # None: livekit builds it from the method's signature (built-ins)
    output: type[BaseModel] | None = None  # None: the result is text
    side_effect: Literal["read", "write"]
    confirm: Literal["none", "readback"] = "none"
    min_tier: str
    data_class: Literal["public", "personal"]
    timeout_s: float = Field(ge=0.5, le=30)
    retries: int = Field(default=0, ge=0, le=2)
    breaker: str | None = None
    max_calls: int

    @field_validator("min_tier")
    @classmethod
    def _tier(cls, v: str) -> str:
        if v not in tiers.TIERS:
            raise ValueError(f"not one of {tiers.TIERS}")
        return v

    @model_validator(mode="after")
    def _read_only_retries(self):
        if self.retries and self.side_effect != "read":  # a write never runs again without a status check
            raise ValueError("only a read may retry")
        return self


class ToolOutcome(BaseModel, frozen=True):
    status: Literal["ok", "refused", "unavailable", "unknown"]
    reason: str  # a code from synapse/audit/reasons.py, never free text
    data: BaseModel | str | None = None
    attempts: int = 1


@dataclass(frozen=True)
class Param:
    """One typed connector param from the owner file. The pattern is required: the value lands in the owner's URL."""
    pattern: str
    type: Literal["string", "number", "integer"] = "string"
    description: str = ""
    minimum: float | None = None
    maximum: float | None = None
    decimals: int = 4


@dataclass(frozen=True)
class ResultField:
    """One declared result field: a dotted path into the upstream JSON and the type it must have there."""
    path: str
    type: Literal["string", "number", "integer"]


def format_number(v: float, decimals: int) -> str:
    """Rounded, fixed-point, no exponent, trailing zeros and dot stripped, so the owner's regex sees 40.7128, never 4.07e1."""
    s = f"{round(v, decimals):.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


CONTROL: frozenset[str] = frozenset({"transfer", "request_human", "end_call"})
_CONTROL_TITLES = {"transfer": "Transfer to another agent", "request_human": "Hand the call to a person", "end_call": "End the call"}
# No call action marks these state-changing, but each one changes the call: verify_caller sets the tier, forget_me deletes data.
_WRITES = frozenset({"verify_caller", "forget_me"})
_PUBLIC = frozenset({"search_knowledge"})
# Not a bound on a whole tool call: request_freeze, order_replacement_card, forget_me and verify_caller wait inside the tool for the caller's answer.
TIMEOUTS: dict[str, float] = {**{i.id: 10.0 for i in IMPLS}, **dict.fromkeys(CONTROL, 10.0), "search_knowledge": knowledge_timeout_s()}


def builtin_specs() -> dict[str, ToolSpec]:
    out = {i.id: ToolSpec(
        name=i.id, kind=i.kind, title=i.title, min_tier=i.min_tier, max_calls=i.max_calls, timeout_s=TIMEOUTS[i.id],
        side_effect="write" if i.state_changing or i.id in _WRITES else "read", confirm=i.confirm or "none",
        data_class="public" if i.id in _PUBLIC else "personal") for i in IMPLS}
    out |= {n: ToolSpec(name=n, kind="control", title=_CONTROL_TITLES[n], side_effect="write", min_tier="unverified",
                        data_class="personal", timeout_s=TIMEOUTS[n], max_calls=1) for n in CONTROL}
    return out


class BadShape(Exception):
    """The upstream body is not JSON, or a declared field is missing or has the wrong type."""


_PY = {"string": str, "number": float, "integer": int}
_STRICT = ConfigDict(strict=True, regex_engine="python-re")
RESULT_TEXT_MAX = 500
_RESULT_BOUNDS = {"number": {"allow_inf_nan": False}, "string": {"max_length": RESULT_TEXT_MAX, "pattern": r"^[^\x00-\x1f\x7f]*$"}}


STRING_MAX = 100  # a cap on every string param whatever its pattern says: the value lands in the owner's URL


def _field(p: Param):
    kw = {"description": p.description} if p.description else {}
    if p.type == "string":
        return Annotated[str, Field(pattern=p.pattern, max_length=STRING_MAX, **kw)]
    return Annotated[_PY[p.type], Field(ge=p.minimum, le=p.maximum, allow_inf_nan=False, **kw)]


def _max_calls() -> int:
    """Call-state enforces the real cap (and refuses a bad setting at start); here a bad value falls back to its default."""
    try:
        n = int(os.environ.get("CONNECTOR_MAX_CALLS", "5"))
    except ValueError:
        return 5
    return n if n >= 1 else 5


def connector_spec(tool: str, conn: "Connector") -> ToolSpec:
    """The typed spec of a console tool on an owner connector; no declared result is text."""
    model = create_model(tool, __config__=ConfigDict(extra="forbid", **_STRICT), **{k: (_field(p), ...) for k, p in conn.typed})
    output = create_model(f"{tool}_result", __config__=_STRICT, **{
        k: (Annotated[_PY[f.type], Field(validation_alias=AliasPath(*(int(x) if x.isdigit() else x for x in f.path.split("."))),
                                          **_RESULT_BOUNDS.get(f.type, {}))], ...)
        for k, f in conn.result}) if conn.result else None
    return ToolSpec(name=tool, kind="connector", title=tool, description=conn.description, input=model, output=output, side_effect="read",
                    min_tier=conn.min_tier, data_class=conn.data_class, timeout_s=conn.timeout, retries=conn.retries,
                    breaker=f"connector:{conn.id}", max_calls=_max_calls())


DESCRIPTION_MIN_WORDS = 5
PARAM_DESCRIPTION_MIN_WORDS = 2
_VAGUE = re.compile(r"\b(todo|tbd|fixme|lorem|placeholder|test tool|does stuff|misc)\b", re.I)


def publish_problems(conn: "Connector") -> list[str]:
    """Why a console tool on this connector may not be published: the model must be told what the tool does and what each
    param is, and every number param needs both bounds (a string param is already held by its full-match pattern and STRING_MAX).
    Empty when the connector may back a published tool."""
    out = []
    words = conn.description.split()
    if len(words) < DESCRIPTION_MIN_WORDS or _VAGUE.search(conn.description):
        out.append(f"description: say what the tool returns and from what, in at least {DESCRIPTION_MIN_WORDS} words")
    for k, p in conn.typed:
        if len(p.description.split()) < PARAM_DESCRIPTION_MIN_WORDS or _VAGUE.search(p.description):
            out.append(f"params.{k}.description: say what the value is and its format, in at least {PARAM_DESCRIPTION_MIN_WORDS} words")
        if p.type != "string" and None in (p.minimum, p.maximum):
            out.append(f"params.{k}: a number needs a minimum and a maximum")
    return out


def check_params(spec: ToolSpec, conn: "Connector", args) -> dict[str, str] | None:
    """URL-ready strings, or None for bad params: the input model first, then numbers formatted, then each owner regex in full."""
    try:
        m = spec.input.model_validate(args)
    except ValidationError:
        return None
    typed, out = dict(conn.typed), {}
    for k, regex in conn.params:
        v = getattr(m, k)
        out[k] = format_number(v, typed[k].decimals) if isinstance(v, float) else str(v)
        if not re.fullmatch(regex, out[k]):
            return None
    return out


def text_result(body: bytes, structured: bool = True) -> str:
    """A text body (no declared result): the same limits as a declared string field, after the outer whitespace, or BadShape.
    `structured` False (customer data): JSON-like text is refused, so keys and nested values pass only as declared typed fields."""
    t = body.decode("utf-8", "replace").strip()
    if len(t) > RESULT_TEXT_MAX or re.search(r"[\x00-\x1f\x7f]", t) or (not structured and t[:1] in ("{", "[")):
        raise BadShape("text")
    return t


def shape(spec: ToolSpec, body: bytes) -> BaseModel:
    """The declared fields of a JSON body, each at its dotted path with its type, checked strictly. Anything else raises BadShape."""
    try:
        return spec.output.model_validate_json(body)
    except ValidationError as e:
        raise BadShape(str(e.error_count())) from None

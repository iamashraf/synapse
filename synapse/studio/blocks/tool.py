"""Tool definitions: an admin picks an impl from the closed catalogue and may only tighten its tier and cap."""
import math
import re
from re import _parser as _sre  # the parse tree: no new dependency, no second regex engine
from typing import Annotated, Literal, Mapping, Sequence

from pydantic import Field, StringConstraints, model_serializer, model_validator

from synapse.flow.model import Name
from synapse.guard import screen
from synapse import tiers
from synapse.studio import catalogue
from synapse.studio.blocks.common import NAME, BlockIssue, Strict, Text, Tier, tier_at_least

MAX_GRANTS = 8


class ToolConfig(Strict):
    min_tier: Tier
    max_calls: int = Field(ge=1, le=20)
    tags: list[Annotated[str, StringConstraints(pattern=NAME.pattern)]] = Field(default=[], max_length=8)
    # let the tool's block actions take the voice table's lower tier while the voice block is on; off keeps min_tier
    voice_table: bool = False


class Param(Strict):
    name: Name
    type: Literal["string", "integer", "enum"]
    pattern: str = Field("", max_length=100)  # string: a full match
    max_length: int = Field(100, ge=1, le=100)
    minimum: int | None = None
    maximum: int | None = None
    choices: list[Name] = Field(default=[], max_length=16)
    # a sensitivity-policy identifier class this param takes: the caller's value reaches the model for one turn after the agent asks for it
    sensitivity: Name | None = None
    description: Text(120) = ""  # what the model is told about this value; empty is left out so an older body keeps its sha


class ResultField(Strict):
    name: Name
    type: Literal["string", "integer", "boolean"]
    max_length: int = Field(100, ge=1, le=200)
    # what the platform knows about this value, not a guess from its digits. None: not chosen yet; the gate refuses it on a new
    # body, and an older body reads it as personal (masked, fail closed)
    data_class: Literal["personal", "public"] | None = None
    # a number field only: a result above it is withheld from the model and fires the flow edge `over_limit` (to a person, it is
    # offered and taken on the caller's yes); a result at or below it reaches the model as its data_class says, so the agent can quote it
    route_above: float | None = None

    def over(self, value) -> bool:
        """A whole-number value above route_above: the over_limit edge fires (to a person, on the caller's yes)."""
        return self.route_above is not None and type(value) is int and value > self.route_above


class OpSpec(Strict):
    """What every non-builtin kind shares: declared params, declared result fields, a read-back for a write, a timeout."""
    params: list[Param] = Field(default=[], max_length=6)
    items: Name | None = None  # the key holding a list of records; None: the answer is one record
    result: list[ResultField] = Field(min_length=1, max_length=8)
    read_back: str = Field("", max_length=200)
    timeout: float = Field(2.0, ge=0.5, le=5.0)

    @model_validator(mode="before")
    @classmethod
    def _old_tool_tick(cls, data):
        """An older body's tool-level `data_class: public` tick becomes the class of each result field that has none."""
        if isinstance(data, dict) and "data_class" in data:
            data = dict(data)
            if data.pop("data_class") == "public":
                data["result"] = [{**r, "data_class": r.get("data_class") or "public"} if isinstance(r, dict) else r
                                  for r in data.get("result") or []]
        return data

    @property
    def writes(self) -> bool:
        return False

    @property
    def public_fields(self) -> frozenset[str]:
        return frozenset(r.name for r in self.result if r.data_class == "public")

    def listed(self, data) -> list | None:
        """The records under `items` in a parsed answer; None when the answer is one record (or not shaped as declared)."""
        return data[self.items] if self.items and isinstance(data, dict) and isinstance(data.get(self.items), list) else None

    def rows(self, data) -> list:
        """The records of a parsed answer, one list either way."""
        return found if (found := self.listed(data)) is not None else [data]

    def shown(self, data):
        """What Explain and Langfuse may show of a parsed answer: each field the admin declared public as it is, every other
        value "[withheld]". None when the answer is not a record or a list of them."""
        keep = self.public_fields
        row = lambda r: {k: x if k in keep else "[withheld]" for k, x in r.items()} if isinstance(r, dict) else "[withheld]"  # noqa: E731
        if (found := self.listed(data)) is not None:
            return {self.items: [row(r) for r in found]}
        return row(data) if isinstance(data, dict) else None

    @property
    def public(self) -> bool:
        """May the whole result be shown (Explain, quality check, Langfuse)? Every result field is public."""
        return all(r.data_class == "public" for r in self.result)

    @property
    def own(self) -> bool:
        """Reads or changes the caller's own record: the customer id comes from call-state."""
        return False


class HttpSpec(OpSpec):
    """One named operation of one demo app. `{customer_id}` is filled by the server from call-state, never a param."""
    app: Literal["crm", "delivery"]
    method: Literal["GET", "POST", "PUT"]
    path: str = Field(max_length=120, pattern=r"^(/([a-z0-9_-]+|\{[a-z_]+\}))+$")

    @property
    def writes(self) -> bool:
        return self.method != "GET"

    @property
    def own(self) -> bool:
        return "{customer_id}" in self.path


SQL_PARAM = re.compile(r":([a-z_][a-z0-9_]*)")


class SqlSpec(OpSpec):
    """The owner's one named statement on a configured database: values only as bound `:name` parameters, `:customer_id`
    from call-state. The model never writes SQL; it only fills the declared params."""
    db: Name  # mapped to a file by the MCP server; an unknown name fails the call
    query: str = Field(max_length=400)

    @property
    def writes(self) -> bool:
        return not self.query.lstrip().upper().startswith("SELECT")

    @property
    def own(self) -> bool:
        return "customer_id" in SQL_PARAM.findall(self.query)


class SystemSpec(OpSpec):
    """One op from the MCP server's closed list."""
    op: Literal["now"]


SYSTEM_RESULTS = {"now": frozenset({"date", "time", "weekday"})}  # what each op gives (synapse.mcpserver.app.run_system)


class McpSpec(OpSpec):
    """A tool on a configured third-party MCP server. It gets the checked arguments only, never the customer or the call."""
    server: Name  # mapped to a URL by the MCP server; an unknown name fails the call
    tool: Name
    write: bool = True  # an upstream tool may change something: a read-back unless the owner says it only reads
    # what the owner says the tool can do; write is derived from it (write or execute). None: an older body, judged by write alone
    capabilities: list[Literal["read", "write", "execute"]] | None = Field(None, min_length=1, max_length=3)

    @model_validator(mode="before")
    @classmethod
    def _derive_write(cls, data):
        if isinstance(data, dict) and data.get("capabilities"):
            data = {**data, "write": bool({"write", "execute"} & set(data["capabilities"]))}
        return data

    @property
    def writes(self) -> bool:
        return self.write

    @property
    def assumed(self) -> list[str]:
        """The capabilities of an older body, never downgraded: write=true may write or execute."""
        return self.capabilities or (["write", "execute"] if self.write else ["read"])


KINDS = ("http", "sql", "system", "mcp")


def unsafe_pattern(pattern: str) -> bool:
    """A pattern outside the safe subset: a backreference, a lookaround, a variable repeat inside a variable repeat, or an
    alternation inside one (each can make re.fullmatch take exponential time). Fixed counts like {3} are fine."""
    def walk(sub, looping: bool) -> bool:
        for op, av in sub:
            name = str(op)
            if name.startswith(("GROUPREF", "ASSERT")):
                return True
            if name.endswith("REPEAT"):
                lo, hi, inner = av
                var = hi > 1 and lo != hi
                if (var and looping) or walk(inner, looping or var):
                    return True
            elif name == "BRANCH":
                if looping or any(walk(b, looping) for b in av[1]):
                    return True
            elif name == "SUBPATTERN":
                if walk(av[3], looping):
                    return True
            elif name == "ATOMIC_GROUP" and walk(av, looping):
                return True
        return False
    try:
        return walk(_sre.parse(pattern), False)
    except re.error:
        return True


def check_args(spec: OpSpec, args) -> dict | None:
    """The arguments if they are exactly the declared params, each within its type and bounds; None otherwise. The worker,
    call-state and the MCP server all run this one check."""
    if not isinstance(args, dict) or set(args) != {p.name for p in spec.params}:
        return None
    for p in spec.params:
        v = args[p.name]
        if p.type == "integer":
            if type(v) is not int or (p.minimum is not None and v < p.minimum) or (p.maximum is not None and v > p.maximum):
                return None
        elif (not isinstance(v, str) or not v.strip() or len(v) > p.max_length or (p.type == "enum" and v not in p.choices)
              or (p.pattern and (unsafe_pattern(p.pattern) or not re.fullmatch(p.pattern, v)))):  # an older stored body is refused, never matched
            return None
    return dict(args)


def args_schema(spec: OpSpec) -> dict:
    """The strict JSON schema the model is offered: every param required, nothing else accepted."""
    props = {}
    for p in spec.params:
        if p.type == "integer":
            props[p.name] = {"type": "integer", **({"minimum": p.minimum} if p.minimum is not None else {}),
                             **({"maximum": p.maximum} if p.maximum is not None else {})}
        elif p.type == "enum":
            props[p.name] = {"type": "string", "enum": list(p.choices)}
        else:
            props[p.name] = {"type": "string", "maxLength": p.max_length, **({"pattern": f"^(?:{p.pattern})$"} if p.pattern else {})}
        if p.description:
            props[p.name]["description"] = p.description
    return {"type": "object", "properties": props, "required": [p.name for p in spec.params], "additionalProperties": False}


def read_back(spec: OpSpec, args: dict) -> str:
    """The write's read-back, filled from the checked arguments: the owner's words, never the model's."""
    return re.sub(r"\{([^}]*)\}", lambda m: str(args[m[1]]), spec.read_back)


class ToolDef(Strict):
    name: Name
    impl: Name
    title: Text(60)
    note: Text(300) = ""
    config: ToolConfig
    backend: Literal["builtin", "http", "sql", "system", "mcp"] = "builtin"
    http: HttpSpec | None = None
    sql: SqlSpec | None = None
    system: SystemSpec | None = None
    mcp: McpSpec | None = None

    @model_serializer(mode="wrap")
    def _dump(self, handler):
        d = handler(self)
        for k in KINDS:  # a body, and so its locked sha, holds only its own kind: builtin and http bodies are as before
            if d[k] is None:
                del d[k]
            if k in d:
                for r in d[k]["result"]:  # likewise an undecided field: it stays out
                    if r.get("data_class") is None:
                        del r["data_class"]
                    if r.get("route_above") is None:  # unset: the body keeps its sha
                        r.pop("route_above", None)
                if d[k].get("capabilities") is None:  # an old body keeps its sha
                    d[k].pop("capabilities", None)
                for p in d[k]["params"]:  # likewise a param that declares no class
                    if p.get("sensitivity") is None:
                        p.pop("sensitivity", None)
                    if not p.get("description"):
                        p.pop("description", None)
        if self.backend == "builtin" and not set(KINDS) & set(d):
            del d["backend"]
        return d


def spec_of(td: "ToolDef") -> OpSpec | None:
    return None if td.backend == "builtin" else getattr(td, td.backend)


_MSG = {
    "impl_unknown": "impl is not in the tool catalogue",
    "tier_below_impl": "tier is below the impl's own tier",
    "cap_above_impl": "call cap is above the impl's own cap",
    "tags_not_allowed": "this impl takes no tags",
    "voice_table_not_allowed": "this impl runs no card block action",
    "name_is_other_impl": "name is the id of a different impl",
    "duplicate_tags": "tags repeat an entry",
    "tool_unknown": "granted tool is not defined",
    "duplicate_model_name": "two granted tools use the same impl",
    "companion_missing": "a companion tool is not granted",
    "entry_tier_below_tool": "agent entry tier is below a state-changing tool's tier",
    "too_many_grants": "too many tools granted",
    "http_body": "a backend needs its own body and no other; builtin takes none",
    "impl_not_name": "an http tool's impl is its own name",
    "customer_param": "the customer is filled by the server, not a parameter",
    "sensitivity_param_invalid": "only one param, a string, can declare a sensitivity class",
    "param_invalid": "parameter repeats, has a bad pattern or range, or is an enum with no choices",
    "path_param_unknown": "path names a parameter that is not declared",
    "tier_below_data": "customer data and writes need a verified caller",
    "public_field_not_allowed": "a public result field needs a read open to an unverified caller that changes nothing",
    "route_above_invalid": "a limit needs a whole-number result field and a finite number",
    "data_class_required": "choose public or personal for each result field",
    "capabilities_required": "choose what the tool can do: read, write or execute",
    "write_needs_read_back": "a write needs a read-back",
    "read_back_param_unknown": "read-back names a parameter that is not declared",
    "result_unknown": "a result names a field the op does not give (now gives date, time and weekday)",
    "sql_invalid": "one SELECT, INSERT or UPDATE with only declared :params and :customer_id, no comments or ?",
}


def _issues(*found: tuple[str, str]) -> list[BlockIssue]:
    return [BlockIssue(code, path, _MSG[code]) for code, path in found]


def impl_of(td: ToolDef) -> catalogue.Impl | None:
    """The catalogue entry of a built-in tool, or the one an http tool stands in for: a lookup with no call-state action."""
    if td.backend == "builtin":
        return catalogue.get(td.impl)
    return catalogue.Impl(id=td.name, kind="lookup", title=td.title, call_actions=frozenset(), policy_rows=(),
                          min_tier=td.config.min_tier, max_calls=td.config.max_calls, companions=frozenset(), confirm=None,
                          frozen_blocks=("go_by_tool_result",), attack_tags=frozenset({"screen_tool_result", "policy_tier"}),
                          factory="", params=frozenset(), entry_action=None)


def _bad_param(p: Param) -> bool:
    try:
        re.compile(p.pattern)
    except re.error:
        return True
    if unsafe_pattern(p.pattern) or screen(p.pattern).flagged:  # the pattern is sent in the tool schema the model reads
        return True
    if (p.pattern and p.type != "string") or (p.type != "integer" and (p.minimum, p.maximum) != (None, None)):
        return True  # a pattern is for strings, a range for integers
    return (p.type == "enum") != bool(p.choices) or None not in (p.minimum, p.maximum) and p.minimum > p.maximum


def _sql_bad(spec: SqlSpec) -> bool:
    q, used = spec.query, set(SQL_PARAM.findall(spec.query))
    one = ";" not in q and "--" not in q and "/*" not in q and "?" not in q
    verb = q.lstrip().split(None, 1)[0].upper() if q.strip() else ""
    return not (one and verb in ("SELECT", "INSERT", "UPDATE") and "customer_id" in used
                and used - {"customer_id"} == {p.name for p in spec.params})


def _kind_issues(td: ToolDef, new: bool) -> list[tuple[str, str]]:
    h, found = spec_of(td), []
    if td.impl != td.name:
        found.append(("impl_not_name", "impl"))
    if catalogue.get(td.name) or td.name in catalogue.RELAYED:  # the MCP server relays that name to call-state
        found.append(("name_is_other_impl", "name"))
    if td.config.tags:
        found.append(("tags_not_allowed", "config.tags"))
    names = [p.name for p in h.params]
    if any("customer" in n for n in names):
        found.append(("customer_param", f"{td.backend}.params"))
    if len(set(names)) != len(names) or any(map(_bad_param, h.params)) or (td.backend == "system" and names):
        found.append(("param_invalid", f"{td.backend}.params"))
    declared = [p for p in h.params if p.sensitivity]
    if len(declared) > 1 or any(p.type != "string" for p in declared):
        found.append(("sensitivity_param_invalid", f"{td.backend}.params"))
    if td.backend == "http" and set(re.findall(r"\{([a-z_]+)\}", h.path)) - {"customer_id", *names}:
        found.append(("path_param_unknown", "http.path"))
    if td.backend == "system" and {r.name for r in h.result} - SYSTEM_RESULTS[h.op]:
        found.append(("result_unknown", "system.result"))
    if td.backend == "sql" and _sql_bad(h):
        found.append(("sql_invalid", "sql.query"))
    if (h.writes or h.own) and not tier_at_least(td.config.min_tier, "voice_verified"):
        found.append(("tier_below_data", "config.min_tier"))
    if new and any(r.data_class is None for r in h.result):  # only a draft: a published body's None reads as personal
        found.append(("data_class_required", f"{td.backend}.result"))
    if any(r.route_above is not None and (r.type != "integer" or not math.isfinite(r.route_above)) for r in h.result):
        found.append(("route_above_invalid", f"{td.backend}.result"))
    if h.public_fields and (h.writes or td.config.min_tier != "unverified"):
        found.append(("public_field_not_allowed", f"{td.backend}.result"))
    if td.backend == "mcp" and h.capabilities is None and "write" not in h.model_fields_set:  # nothing chosen on a new tool
        found.append(("capabilities_required", "mcp.capabilities"))
    if h.writes and not h.read_back.strip():
        found.append(("write_needs_read_back", f"{td.backend}.read_back"))
    if set(re.findall(r"\{([^}]*)\}", h.read_back)) - set(names):
        found.append(("read_back_param_unknown", f"{td.backend}.read_back"))
    return found


def validate_tool(td: ToolDef, new: bool = False) -> list[BlockIssue]:
    """new: a draft being gated. The runtime and the bundle check published bodies, which may predate the data class."""
    if any((td.backend == k) != (getattr(td, k) is not None) for k in KINDS):
        return _issues(("http_body", td.backend))
    if td.backend != "builtin":
        return _issues(*_kind_issues(td, new))
    impl = catalogue.get(td.impl)
    if impl is None:
        return _issues(("impl_unknown", "impl"))
    found = []
    if not tier_at_least(td.config.min_tier, impl.min_tier):
        found.append(("tier_below_impl", "config.min_tier"))
    if td.config.max_calls > impl.max_calls:
        found.append(("cap_above_impl", "config.max_calls"))
    if td.config.tags and "tags" not in impl.params:
        found.append(("tags_not_allowed", "config.tags"))
    if td.config.voice_table and not impl.call_actions & set(tiers.BLOCK):
        found.append(("voice_table_not_allowed", "config.voice_table"))
    if len(set(td.config.tags)) != len(td.config.tags):
        found.append(("duplicate_tags", "config.tags"))
    if td.name != impl.id and catalogue.get(td.name):
        found.append(("name_is_other_impl", "name"))
    return _issues(*found)


def builtin_tooldefs() -> dict[str, ToolDef]:
    return {i.id: ToolDef(name=i.id, impl=i.id, title=i.title, config=ToolConfig(min_tier=i.min_tier, max_calls=i.max_calls,
                                                                    voice_table=bool(i.call_actions & set(tiers.BLOCK))))
            for i in catalogue.IMPLS}


def check_grants(entry_tier: str, tools: Mapping[str, ToolDef], grant_names: Sequence[str]) -> list[BlockIssue]:
    found = []
    if len(grant_names) > MAX_GRANTS:
        found.append(("too_many_grants", "tools"))
    granted = []
    for n in grant_names:
        td = tools.get(n)
        if td is None or impl_of(td) is None:
            found.append(("tool_unknown", n))
        else:
            granted.append(td)
    impls = [td.impl for td in granted]
    if len(set(impls)) != len(impls):
        found.append(("duplicate_model_name", "tools"))
    for td in granted:
        impl = impl_of(td)
        if not impl.companions <= set(impls):
            found.append(("companion_missing", td.name))
        if impl.state_changing and not tier_at_least(entry_tier, td.config.min_tier):
            found.append(("entry_tier_below_tool", td.name))
    return _issues(*found)

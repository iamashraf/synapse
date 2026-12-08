"""Tool definitions: an admin picks an impl from the closed catalogue and may only tighten its tier and cap."""
from dataclasses import dataclass
from typing import Annotated, Mapping, Sequence

from pydantic import Field, StringConstraints

from synapse.flow.model import Name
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


class ToolDef(Strict):
    name: Name
    impl: Name
    title: Text(60)
    note: Text(300) = ""
    config: ToolConfig


@dataclass(frozen=True)
class Grant:
    tool: str
    min_tier: str
    max_calls: int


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
}


def _issues(*found: tuple[str, str]) -> list[BlockIssue]:
    return [BlockIssue(code, path, _MSG[code]) for code, path in found]


def validate_tool(td: ToolDef) -> list[BlockIssue]:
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
        if td is None or catalogue.get(td.impl) is None:
            found.append(("tool_unknown", n))
        else:
            granted.append(td)
    impls = [td.impl for td in granted]
    if len(set(impls)) != len(impls):
        found.append(("duplicate_model_name", "tools"))
    for td in granted:
        impl = catalogue.get(td.impl)
        if not impl.companions <= set(impls):
            found.append(("companion_missing", td.name))
        if impl.state_changing and not tier_at_least(entry_tier, td.config.min_tier):
            found.append(("entry_tier_below_tool", td.name))
    return _issues(*found)

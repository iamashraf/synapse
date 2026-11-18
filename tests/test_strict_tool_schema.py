"""Strict tool schemas: the schema livekit sends Anthropic for every tool must be one Anthropic accepts.

A parameter with a default makes strict mode emit a nullable enum (`enum [a, b, null]`, `type [string, null]`), which
Anthropic rejects with a 400 (the forget_me outage). Built offline with the same call the anthropic plugin makes."""
import glob
import json

import yaml
from livekit.agents import llm

from synapse import specialists
from synapse.workers.base import SynapseAgent, assert_strict_schemas, nullable_enums
from synapse.workers.front_door import FrontDoor
from synapse.workers.human import make_request_human_tool


def all_tools() -> list:
    """Every tool any flow step can offer: each registered agent's own tools, transfer, request_human, and a connector-shaped raw-schema tool."""
    import importlib
    from livekit.agents import function_tool
    from synapse.workers import base
    out = []
    classes = [FrontDoor] + [getattr(importlib.import_module(m), c) for m, c in (s.agent.split(":") for s in specialists.SPECIALISTS)]
    for cls in classes:
        out += cls(humans=True)._all_tools
    out.append(base.step_refused)
    out.append(function_tool(lambda raw: "", raw_schema={"name": "crm_lookup", "description": "Registered connector tool.",
               "parameters": {"type": "object", "additionalProperties": False, "required": ["id"], "properties": {"id": {"type": "string"}}}}))
    return list({t.id: t for t in out}.values())


def strict_schemas(tools) -> list[dict]:
    return llm.ToolContext(tools).parse_function_tools("anthropic", strict=True)


def test_no_tool_has_a_nullable_or_mismatched_enum_in_strict_mode():
    bad = {s["name"]: nullable_enums(s) for s in strict_schemas(all_tools())}
    assert {k: v for k, v in bad.items() if v} == {}, json.dumps(bad)


def test_every_tool_a_flow_step_names_is_covered_by_the_check():
    have = {t.id for t in all_tools()}
    named = {t for f in glob.glob("flows/*/*.yaml") for s in (yaml.safe_load(open(f)).get("steps") or {}).values() for t in s.get("tools") or []}
    assert named - have <= {"open_dispute"}, named - have  # retired main_line@v002 names it; no agent registers it, so it is never offered


def test_forget_me_scope_is_a_required_plain_enum():
    s = next(s for s in strict_schemas(all_tools()) if s["name"] == "forget_me")
    assert s["input_schema"]["properties"]["scope"]["enum"] == ["voice", "everything"]
    assert s["input_schema"]["required"] == ["scope"]


def test_the_guard_rejects_a_nullable_enum_tool():
    from livekit.agents import function_tool
    from typing import Literal

    @function_tool
    async def bad(scope: Literal["a", "b"] = "a") -> str:
        """x

        Args:
            scope: s
        """
        return ""
    assert nullable_enums(strict_schemas([bad])[0])


def test_agent_registration_refuses_a_nullable_enum_tool():
    import pytest
    from livekit.agents import function_tool
    from typing import Literal

    @function_tool
    async def bad(scope: Literal["a", "b"] = "a") -> str:
        """x

        Args:
            scope: s
        """
        return ""
    with pytest.raises(ValueError):
        assert_strict_schemas([bad])


def test_an_agent_with_a_bad_strict_schema_tool_cannot_be_built():
    import pytest
    from livekit.agents import function_tool
    from typing import Literal

    class Bad(SynapseAgent):
        @function_tool
        async def bad(self, scope: Literal["a", "b"] = "a") -> str:
            """x

            Args:
                scope: s
            """
            return ""
    with pytest.raises(ValueError, match="strict mode"):
        Bad(instructions="x")

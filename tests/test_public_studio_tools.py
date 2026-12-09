"""A studio tool (http, sql, mcp) is customer data unless its owner ticks "This returns public information": then its result
may be shown (Explain, the quality check, Langfuse), as a public built-in's is. Only a read open to an unverified caller can
be public. A transfer's evidence is its public outcome, done or failed, never its words."""
import asyncio
from types import SimpleNamespace

import pytest
from livekit.agents import Agent, StopResponse

from synapse.studio.blocks.common import dump
from synapse.studio.blocks.tool import ToolDef, validate_tool
from synapse.tracing import public_tool
from synapse.workers import mcp_tools
from synapse.workers.base import timed_tool
from synapse.workers.common import shown_result


def hours(**kw):
    body = {"name": "branch_hours", "impl": "branch_hours", "backend": "http", "title": "Branch opening hours",
            "config": {"min_tier": "unverified", "max_calls": 3},
            "http": {"app": "crm", "method": "GET", "path": "/branches/hours", "result": [{"name": "hours", "type": "string"}], **kw}}
    return ToolDef.model_validate(body)


@pytest.fixture(autouse=True)
def no_studio_tools():
    mcp_tools.make_tools(None, ())
    yield
    mcp_tools.make_tools(None, ())


def test_a_studio_tool_is_customer_data_by_default_and_its_body_is_unchanged():
    td = hours()
    assert td.http.data_class == "customer_data"
    assert "data_class" not in dump(td)["http"]  # an old body keeps its sha
    assert dump(hours(data_class="public"))["http"]["data_class"] == "public"


def test_only_a_read_open_to_an_unverified_caller_can_be_public():
    assert validate_tool(hours(data_class="public")) == []
    verified = hours(data_class="public").model_copy(update={"config": hours().config.model_copy(update={"min_tier": "voice_verified"})})
    assert [i.code for i in validate_tool(verified)] == ["public_not_allowed"]
    write = ToolDef.model_validate({**dump(hours()), "config": {"min_tier": "strong_verified", "max_calls": 1},
                                    "http": {**dump(hours())["http"], "method": "POST", "read_back": "Shall I?", "data_class": "public"}})
    assert "public_not_allowed" in [i.code for i in validate_tool(write)]


def test_a_public_studio_tool_result_is_shown_only_while_offered_as_public():
    assert shown_result("branch_hours", "9am to 5pm") == "withheld"
    mcp_tools.make_tools(None, (("branch_hours", "v002", hours(data_class="public")),))
    assert public_tool("branch_hours") and shown_result("branch_hours", "9am to 5pm") == "9am to 5pm"
    mcp_tools.make_tools(None, (("branch_hours", "v003", hours()),))  # the owner unticked it in a newer version
    assert not public_tool("branch_hours") and shown_result("branch_hours", "9am to 5pm") == "withheld"


class _Recorder:
    def __init__(self):
        self.runs = []

    def tool(self, name, seconds, args=None, result=None, **_):
        self.runs.append((name, shown_result(name, result)))


def _transfer(outcome):
    async def transfer(self, context, target: str):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome
    return timed_tool(transfer)


@pytest.mark.parametrize("outcome,shown", [(Agent(instructions="x"), "done"), ("No such team.", "failed"), (StopResponse(), "failed")])
def test_a_transfer_is_recorded_as_done_or_failed(outcome, shown):
    ev = _Recorder()
    ctx = SimpleNamespace(userdata=SimpleNamespace(evidence=ev, call_id="c1"))
    try:
        asyncio.run(_transfer(outcome)(SimpleNamespace(), ctx, target="lost_card"))
    except StopResponse:
        pass
    assert ev.runs == [("transfer", shown)]


def test_only_a_transfer_outcome_word_passes():
    assert shown_result("transfer", "Your card 4111111111111111") == "withheld"
    assert shown_result("check_balance", "done") == "withheld"

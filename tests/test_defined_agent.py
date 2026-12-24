"""One agent class built from the pinned record: tools and hooks come from its grants, its entry tier and menu from the
pin, and the line on entry by transfer from the edge it came in on."""
import asyncio
import copy
from types import SimpleNamespace

import pytest
from livekit.agents import llm

from synapse.guard.floor import FLOOR_SHA256
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.tool import builtin_tooldefs
from synapse.studio.catalogue import CATALOGUE_SHA
from synapse.studio.compose import compose_studio
from synapse.studio.packs import PACKS_SHA256
from synapse.workers import defined_agent as da, lines, pinned
from synapse.workers.base import resolve
from test_studio_agent import body

AGENT = "card_helper"
TOOLS = builtin_tooldefs()


def pin(name=AGENT, **kw) -> dict:
    """The record call-state pins (studiopin.pin_agents), made here without a bundle."""
    a = AgentDef(**body(**{"name": name, "guardrail": None, "policies": [], "knowledge_tags": [], "routing": None, **kw}))
    tools = {g: TOOLS[g] for g in a.grants}
    return {"version": "v001", "sha256": "a" * 64, "definition": a.model_dump(mode="json"),
            "tools": {g: t.model_dump(mode="json") for g, t in tools.items()},
            "system_sha256": compose_studio(a, tools).system_sha256, "entry_tier": a.entry_tier, "action_tiers": {},
            "catalogue_sha256": CATALOGUE_SHA, "floor_sha256": FLOOR_SHA256, "packs_sha256": PACKS_SHA256}


KNOWS = dict(grants=["search_knowledge"], knowledge_tags=["cards"], entry_tier="unverified",
             prompt={"role": "You answer questions about bank cards.", "style": "Calm and brief.", "tool_notes": {}})


@pytest.fixture(autouse=True)
def registry():
    pinned._built.clear()
    yield
    pinned._built.clear()


def test_a_pinned_agent_resolves_to_the_one_class_with_its_grants():
    da.register({AGENT: pin()})
    agent = resolve(AGENT)()
    assert type(agent) is da.DefinedAgent and agent.label == AGENT and agent.id == AGENT
    ids = {t.id for t in agent.tools}
    assert {"list_cards", "request_freeze"} <= ids and not ids & {"check_balance", "search_knowledge", "verify_caller"}
    assert agent.instructions.startswith(da.lookup(AGENT).text[:40])


def test_an_unpinned_name_is_unknown():
    with pytest.raises(KeyError):
        resolve(AGENT)


@pytest.mark.parametrize("tamper,code", [
    (lambda r: r["definition"]["prompt"].update(role="You help a caller with any bank card."), "hash_mismatch"),
    (lambda r: r.update(catalogue_sha256="0" * 64), "stale_image"),
    (lambda r: r["definition"].update(grants=["list_cards"]), "body_invalid"),
    (lambda r: r.pop("entry_tier"), "body_invalid"),
    (lambda r: r["tools"]["list_cards"].update(impl="nope"), "factory_missing"),
    (lambda r: r["tools"]["list_cards"].update(impl="search_knowledge"), "compose_failed"),  # grounding_mixed
    (lambda r: r["definition"].update(name="other"), "body_invalid"),
])
def test_the_hash_and_body_checks_refuse_a_tampered_pin(tamper, code):
    bad = copy.deepcopy(pin())
    tamper(bad)
    with pytest.raises(da.Refused) as e:
        da.build(AGENT, bad)
    assert e.value.code == code
    da.register({AGENT: bad})
    assert not da.known(AGENT)
    with pytest.raises(da.Refused):
        resolve(AGENT)


def test_a_refused_definition_takes_the_error_path(monkeypatch):
    """The flow reaches a refused agent: the engine holds, and a second hold hands the call to a person."""
    from synapse.workers.flow_steps import Holding, StepRealiser
    bad = pin()
    bad["system_sha256"] = "0" * 64
    da.register({AGENT: bad})
    held = []

    class Engine:
        async def hold(self, reason):
            held.append(reason)
    r = StepRealiser.__new__(StepRealiser)
    r.engine, r.first_agent, r.humans = Engine(), None, False
    asyncio.run(r._agent(SimpleNamespace(agent=AGENT, step="helper"), None, True))
    assert held == ["agent_mismatch"] and isinstance(r.first_agent, Holding)


def test_an_agent_that_grants_search_knowledge_runs_the_citation_check():
    da.register({AGENT: pin(**KNOWS)})
    agent = resolve(AGENT)()
    assert agent.grounding is not None and agent.tags == ("cards",)
    assert [h.__self__ for h in agent._hooks["llm_node"]] == [agent.grounding]
    assert "search_knowledge" in {t.id for t in agent.tools}


def test_an_agent_that_grants_list_cards_gets_the_card_facts(monkeypatch):
    da.register({AGENT: pin()})
    agent = resolve(AGENT)()
    cards = [{"card": "card-1", "kind": "debit", "last4": "1111", "status": "active"}]

    class Client:
        async def list_cards(self):
            return {"cards": cards}
    monkeypatch.setattr(da.DefinedAgent, "session", property(lambda s: SimpleNamespace(userdata=SimpleNamespace(client=Client(), call_id="c1"))))
    assert asyncio.run(agent._facts("strong_verified")) == "Cards on record: " + lines.cards_rows(cards)
    assert agent._rules("strong_verified") == lines.CARDS_RULE


# -- entry by transfer: on_enter joins, then the pin's entry tier and the edge line decide what the caller hears

class Session:
    llm = None

    def __init__(self, deps):
        self.userdata, self.said, self.replies = deps, [], []
        self.options = SimpleNamespace(max_tool_steps=3)

    def update_options(self, **kw):
        pass

    def say(self, text, **kw):
        self.said.append(text)
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    def generate_reply(self, instructions=None, **kw):
        self.replies.append(instructions)


class Client:
    def __init__(self, tier):
        self.tier, self.agents = tier, []

    async def get_record(self):
        return {"tier": self.tier}

    async def mark_joined(self, label, **kw):
        return {}

    def set_agent(self, name):
        self.agents.append(name)


def entered(monkeypatch, tier, rec=None, history=(), **kw):
    """on_enter of the pinned agent, handed over with the caller at `tier`; returns the fake session."""
    da.register({AGENT: rec or pin()})
    deps = SimpleNamespace(call_id="c1", client=Client(tier), memory=None, knowledge=None, channel="voice", engine=None,
                           lines=lines, evidence=SimpleNamespace())
    session = Session(deps)
    monkeypatch.setattr(da.DefinedAgent, "session", property(lambda s: session))
    monkeypatch.setattr(da.DefinedAgent, "_tell_verification", lambda s, ctx, *args, **kw: asyncio.sleep(0))
    ctx = llm.ChatContext.empty()
    for role, text in history:
        ctx.add_message(role=role, content=text)
    agent = resolve(AGENT)(by_handoff=True, tier=tier, chat_ctx=ctx, **kw)
    asyncio.run(agent.on_enter())
    assert deps.client.agents == [AGENT]
    return session


def test_entry_by_transfer_below_the_pins_entry_tier_asks_for_the_keypad(monkeypatch):
    s = entered(monkeypatch, "unverified")
    assert s.said == [lines.transfer_line(AGENT), lines.KEYPAD_ENTRY] and s.replies == []


def test_entry_by_transfer_at_the_pins_entry_tier_answers_the_caller(monkeypatch):
    s = entered(monkeypatch, "strong_verified")
    assert s.said == [lines.transfer_line(AGENT)] and s.replies == [lines.CONTINUE]


def test_the_pins_entry_tier_is_read_not_the_registry(monkeypatch):
    s = entered(monkeypatch, "unverified", rec=pin(**KNOWS))
    assert s.said == [lines.transfer_line(AGENT)] and s.replies == [lines.CONTINUE]


def test_the_back_at_menu_line_comes_from_the_edge(monkeypatch):
    s = entered(monkeypatch, "strong_verified", edge_line="BACK_AT_MENU")
    assert s.said == [lines.BACK_AT_MENU] and s.replies == []  # one line, no transfer line before it


def test_with_the_edge_line_a_question_left_unanswered_is_answered(monkeypatch):
    s = entered(monkeypatch, "strong_verified", edge_line="BACK_AT_MENU", history=[("user", "and my balance?")])
    assert s.said == [lines.transfer_line(AGENT)] and s.replies == [lines.CONTINUE]


def test_verify_first_names_the_level_from_the_pin():
    da.register({AGENT: pin()})
    assert '"strong"' in lines.verify_first(AGENT)
    da.register({"other_helper": pin(name="other_helper", entry_tier="voice_verified", grants=["list_cards"])})
    assert '"voice"' in lines.verify_first("other_helper")


def test_a_guardrail_agent_reports_what_its_output_checks_did(monkeypatch):
    import dataclasses
    monkeypatch.setattr(da.DefinedAgent, "session", property(lambda s: SimpleNamespace(userdata=SimpleNamespace())))  # the speech mask reads the call's policy
    from synapse.guard.floor import FLOOR
    da.register({AGENT: pin()})
    agent = resolve(AGENT)()
    agent.pinned = dataclasses.replace(agent.pinned, guard=dataclasses.replace(
        FLOOR, blocked_topics=frozenset({"investment_advice"}), extra_masks=frozenset({"email"}), refusal="cannot_advise", max_reply_sentences=1))
    seen = []
    agent._report_reply = seen.append
    checks = agent.make_checks()
    for s in ("Mail a@b.co.uk.", "Buy some stocks.", "Extra."):
        pieces = [s]
        for c in checks:
            pieces = [o for p in pieces for o in c.push(p)]
    assert seen == ["reply_masked", "topic_blocked", "reply_capped"]

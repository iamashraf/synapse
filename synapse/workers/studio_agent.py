"""Studio-defined agents in the worker.

The worker builds a studio agent only from the record call-state pinned on the call, delivered with the flow view. It
never runs code from the bundle: the definition and tool bodies are re-parsed with the worker's own models, the catalogue,
floor and pack hashes must equal the worker's, the composer must give the pinned prompt sha256, and every granted tool
must be one of FACTORIES: a tool method of the vetted LostCard host. Anything else refuses the agent."""
import logging
from typing import ClassVar

from synapse.guard.floor import FLOOR_SHA256, Profile
from synapse.guard.profile import output_checks
from synapse.studio.blocks.agent import AgentDef
from synapse.studio.blocks.guardrail import GuardrailDef, to_profile, validate_guardrail
from synapse.studio.blocks.tool import ToolDef
from synapse.studio.catalogue import CATALOGUE_SHA
from synapse.studio.compose import compose_studio
from synapse.studio.packs import PACKS_SHA256
from synapse.workers.lost_card import LostCard

log = logging.getLogger(__name__)
# catalogue impl id -> the host's tool name
FACTORIES: dict[str, str] = {"list_cards": "list_cards", "request_freeze": "request_freeze", "recall_memory": "recall_memory",
                             "order_replacement_card": "order_replacement_card", "check_balance": "check_balance",
                             "list_transactions": "list_transactions", "open_dispute": "open_dispute"}
ALWAYS = frozenset({"transfer", "request_human", "end_call"})


class StudioRefused(Exception):
    """code: stale_image, body_invalid, factory_missing, compose_failed, hash_mismatch."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class StudioAgent(LostCard):
    label: ClassVar[str] = "studio"
    studio_text: ClassVar[str] = ""
    studio_tools: ClassVar[frozenset[str]] = frozenset()
    studio_menu: ClassVar[str] = ""
    studio_guard: ClassVar[Profile | None] = None  # the pinned guardrail; None adds nothing to the base checks

    def __init__(self, **kw):
        kw["instructions"] = self.studio_text
        super().__init__(**kw)
        keep = self.studio_tools | ALWAYS
        self._all_tools = [t for t in self._all_tools if getattr(t, "id", None) in keep]
        self._tools = self._step_tools(self._step) if self._step is not None else list(self._all_tools)
        self._chat_ctx = self._chat_ctx.copy(tools=self._tools)

    def make_checks(self):
        return [*super().make_checks(), *(output_checks(self.studio_guard) if self.studio_guard else ())]

    async def _offer_connector_tools(self, call_id, turn_ctx=None) -> None:
        """None: a connector needs a grant from both the step and the agent, and a studio agent has none."""

    async def _facts(self, tier: str) -> str:
        return await super()._facts(tier) if "list_cards" in self.studio_tools else ""


def build(name: str, rec: dict) -> type[StudioAgent]:
    """The agent class for one pinned record; StudioRefused with the first failing check."""
    if (rec.get("catalogue_sha256"), rec.get("floor_sha256"), rec.get("packs_sha256")) != (CATALOGUE_SHA, FLOOR_SHA256, PACKS_SHA256):
        raise StudioRefused("stale_image")
    try:
        a = AgentDef.model_validate(rec["definition"])
        tools = {g: ToolDef.model_validate(b) for g, b in rec["tools"].items()}
        guard = GuardrailDef.model_validate(rec["guardrail"]) if rec.get("guardrail") is not None else None
    except (KeyError, TypeError, ValueError):
        raise StudioRefused("body_invalid") from None
    if a.name != name or set(tools) != set(a.grants):
        raise StudioRefused("body_invalid")
    if (guard.name if guard else None) != a.guardrail or (guard and validate_guardrail(guard)):
        raise StudioRefused("body_invalid")
    if any(td.impl not in FACTORIES for td in tools.values()):
        raise StudioRefused("factory_missing")
    try:
        composed = compose_studio(a, tools)
    except (ValueError, KeyError):
        raise StudioRefused("compose_failed") from None
    if composed.system_sha256 != rec.get("system_sha256"):
        raise StudioRefused("hash_mismatch")
    return type(f"Studio_{name}", (StudioAgent,), {"label": name, "studio_text": composed.text,
                                                    "studio_tools": frozenset(FACTORIES[td.impl] for td in tools.values()),
                                                    "studio_menu": a.routing.menu if a.routing else a.title,
                                                    "studio_guard": to_profile(guard) if guard else None,
                                                    "screen_level": guard.screen if guard else "standard"})


# One job per process: the registry holds only this call's pinned agents.
_built: dict[str, tuple[str, type[StudioAgent] | StudioRefused]] = {}


def register(pinned: dict) -> None:
    """Called with every flow view; each (name, pinned sha256) is verified once. A refusal is kept, and logged once."""
    for name, rec in (pinned or {}).items():
        sha = rec.get("sha256") if isinstance(rec, dict) else None
        if name in _built and _built[name][0] == sha:
            continue
        try:
            _built[name] = (sha, build(name, rec))
        except StudioRefused as e:
            log.warning("studio agent %s refused: %s", name, e.code)
            _built[name] = (sha, e)


def lookup(name: str) -> type[StudioAgent] | None:
    """The verified class, None when the name is not a pinned studio agent; raises StudioRefused for a refused one."""
    found = _built.get(name)
    if found is None:
        return None
    if isinstance(found[1], StudioRefused):
        raise found[1]
    return found[1]


def known(name: str) -> bool:
    """A pinned studio agent that verified: a transfer may name it."""
    found = _built.get(name)
    return found is not None and not isinstance(found[1], StudioRefused)


def menu(name: str) -> str:
    """What the caller hears the team is for: the pinned routing menu, else the agent's title."""
    cls = lookup(name)
    return cls.studio_menu if cls is not None else name

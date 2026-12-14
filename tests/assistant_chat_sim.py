"""A cache simulator behind the real _RequestDefaults proxy, and a canned six-turn build chat run through worker.run_turn.
What it measures is what the assistant sends: how many tokens a request writes to, reads from and re-sends outside the
provider's prompt cache, and what the session cap counts for that. Within-turn hits only: the cache is cleared at each turn start."""
import copy
import hashlib
import json
import math
from dataclasses import dataclass, replace
from types import SimpleNamespace

from fake_claude import _ids, _usage
from synapse.policy.model import Subject
from synapse.providers.config import ProvidersConfig
from synapse.providers.factory import _with_role_settings
from synapse.providers.registry import Providers
from synapse.studio import forms
from synapse.studio.activeset import builtin_activeset
from synapse.studio.assistant import tools, worker
from synapse.studio.assistant.quoting import unquote_definition
from synapse.studio.assistant.__main__ import _prompt
from synapse.studio.assistant.limits import AssistantLimits
from synapse.studio.assistant.tools import GUARDRAIL_EXAMPLE
from synapse.studio.assistant.worker import ClaudeForced, Job
from seeded import SEED
from test_studio_assistant_worker import GREET_AND_HAND_OVER

BYTES_PER_TOKEN = 2.5  # calibration: the measured 2.3 KB prompt plus 4.1 KB schemas cached as 2,551 tokens
AGENT_NAME = "zz_card_agent"
TOOL_NAME = "crm_profile"
GUARD_NAME = "zz_card_guard"
FLOW_NAME = "greet_line"
PROPOSE = "draft.propose"


def _canon(x) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"))


def _strip(block: dict) -> dict:
    return {k: v for k, v in block.items() if k != "cache_control"}


def block_tokens(block: dict) -> int:
    return math.ceil(len(_canon(_strip(block))) / BYTES_PER_TOKEN)


def _flatten(kw: dict) -> list[dict]:
    """The request in the provider's cache order: tools, then system, then each message's content blocks."""
    out = [dict(b, _role="tool") for b in kw.get("tools") or []]
    system = kw.get("system") or []
    out += [dict(b, _role="system") for b in ([{"type": "text", "text": system}] if isinstance(system, str) else system)]
    for m in kw["messages"]:
        content = [{"type": "text", "text": m["content"]}] if isinstance(m["content"], str) else m["content"]
        out += [dict(b, _role=m["role"]) for b in content]
    return out


def _unrole(block: dict) -> dict:
    return {k: v for k, v in block.items() if k != "_role"}


class CacheSim:
    """Prefix cache with explicit breakpoints. Shortcut: no 20-block lookback limit and no 512-token minimum; a builder round adds
    2 blocks per call, so upgrade if a test ever spans more than 20 blocks between marks."""

    def __init__(self):
        self.cache: set[str] = set()
        self.requests: list[dict] = []
        self.turn = 0
        self.turn_of: list[int] = []

    def new_turn(self) -> None:
        self.cache.clear()
        self.turn += 1

    @staticmethod
    def marks_of(kw: dict) -> list[int]:
        return [i for i, b in enumerate(_flatten(kw)) if "cache_control" in b]

    @staticmethod
    def _keys(blocks: list[dict]) -> list[str]:
        h, keys = hashlib.sha256(), []
        for b in blocks:
            h.update(_canon([b["_role"], _strip(_unrole(b))]).encode())
            keys.append(h.copy().hexdigest())
        return keys

    def _classify_at(self, kw: dict) -> SimpleNamespace:
        blocks = _flatten(kw)
        toks = [block_tokens(_unrole(b)) for b in blocks]
        marks = self.marks_of(kw)
        keys = self._keys(blocks)
        last = marks[-1] if marks else -1
        q = max((p for p in range(last + 1) if keys[p] in self.cache), default=-1)
        read = sum(toks[:q + 1])
        written = sum(toks[q + 1:last + 1])
        fresh = sum(toks[last + 1:]) if marks else sum(toks)
        self.cache.update(keys[m] for m in marks)
        return SimpleNamespace(fresh=fresh, read=read, written=written, marks=marks, read_end=q, written_end=last)

    def classify(self, kw: dict) -> SimpleNamespace:
        got = self._classify_at(kw)
        self.requests.append({**copy.deepcopy(kw), "_sim": {"read_end": got.read_end, "written_end": got.written_end}})
        self.turn_of.append(self.turn)
        return got

    @staticmethod
    def read_of(kw: dict) -> int:
        """The position of the last block this request read from the cache (-1: none)."""
        return kw["_sim"]["read_end"]

    @staticmethod
    def written_end_of(kw: dict) -> int:
        """The position of the last mark: where this request wrote the cache up to (-1: no mark)."""
        return kw["_sim"]["written_end"]


class SimSDK:
    """A fake SDK: messages.create runs the simulator on what the proxy sent and returns the next scripted reply."""

    def __init__(self, sim: CacheSim, replies: list[tuple[str, dict]]):
        self.sim, self.replies = sim, list(replies)
        self.messages = self

    def create(self, **kw):
        got = self.sim.classify(kw)
        name, args = self.replies.pop(0)
        block = SimpleNamespace(type="tool_use", id=f"toolu_{next(_ids)}", name=tools.wire_name(name), input=args)
        out = block_tokens({"input": args}) + 20
        return SimpleNamespace(content=[block], stop_reason="tool_use", usage=_usage(got.fresh, out, got.read, got.written))


def _resolved(caching: str):
    cfg = {"default": "c", "providers": {"c": {"kind": "anthropic-login", "model": "claude-haiku-5-5"}},
           "roles": {"builder": {"caching": caching}}}
    return Providers(ProvidersConfig.model_validate(cfg), env={}).resolve("builder")


def sim_model(sim: CacheSim, replies: list[tuple[str, dict]], caching: str) -> ClaudeForced:
    sdk = SimSDK(sim, replies)
    resolved = _resolved(caching)
    _with_role_settings(sdk, resolved)
    sdk.resolved = resolved
    return ClaudeForced(sdk)


@dataclass
class ChatRun:
    total: int
    requests: list[dict]
    turn_of: list[int]
    per_turn: list[int]
    calls_per_turn: list[int]
    statuses: list[list[tuple[str, str, str]]]


def _tool_body() -> dict:
    body = forms.form("tool", TOOL_NAME, builtin_activeset())["template"]
    body["title"] = "Customer profile"
    body["http"] |= {"path": "/customers/{customer_id}/profile", "result": [{"name": "segment", "type": "string", "data_class": "personal"}]}
    return body


def _agent_body() -> dict:
    from test_studio_forms import agent_body
    return agent_body(AGENT_NAME) | {"grants": ["list_cards", TOOL_NAME], "guardrail": GUARD_NAME}


def _guard_body(**kw) -> dict:
    return {**GUARDRAIL_EXAMPLE, "name": GUARD_NAME} | kw


def _flow_body() -> dict:
    body = copy.deepcopy(GREET_AND_HAND_OVER)
    body["flow"] = FLOW_NAME
    body["steps"]["help"]["agent"] = AGENT_NAME
    return body


def _propose(kind: str, name: str, body: dict, base_rev: int | None = None) -> tuple[str, dict]:
    return PROPOSE, {"kind": kind, "name": name, "body": body, **({} if base_rev is None else {"base_rev": base_rev})}


def _say(text: str) -> tuple[str, dict]:
    return "say", {"text": text}


UNCAPPED = replace(AssistantLimits(), session_tokens=10**7, daily_tokens_per_admin=10**7)  # the chat is measured, not stopped
SEEDED_FLOW = "lost_card_line"
# (admin text, model replies): the model calls of the measured take four: tool 5, guardrail 5, change request 6, agent 3, flow 4, walk 4
SCRIPT = [
    ("Add a tool that looks up a customer's profile segment.", lambda rev: [
        ("blocks.read", {"kind": "agent"}), ("blocks.read", {"kind": "agent", "name": "front_door"}),
        _propose("tool", TOOL_NAME, _tool_body()), ("flows.read", {"name": SEEDED_FLOW}), _say("I proposed the tool.")]),
    ("Add a guardrail for the card agent that blocks investment advice.", lambda rev: [
        ("blocks.read", {"kind": "agent", "name": "general_help"}), ("blocks.read", {"kind": "agent", "name": "products_loans"}),
        _propose("guardrail", GUARD_NAME, _guard_body()), ("blocks.read", {"kind": "guardrail", "name": GUARD_NAME}),
        _say("I proposed the guardrail.")]),
    ("Make the guardrail answer in two sentences.", lambda rev: [
        ("blocks.read", {"kind": "guardrail", "name": GUARD_NAME}),
        _propose("guardrail", GUARD_NAME, _guard_body(screen="nope", max_reply_sentences=2), rev[GUARD_NAME]),
        _propose("guardrail", GUARD_NAME, _guard_body(refusal="nope", max_reply_sentences=2), rev[GUARD_NAME]),
        _propose("guardrail", GUARD_NAME, _guard_body(max_reply_sentences=2), rev[GUARD_NAME]),
        ("blocks.read", {"kind": "guardrail", "name": GUARD_NAME}), _say("It now answers in two sentences.")]),
    ("Build the card agent. It uses the tool and the guardrail.", lambda rev: [
        _propose("agent", AGENT_NAME, _agent_body()), ("blocks.read", {"kind": "agent", "name": "front_door"}), _say("I proposed the agent.")]),
    ("Build a flow that greets the caller with the card agent and hands over to a person.", lambda rev: [
        ("flows.read", {"name": SEEDED_FLOW}), _propose("flow", FLOW_NAME, _flow_body()),
        ("blocks.read", {"kind": "agent", "name": AGENT_NAME}), _say("I proposed the flow.")]),
    ("Walk me through what I built and how it scored.", lambda rev: [
        ("flows.read", {"name": FLOW_NAME}), ("blocks.read", {"kind": "tool", "name": TOOL_NAME}),
        ("results.read", {"kind": "flow", "name": FLOW_NAME, "version": "v001"}), _say("Here is the walk through.")]),
]
EXPECTED_STATUSES = [
    [("tool", TOOL_NAME, "accepted")],
    [("guardrail", GUARD_NAME, "accepted")],
    [("guardrail", GUARD_NAME, "invalid"), ("guardrail", GUARD_NAME, "invalid"), ("guardrail", GUARD_NAME, "accepted")],
    [("agent", AGENT_NAME, "accepted")],
    [("flow", FLOW_NAME, "accepted")],
    [],
]


def _seed_drafts(env) -> None:
    """The seeded agents and a flow as the admin's own drafts: what a blocks.read of the chat reads back."""
    from flow_fixtures import example_data
    for f in sorted((SEED / "agent").glob("*.json")):
        env.store.create_draft("agent", f.stem, json.loads(f.read_text()), actor="adm-0101")
    env.store.create_draft("flow", SEEDED_FLOW, example_data(), actor="adm-0101")


def canned_chat(env, caching: str, limits: AssistantLimits = UNCAPPED) -> ChatRun:
    """Six turns through worker.run_turn on the real validators, accepting every staged proposal after each turn. With `limits` it stops at a cap."""
    from test_studio_assistant_worker import _real_validators
    _real_validators(env)
    _seed_drafts(env)
    sim, subject = CacheSim(), Subject("staff-gateway", "internal", user="adm-0101", role="admin")
    per_turn, calls, statuses, known = [], [], [], set()
    tokens = lambda: env.assistant.get_session(env.session.id, user="adm-0101").tokens  # noqa: E731
    for text, script in SCRIPT:
        sim.new_turn()
        before, seen = tokens(), len(sim.requests)
        guard = env.store.get_draft("guardrail", GUARD_NAME)
        mid = env.assistant.add_message(env.session.id, "admin", {"text": text, "attachments": []})
        r = worker.run_turn(Job(f"j{mid}", env.session.id, mid), model=sim_model(sim, script({GUARD_NAME: guard.rev if guard else 0}), caching),
                            port=env.port, limits=limits, clock=env.clock, prompt=_prompt())
        per_turn.append(tokens() - before)
        calls.append(len(sim.requests) - seen)
        if limits is not UNCAPPED and r.status != "said":  # a cap test: the chat ends where the cap stops it ("limit", or "unavailable" when the call budget runs out)
            break
        assert r.status == "said", (r, env.says()[-1], len(per_turn))
        for p in env.staging.proposals(subject, env.session.id):
            if p["status"] == "staged" and p["id"] not in known:
                d = env.store.get_draft(p["kind"], p["name"])
                env.staging.accept(subject, p["id"], [c["id"] for c in p["diff"]["changes"]], if_match_rev=d.rev if d else 0)
        fresh = [p for p in env.staging.proposals(subject, env.session.id) if p["id"] not in known]
        known |= {p["id"] for p in fresh}
        statuses.append([(p["kind"], p["name"], p["status"]) for p in fresh])
    return ChatRun(sum(per_turn), sim.requests, sim.turn_of, per_turn, calls, statuses)


def first_catalogue_result(run: ChatRun, turn: int) -> dict:
    """The synthetic catalogue_read result in the first request of that turn, as the model reads it, with the quoting removed."""
    kw = run.requests[run.turn_of.index(turn)]
    got = unquote_definition(json.loads(kw["messages"][-1]["content"][0]["content"]))
    return got.get("result", got)

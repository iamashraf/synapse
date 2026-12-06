"""The registry: which entry serves which role, what it can do, whether it may be used, and a status with no secret."""
import logging
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from synapse.providers.capabilities import Capabilities, effective, probe_state, read_probe
from synapse.prompts.registry import PROMPTS_ROOT
from synapse.providers.config import (LOCAL_HOSTS, REPO_ROOT, ConfigError, Prices, ProviderEntry, ProvidersConfig,  # noqa: F401
                                      is_local_host)
from synapse.providers.gating import gate_status, ungated_agents
from synapse.providers.roles import ROLES, parent_role, role_def, role_names_valid
from synapse.providers.secrets import SecretFileError, read_secret_file

log = logging.getLogger(__name__)
RELAY_ENV = "SYNAPSE_MODEL_RELAY"  # set by deploy/compose.local-models.yaml: the relay's service name inside the stack
RELAY_NAME = re.compile(r"[a-z][a-z0-9-]{0,62}")
LOGIN_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
ANTHROPIC_URL = "https://api.anthropic.com"
ANTHROPIC_ENV = "ANTHROPIC_BASE_URL"
DEFAULT_HOSTS = {"anthropic-login": "api.anthropic.com", "anthropic-key": "api.anthropic.com",
                 "openai": "api.openai.com"}


@dataclass(frozen=True)
class ModelPrice:
    """USD per million tokens. Same shape as piece 5b's; 5b imports this one."""
    input: float
    cache_read: float
    cache_write: float
    output: float


@dataclass(frozen=True)
class Resolved:
    """Everything a call site needs. It holds no secret value: secret_file is a path."""
    role: str
    entry_name: str
    kind: str
    model: str
    base_url: str | None
    secret_file: str | None
    capabilities: Capabilities
    data_leaves_machine: bool
    timeout_s: float | None
    connect_timeout_s: float
    retries: int | None
    max_tokens_param: str
    price_spec: str | Prices
    fallback: tuple[str, ...]
    thinking: str = "default"
    effort: str | None = None
    caching: bool = False
    reasoning_effort: str | None = None
    forced_tool_via: str = "tool_choice"
    escalate: str | None = None


class EgressView(Protocol):
    def allows(self, host: str, port: int) -> bool: ...


class RoleUnavailable(Exception):
    def __init__(self, role: str, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.role, self.reasons = role, reasons


class StartReport:
    def __init__(self, results: dict[str, list[str]], notes: list[str]):
        self._results, self.notes = results, notes

    def ok(self, role: str) -> bool:
        return not self._results[role]

    def reasons(self, role: str) -> list[str]:
        return list(self._results[role])

    def failed(self) -> dict[str, list[str]]:
        return {r: list(x) for r, x in self._results.items() if x}

    def raise_for(self, role: str) -> None:
        if not self.ok(role):
            raise RoleUnavailable(role, self.reasons(role))


def _host_port(entry: ProviderEntry) -> tuple[str, int]:
    if entry.base_url:
        u = urlsplit(entry.base_url)
        return u.hostname, u.port or (443 if u.scheme == "https" else 80)
    return DEFAULT_HOSTS[entry.kind], 443


_is_local = is_local_host


def relayed_url(base_url: str | None, env: Mapping[str, str]) -> str | None:
    """Inside the stack a container has no route to the host's loopback: with SYNAPSE_MODEL_RELAY set, a loopback base_url
    goes to that relay instead (same port and path). The file, its probe record hash and its locality stay the host's."""
    relay = env.get(RELAY_ENV)
    if not relay or not base_url:
        return base_url
    if not RELAY_NAME.fullmatch(relay):
        raise ConfigError(f"{RELAY_ENV} must be one service name (lower-case letters, digits and -)")
    u = urlsplit(base_url)
    if u.hostname not in ("127.0.0.1", "localhost", "::1"):
        return base_url
    return u._replace(netloc=f"{relay}:{u.port or 80}").geturl()


def derived_leaves_machine(entry: ProviderEntry) -> bool:
    return not _is_local(_host_port(entry)[0])


def endpoint(entry: ProviderEntry) -> str | None:
    """scheme://host:port, never the path, user info or query."""
    if not entry.base_url:
        return None
    u = urlsplit(entry.base_url)
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port else "")


class Providers:
    def __init__(self, cfg: ProvidersConfig, env: Mapping[str, str] = os.environ, root: Path = REPO_ROOT,
                 prompts_root: Path = PROMPTS_ROOT):
        self.cfg, self.env, self.root, self.prompts_root = cfg, env, root, prompts_root

    def entries(self) -> list[str]:
        return list(self.cfg.providers)

    def data_leaves_machine(self, entry: ProviderEntry) -> bool:
        """Derived from the host. A declared true wins; a declared false cannot lower a remote host."""
        return derived_leaves_machine(entry) or entry.data_leaves_machine is True

    def _chain(self, role: str, agent: str | None) -> list[str]:
        if agent is not None:
            role = f"{role}.{agent}"
        if not role_names_valid(role):
            raise ValueError(f"unknown role {role}")
        return [role] + ([p] if (p := parent_role(role)) else [])

    def resolve(self, role: str, agent: str | None = None, *, entry: str | None = None) -> Resolved:
        chain = self._chain(role, agent)
        bindings = [b for r in chain if (b := self.cfg.roles.get(r))]
        if entry is not None and entry not in self.cfg.providers:
            raise ValueError(f"unknown entry {entry}")
        name = entry or next((b.provider for b in bindings if b.provider), self.cfg.default)
        e = self.cfg.providers[name]

        def first(attr: str):
            return next((v for b in bindings if (v := getattr(b, attr)) is not None), None)

        def setting(attr: str, default):
            """The nearest binding that sets the field explicitly (voice.<agent> first, then voice)."""
            return next((getattr(b, attr) for b in bindings if attr in b.model_fields_set), default)

        rd = role_def(chain[0])
        timeout = first("timeout_s") if first("timeout_s") is not None else (
            e.timeout_s if e.timeout_s is not None else rd.timeout_s)
        retries = first("retries") if first("retries") is not None else (
            e.retries if e.retries is not None else rd.retries)
        return Resolved(
            role=chain[0], entry_name=name, kind=e.kind, model=e.model, base_url=relayed_url(e.base_url, self.env),
            secret_file=e.secret_file,
            capabilities=effective(e), data_leaves_machine=self.data_leaves_machine(e), timeout_s=timeout,
            connect_timeout_s=e.connect_timeout_s, retries=retries,
            max_tokens_param=e.max_tokens_param or ("max_completion_tokens" if e.kind == "openai" else "max_tokens"),
            price_spec=e.prices, fallback=tuple(next((b.fallback for b in bindings if b.fallback), ())),
            thinking=setting("thinking", "default"), effort=setting("effort", None), caching=setting("caching", False),
            reasoning_effort=e.reasoning_effort, forced_tool_via=e.forced_tool_via, escalate=first("escalate"))

    def accepts_sampling(self, role: str, agent: str | None = None) -> bool:
        """temperature and top_p may be sent: the role's entry and every fallback accept them (a fallback may answer the same request)."""
        r = self.resolve(role, agent)
        return all(effective(self.cfg.providers[n]).sampling for n in (r.entry_name, *r.fallback))

    def _foreign_base_url_in_env(self) -> bool:
        """ANTHROPIC_BASE_URL redirects the SDK, with the login token or key. It is accepted only when unset or empty,
        exactly the Anthropic default (a trailing slash tolerated), or exactly a base_url the providers file declares on
        an anthropic entry. Any other spelling (case, port, userinfo, path, query, spaces, a lookalike host) is refused:
        the comparison is on the whole string, nothing is parsed or normalised."""
        url = self.env.get(ANTHROPIC_ENV)
        if not url:
            return False
        def one(u: str) -> str:
            return u[:-1] if u.endswith("/") else u
        ok = {ANTHROPIC_URL, *(one(e.base_url) for e in self.cfg.providers.values()
                               if e.kind.startswith("anthropic") and e.base_url)}
        return one(url) not in ok

    def require_clean_anthropic_env(self, r: Resolved) -> None:
        """The same rule as startup_check, for every caller that builds a client (the factory calls this)."""
        if r.kind.startswith("anthropic") and self._foreign_base_url_in_env():
            raise ConfigError(f"entry {r.entry_name} talks to Anthropic but {ANTHROPIC_ENV} is set to an address the "
                              f"providers file does not declare; unset it or declare it as the base_url of an anthropic-key entry")

    # --- start-up check -------------------------------------------------------------------------------------------

    def _entry_problem(self, role: str, name: str, *, egress: EgressView | None) -> str | None:
        """Steps 1 to 6 for one entry on one role; the first failure is the answer."""
        e = self.cfg.providers.get(name)
        if e is None:
            return f"role {role}: entry {name} is not in providers"
        if e.kind == "anthropic-login":
            for var in LOGIN_ENV:
                if var in self.env:
                    return (f"role {role}: entry {name} uses the login but {var} is set; "
                            f"unset it or use kind anthropic-key")
        if e.kind.startswith("anthropic") and self._foreign_base_url_in_env():
            return (f"role {role}: entry {name} talks to Anthropic but {ANTHROPIC_ENV} is set to an address the "
                    f"providers file does not declare; unset it or declare it as the base_url of an anthropic-key entry")
        if e.secret_file:
            try:
                read_secret_file(e.secret_file, entry=name)
            except SecretFileError as x:
                return f"role {role}: entry {name} needs its key file {e.secret_file}: {x.why}"
        caps, rd = effective(e), role_def(role)
        if bad := self._setting_problem(role, name, e, caps):
            return bad
        lacks = sorted(n for n in rd.needs if not caps.has(n))
        if lacks:
            return f"role {role}: entry {name} (model {e.model}) lacks {', '.join(lacks)}, which the role needs"
        if e.kind == "openai-compatible":
            if role.split(".")[0] == "voice" and not caps.context_window:  # its history grows all call
                return (f"role {role}: entry {name} declares no context_window; the server may cut a long call's prompt "
                        f"from the front, system text first. Declare it and probe it")
            # a declared window is a claim about the server's setting (Ollama: OLLAMA_CONTEXT_LENGTH): the probe measures it
            probe_needs = sorted(rd.needs & {"tools", "forced_tool"} | ({"context_window"} if caps.context_window else set()))
            if probe_needs:
                rec = read_probe(name, e, self.root)
                if rec is None:
                    return f"role {role}: entry {name} has not been probed; run python -m synapse.providers probe {name}"
                bad = [n for n in probe_needs if rec.checks.get(n) is not True]
                if bad:
                    return f"role {role}: entry {name} failed its probe for {', '.join(bad)}"
        if (self.cfg.policy.remote_for_caller_content == "forbid" and rd.sees_caller_content
                and self.data_leaves_machine(e)):
            return f"role {role}: entry {name} sends caller content off this machine, which policy forbids"
        if egress is not None:
            host, port = _host_port(e)
            if not egress.allows(host, port):
                return f"role {role}: entry {name} needs {host}:{port}, which the egress allow-list does not include"
        return None

    def _setting_problem(self, role: str, name: str, e: ProviderEntry, caps: Capabilities) -> str | None:
        """thinking, effort and caching are applied or refused, never silently dropped."""
        r = self.resolve(role)
        who = f"role {role}: entry {name} (model {e.model})"
        if (r.thinking != "default" or r.effort) and not e.kind.startswith("anthropic"):
            return f"{who} is not an Anthropic entry, so the role's thinking and effort settings cannot apply"
        if r.thinking == "disabled" and not caps.thinking_disable:
            return f"{who} does not accept thinking = \"disabled\", which the role sets"
        if r.thinking == "disabled" and r.effort not in (None, "low", "medium", "high"):
            return f"{who}: thinking = \"disabled\" is accepted only at effort high or below"
        if r.caching and caps.caching != "ephemeral":
            return f"{who} does not support caching = true, which the role sets"
        return None

    def _foreign_base_url_in_env(self) -> bool:
        """ANTHROPIC_BASE_URL redirects the SDK, with the login token or key and the caller's speech. It is accepted
        only when unset or empty, exactly the Anthropic default (a trailing slash tolerated), or exactly a base_url the
        providers file declares on an anthropic entry. Any other spelling (case, port, userinfo, path, query, spaces,
        a lookalike host) is refused: the comparison is on the whole string, nothing is parsed or normalised."""
        url = self.env.get("ANTHROPIC_BASE_URL")
        if not url:
            return False
        def one(u: str) -> str:
            return u[:-1] if u.endswith("/") else u
        ok = {ANTHROPIC_URL, *(one(e.base_url) for e in self.cfg.providers.values()
                               if e.kind.startswith("anthropic") and e.base_url)}
        return one(url) not in ok

    def require_clean_anthropic_env(self, r: Resolved) -> None:
        """The same rule as startup_check, for every caller that builds a client (the factory calls this). Under the local
        profile it also refuses any client that is not local, even one a caller rebuilt with replace() (the studio does)."""
        if self.cfg.policy.profile == "local" and (r.kind != "openai-compatible" or r.data_leaves_machine):
            raise ConfigError(f"entry {r.entry_name} is Anthropic or leaves this machine, which the local profile refuses")
        if r.kind.startswith("anthropic") and self._foreign_base_url_in_env():
            raise ConfigError(f"entry {r.entry_name} talks to Anthropic but {ANTHROPIC_ENV} is set to an address the "
                              f"providers file does not declare; unset it or declare it as the base_url of an anthropic-key entry")

    def _gate_problems(self, role: str, agent: str, entries: Iterable[tuple[str, str]]) -> list[str]:
        """Step 9: the agent's active prompt must be gated for the model of each entry (the primary, then each fallback).
        SYNAPSE_UNGATED_AGENTS skips this for the agents it names; every start then logs a warning."""
        out = []
        for label, name in entries:
            st = gate_status(agent, name, self)
            if st.gated:
                continue
            if agent in ungated_agents(self.env):
                log.warning("agent %s runs on an ungated model (override)", agent)
            else:
                out.append(f"{label}{st.message}")
        return out

    def startup_check(self, roles: Iterable[str], *, agents: Iterable[str] = (),
                      egress: EgressView | None = None) -> StartReport:
        todo = list(dict.fromkeys([*roles, *(f"voice.{a}" for a in agents)]))
        results: dict[str, list[str]] = {}
        for role in todo:
            r = self.resolve(role)
            problem = self._entry_problem(role, r.entry_name, egress=egress)
            reasons = [problem] if problem else []
            for fb in r.fallback:
                if p := self._entry_problem(role, fb, egress=egress):
                    reasons.append(f"fallback {fb}: {p}")
            if r.escalate and (p := self._entry_problem(role, r.escalate, egress=egress)):
                reasons.append(f"escalate {r.escalate}: {p}")
            if role.startswith("voice."):
                reasons += self._gate_problems(role, role[6:], [("", r.entry_name), *((f"fallback {fb}: ", fb) for fb in r.fallback)])
            results[role] = reasons
        notes = [f"entry {n}: data_leaves_machine = false is ignored, the host {_host_port(e)[0]} is remote"
                 for n, e in self.cfg.providers.items() if e.data_leaves_machine is False and derived_leaves_machine(e)]
        return StartReport(results, notes)

    def all_roles(self) -> list[str]:
        return list(dict.fromkeys([*ROLES, *self.cfg.roles]))

    # --- status ---------------------------------------------------------------------------------------------------

    def public_status(self) -> list[dict]:
        """One row per role. No key, no key path, no user info; the endpoint is scheme, host and port only."""
        rows = []
        for role in self.all_roles():
            r = self.resolve(role)
            e = self.cfg.providers[r.entry_name]
            needs_probe = e.kind == "openai-compatible"
            prompt = self._prompt_status(role)
            rows.append({**({"prompt": prompt} if prompt else {}), **{
                "role": role, "entry": r.entry_name, "kind": r.kind, "model": r.model, "base_url": endpoint(e),
                "data_leaves_machine": r.data_leaves_machine, "capabilities": dict(vars(r.capabilities)),
                "probe": probe_state(r.entry_name, e, self.root) if needs_probe else "not needed",
                "prices": r.price_spec if isinstance(r.price_spec, str) else r.price_spec.model_dump(),
                "fallback": list(r.fallback), **({"escalate": r.escalate} if r.escalate else {}),
                "profile": self.cfg.policy.profile, **self._settings_text(r)}})
        return rows

    @staticmethod
    def _settings_text(r: Resolved) -> dict:
        parts = ([f"thinking {'off' if r.thinking == 'disabled' else r.thinking}"] if r.thinking != "default" else []) \
            + ([f"effort {r.effort}"] if r.effort else []) + (["caching on"] if r.caching else [])
        return {"settings": ", ".join(parts)} if parts else {}

    def _prompt_status(self, role: str) -> str | None:
        """Whether the active prompt is gated for the model of a voice role: one agent, or all that have no role of their own."""
        from synapse.specialists import FRONT_DOOR, names  # lazy: specialists imports the prompts
        if role == "voice":
            agents = sorted(a for a in names() | {FRONT_DOOR} if f"voice.{a}" not in self.cfg.roles)
        elif role.startswith("voice."):
            agents = [role[6:]]
        else:
            return None
        off = ungated_agents(self.env)
        out = []
        for a in agents:
            st = gate_status(a, self.resolve(f"voice.{a}").entry_name, self)
            text = st.label + (", UNGATED (override)" if not st.gated and a in off else "")
            out.append(text if role != "voice" else f"{a} {text}")
        return "; ".join(out)


def span_tags(resolved: Resolved | None) -> dict:
    """Trace attributes for one model call: the entry, and for a free (local) model an explicit zero cost, so Langfuse shows
    0 rather than no cost for a model id it has no price row for. Names and numbers only."""
    if resolved is None:
        return {}
    out = {"synapse.provider": resolved.entry_name}
    if (leaves := getattr(resolved, "data_leaves_machine", None)) is not None:  # a test double may carry only name and model
        out["synapse.data_leaves_machine"] = leaves
    if getattr(resolved, "price_spec", None) == "free":
        out["langfuse.observation.cost_details"] = '{"input": 0, "output": 0, "total": 0}'
    return out


def price_for(resolved: Resolved) -> ModelPrice | None:
    """None for 'builtin' (piece 5b fills it and fails closed on an unknown price), zero for 'free'."""
    spec = resolved.price_spec
    if spec == "builtin":
        return None
    if spec == "free":
        return ModelPrice(0.0, 0.0, 0.0, 0.0)
    return ModelPrice(spec.input, spec.cache_read, spec.cache_write, spec.output)

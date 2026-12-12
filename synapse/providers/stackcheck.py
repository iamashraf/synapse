"""What the compose file must give the provider entries: egress for their hosts, their key files in the right services,
and the config and probe records read-only in the services that call models. It only reads; it never edits compose,
EGRESS_ALLOW or EGRESS_FORWARD."""
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from synapse.egress.proxy import Policy
from synapse.providers.config import REPO_ROOT, ProvidersConfig, is_local_host
from synapse.providers.registry import Providers, Resolved, _host_port
from synapse.providers.roles import role_def

COMPOSE = REPO_ROOT / "deploy" / "compose.yaml"
TOML_TARGET = "/app/deploy/providers.toml"
RESULTS_TARGET = "/app/results/providers"
LEDGER_SERVICES = ("agent", "observer", "studio-assistant")  # the services that call paid models: they share the usage ledger volume
MODEL_SERVICES = ("agent", "observer", "studio")  # the compose services that call models and so read the config and the probe records


@dataclass(frozen=True)
class EgressNeed:
    allow: str | None = None  # "host:port" for EGRESS_ALLOW
    forward: str | None = None  # "port=host.containers.internal:port" for EGRESS_FORWARD
    url: str | None = None  # the base URL a worker uses to reach a forward


@dataclass(frozen=True)
class EgressView:
    """What the egress proxy lets through. open=True: there is no egress service, workers reach any host."""
    open: bool = False
    connect: frozenset[tuple[str, int]] = frozenset()
    forwards: dict[int, tuple[str, int]] = field(default_factory=dict)

    def allows(self, host: str, port: int) -> bool:
        return self.open or (host, port) in self.connect


def required_egress(r: Resolved) -> EgressNeed:
    host, port = _host_port(r)
    if is_local_host(host):
        return EgressNeed(forward=f"{port}=host.containers.internal:{port}", url=f"http://egress:{port}/v1")
    return EgressNeed(allow=f"{host}:{port}")


def _split(hostport: str) -> tuple[str, int]:
    host, _, port = hostport.rpartition(":")
    return host, int(port)


def _compose(path: Path) -> dict:
    return yaml.safe_load(path.read_text())["services"]


def load_egress_view(compose_path: Path = COMPOSE) -> EgressView:
    egress = _compose(compose_path).get("egress")
    if egress is None:
        return EgressView(open=True)
    env = egress.get("environment") or {}
    if isinstance(env, list):
        env = dict(e.partition("=")[::2] for e in env)
    p = Policy.from_env({k: str(env.get(k, "")) for k in ("EGRESS_ALLOW", "EGRESS_FORWARD")})
    return EgressView(connect=p.connect, forwards=p.forwards)


def _mounts(service: dict) -> list[tuple[str, bool]]:
    """(target, read_only) of each bind mount; a named volume has no path in its source and is skipped."""
    out = []
    for v in service.get("volumes", []):
        if isinstance(v, dict):
            if v.get("type") == "bind":
                out.append((v["target"], bool(v.get("read_only"))))
            continue
        src, _, rest = v.partition(":")
        if "/" in src or src.startswith((".", "$")):
            tgt, _, opts = rest.partition(":")
            out.append((tgt, "ro" in opts.split(",")))
    return out


def _covers(target: str, path: str) -> bool:
    return path == target or path.startswith(target.rstrip("/") + "/")


def _env(service: dict) -> dict:
    env = service.get("environment") or {}
    return dict(e.partition("=")[::2] for e in env) if isinstance(env, list) else {k: str(v) for k, v in env.items()}


def _ledger_volume(service: dict, db: str) -> str | None:
    """The named volume mounted at the folder holding USAGE_DB, or None (a bind mount or nothing is not it)."""
    for v in service.get("volumes", []):
        src, _, rest = (v.partition(":") if isinstance(v, str) else (str(v.get("source", "")), ":", str(v.get("target", ""))))
        if "/" not in src and not src.startswith((".", "$")) and src and db.startswith(rest.partition(":")[0].rstrip("/") + "/"):
            return src
    return None


def ledger_status(compose: Path = COMPOSE) -> tuple[list[str], str]:
    """(problems, one line to show): every service that calls paid models sets USAGE_DB on the same named volume. A bind
    mount is a problem: its file locks are unreliable on the VM."""
    services, out, seen = _compose(compose), [], {}
    for name in LEDGER_SERVICES:
        if name not in services:
            continue
        db = _env(services[name]).get("USAGE_DB")
        vol = _ledger_volume(services[name], db) if db else None
        if not db:
            out.append(f"service {name} has no USAGE_DB: its model spend is not recorded and its budgets cannot be checked")
        elif vol is None:
            out.append(f"service {name}: USAGE_DB {db} is not on a named volume")
        else:
            seen[name] = (vol, db)
    if len(set(seen.values())) > 1:
        out.append("services do not share one usage ledger volume and path: " + ", ".join(f"{n} {v}:{d}" for n, (v, d) in seen.items()))
    mode = {n: _env(services[n]).get("SPEND_ENFORCE", "unset") for n in LEDGER_SERVICES if n in services}
    where = ", ".join(sorted({f"volume {v} file {d}" for v, d in seen.values()})) or "none"
    return out, f"usage ledger: {where}; SPEND_ENFORCE " + ", ".join(f"{n}={m}" for n, m in mode.items())


def _chain(p: Providers, role: str) -> list[Resolved]:
    r = p.resolve(role)
    return [r, *(p.resolve(role, entry=fb) for fb in r.fallback)]


def check_stack(cfg: ProvidersConfig, compose: Path, roles: Iterable[str]) -> list[str]:
    services = _compose(compose)
    view = load_egress_view(compose)
    p = Providers(cfg)
    out: list[str] = []
    users: dict[str, set[str]] = {}  # secret_file -> services whose roles use it
    for role in roles:
        svc = role_def(role).service
        if svc not in services:
            continue  # a native or studio role: not in this compose
        for r in _chain(p, role):
            if r.secret_file:
                users.setdefault(r.secret_file, set()).add(svc)
                if not any(_covers(t, r.secret_file) for t, _ in _mounts(services[svc])):
                    out.append(f"role {role}: entry {r.entry_name} key file {r.secret_file} is not a bind mount of service {svc} in compose")
            need = required_egress(r)
            if view.open:
                continue
            if need.allow and not view.allows(*_split(need.allow)):
                out.append(f"role {role}: entry {r.entry_name} needs {need.allow} in EGRESS_ALLOW "
                           f"(owner approval required, nothing is added automatically)")
            if need.forward:
                port = int(need.forward.partition("=")[0])
                if port not in view.forwards:
                    out.append(f"role {role}: entry {r.entry_name} is a local server; it needs {need.forward} in "
                               f"EGRESS_FORWARD (owner approval required) and base_url {need.url}")
    for path, used in users.items():
        for name, d in services.items():
            if name not in used and any(_covers(t, path) for t, _ in _mounts(d)):
                out.append(f"key file {path} is mounted into service {name}, which has no role using it")
    for name, d in services.items():
        ms = dict(_mounts(d))
        for target, label in ((TOML_TARGET, "deploy/providers.toml"), (RESULTS_TARGET, "results/providers")):
            if name in MODEL_SERVICES:
                if target not in ms:
                    out.append(f"service {name} does not mount {label} at {target}")
                elif not ms[target]:
                    out.append(f"service {name} mounts {label} but not read-only")
            elif target in ms:
                out.append(f"service {name} mounts {label}; only {' and '.join(MODEL_SERVICES)} may")
    if cfg.budgets:  # a budget is only as good as the ledger it is charged in
        out += ledger_status(compose)[0]
    return out

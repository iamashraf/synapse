"""Read the deploy/compose*.yaml files without compose: the volumes they declare and the merged services of one stack choice."""
import os
import re
from collections.abc import Mapping
from pathlib import Path

import yaml

# mtls-proof is a throwaway proof project (scripts/prove_mtls_compose.py), never part of the stack
NOT_THE_STACK = {"compose.mtls-proof.yaml"}


class Override(list):
    """A list tagged !override: it replaces the base file's list instead of adding to it."""


class _Loader(yaml.SafeLoader):
    pass


def _tagged(loader, suffix, node):
    if isinstance(node, yaml.SequenceNode):
        seq = loader.construct_sequence(node, deep=True)
        return Override(seq) if suffix == "override" else seq
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    return loader.construct_scalar(node)


_Loader.add_multi_constructor("!", _tagged)


def load(path: Path) -> dict:
    return yaml.load(path.read_text(), _Loader) or {}


def volume_names(root: Path) -> list[str]:
    """Every named volume any stack file declares (compose prefixes the project name)."""
    names: set[str] = set()
    for f in (root / "deploy").glob("compose*.yaml"):
        if f.name not in NOT_THE_STACK:
            names |= set(load(f).get("volumes") or {})
    return sorted(names)


def stack_files(root: Path, on: Mapping[str, bool]) -> list[Path]:
    """The files `scripts/stack.sh up` layers for these choices, lowest precedence first.
    `on` keys: mtls, demo, mcp, quic, console_tls, local, tts_mlx, pg.
    shortcut: mirrors compose() in stack.sh by hand; if the two drift, the sizing here is off, not the stack."""
    f, mtls, local = on.get, bool(on.get("mtls")), bool(on.get("local"))
    wanted = [
        ("compose.yaml", True),
        ("compose.mtls.yaml", mtls),
        ("compose.mcp-apps.yaml", f("mcp") and mtls),
        ("compose.console-tls.yaml", f("console_tls") and mtls),
        ("compose.demo.yaml", f("demo")),
        ("compose.demo-mtls.yaml", f("demo") and mtls),
        ("compose.quic.yaml", f("quic") and mtls),
        ("compose.local-models.yaml", local),
        ("compose.local-models-mtls.yaml", local and mtls),
        ("compose.tts-mlx-relay.yaml", local and f("tts_mlx")),
        ("compose.tts-mlx.yaml", f("tts_mlx")),
        ("compose.callstate-pg.yaml", f("pg")),
    ]
    return [root / "deploy" / n for n, use in wanted if use]


def merged_services(files: list[Path]) -> dict[str, dict]:
    """Per service: mem_limit, cpus, replicas, profiles, ports and volumes, later files over earlier ones."""
    out: dict[str, dict] = {}
    for f in files:
        for name, svc in (load(f).get("services") or {}).items():
            cur = out.setdefault(name, {"ports": [], "volumes": [], "profiles": []})
            for k in ("mem_limit", "cpus", "profiles"):
                if k in svc:
                    cur[k] = svc[k]
            if "replicas" in (svc.get("deploy") or {}):
                cur["replicas"] = svc["deploy"]["replicas"]
            for k in ("ports", "volumes"):
                if k in svc:
                    cur[k] = list(svc[k]) if isinstance(svc[k], Override) else cur[k] + list(svc[k])
    return out


def mem_mib(value) -> int:
    m = re.fullmatch(r"(\d+)([kmg]?)", str(value).lower())
    return int(m[1]) * {"": 1 / 2**20, "k": 1 / 1024, "m": 1, "g": 1024}[m[2]] if m else 0


def expand(text: str, env: Mapping[str, str]) -> str | None:
    """${VAR}, ${VAR:-default} and ~ the way compose reads them; None when a variable has no value and no default."""
    def sub(m):
        v = env.get(m[1]) or m[2]
        if v is None:
            raise KeyError(m[1])
        return v
    try:
        return os.path.expanduser(re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", sub, text))
    except KeyError:
        return None


def active(services: dict[str, dict], profiles: set[str]) -> dict[str, dict]:
    """A service with a profile starts only when one of its profiles is on."""
    return {n: s for n, s in services.items() if not s["profiles"] or set(s["profiles"]) & profiles}


def host_sources(services: dict[str, dict], deploy_dir: Path, env: Mapping[str, str]) -> list[Path]:
    """Every host path the given services bind-mount, absolute and not resolved through symlinks."""
    paths: set[Path] = set()
    for svc in services.values():
        for v in svc["volumes"]:
            src = v.get("source") if isinstance(v, dict) and v.get("type") == "bind" else (v.split(":")[0] if isinstance(v, str) else None)
            src = expand(src, env) if src else None
            if src and src.startswith(("/", ".")) and not src.startswith("/dev/"):
                paths.add(Path(os.path.normpath(deploy_dir / src)))
    return sorted(paths)

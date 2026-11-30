"""No credential inline in compose: lists file, service, variable and place (names only, never a value); exit 1 on any.
A credential-looking environment name (synapse.providers.secrets.SECRET_NAME, less ALLOWED_NAMES) must be NAME_FILE;
no command, entrypoint or healthcheck may interpolate a credential-looking ${VAR} or carry a URL with a password.
Used by `scripts/stack.sh secrets-check` and tests/test_compose_no_inline_secrets.py."""
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from synapse.providers.secrets import ALLOWED_NAMES, SECRET_NAME, plain_secret_names  # noqa: E402

VAR = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)")
URL_PASSWORD = re.compile(r"://[^/\s:@]*:[^/\s@]+@")  # the user may be empty: redis://:pw@host
# the on-demand mTLS proof project (a scratch stack, never the real one) runs with fixed fixture credentials
FIXTURES = {("compose.mtls-proof.yaml", "callstate", "LIVEKIT_API_SECRET")}


class _Loader(yaml.SafeLoader):
    """Safe YAML plus compose's !override merge tag (deploy/compose.local-models.yaml): the value is read as plain data."""


_Loader.add_constructor("!override", lambda ld, n: ld.construct_sequence(n) if isinstance(n, yaml.SequenceNode) else ld.construct_mapping(n))


def _secret_var(name: str) -> bool:
    return bool(SECRET_NAME.search(name)) and not name.endswith("_FILE") and name not in ALLOWED_NAMES


def _env(d) -> dict[str, str]:
    e = d.get("environment") or {}
    if isinstance(e, list):
        e = dict(item.split("=", 1) if "=" in item else (item, "") for item in e)
    return {k: "" if v is None else str(v) for k, v in e.items()}


def inline_secrets(files) -> list[tuple[str, str, str, str]]:
    out = []
    for f in files:
        f = Path(f)
        for svc, d in (yaml.load(f.read_text(), Loader=_Loader).get("services") or {}).items():
            env = _env(d)
            if d.get("env_file") and (d.get("secrets") or any(k.endswith("_FILE") and v.startswith("/run/secrets/") for k, v in env.items())):
                out.append((f.name, svc, "env_file", "env_file on a service with credentials"))
            for k in plain_secret_names(env):
                out.append((f.name, svc, k, "environment"))
            for k, v in env.items():
                out += [(f.name, svc, f"{k}=${{{n}}}", "environment") for n in VAR.findall(v) if _secret_var(n)]
                if URL_PASSWORD.search(v):
                    out.append((f.name, svc, k, "url with a password"))
            hc = (d.get("healthcheck") or {}).get("test")
            for where, val in (("command", d.get("command")), ("entrypoint", d.get("entrypoint")), ("healthcheck", hc)):
                text = " ".join(val) if isinstance(val, list) else str(val or "")
                out += [(f.name, svc, n, where) for n in VAR.findall(text) if _secret_var(n)]
                if URL_PASSWORD.search(text) or "--requirepass" in text:
                    out.append((f.name, svc, "-", f"{where} carries a password"))
    return [o for o in out if (o[0], o[1], o[2]) not in FIXTURES]


def main() -> int:
    bad = inline_secrets(sorted((ROOT / "deploy").glob("compose*.yaml")))
    for f, svc, name, where in bad:
        print(f"INLINE  {f} {svc} {name} ({where})")
    print("compose inline credentials: " + ("FAIL" if bad else "PASS (none)"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

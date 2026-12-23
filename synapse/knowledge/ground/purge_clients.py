"""The purge clients: one per provider that names a purge_secret_file in the grounding file (contract rev 8 proposal). Built apart from the router so the search
path and the sync path carry no purge credential. A purge client presents the write certificate (a provider allows purges from the ingest identity) and the purge
token, which must differ from every other token: the read and write tokens of every provider, the other purge tokens, and the host's own read and write bearers."""
import os
from collections.abc import Mapping
from pathlib import Path

from synapse.knowledge.gates import read_token_from_env, write_token_from_env
from synapse.knowledge.ground import write_identity
from synapse.knowledge.ground.config import load_grounding
from synapse.knowledge.ground.purge_client import PurgeClient
from synapse.knowledge.ground.router import INGEST_TIMEOUT_S, grounding_file
from synapse.providers.config import REPO_ROOT
from synapse.providers.secrets import ConfigError, read_secret_file


def build(path: Path | None = None, env: Mapping[str, str] = os.environ) -> dict[str, PurgeClient]:
    """name -> client, for every provider with a purge_secret_file. A refusal is a ConfigError naming the file and entry, never a value."""
    path = Path(path) if path else grounding_file(env)
    entries = load_grounding(path).providers
    tokens = {(name, kind): read_secret_file(str(REPO_ROOT / f), entry=f"{path.name} providers.{name} {kind}").reveal()
              for name, e in entries.items() for kind, f in (("read", e.secret_file), ("write", e.write_secret_file), ("purge", e.purge_secret_file)) if f}
    host = {"KNOWLEDGE_READ_TOKEN_FILE": read_token_from_env(env), "KNOWLEDGE_WRITE_TOKEN_FILE": write_token_from_env(env)}
    out: dict[str, PurgeClient] = {}
    for name, e in entries.items():
        if not e.purge_secret_file:
            continue
        where = f"{path.name}: providers.{name}"
        token = tokens[(name, "purge")]
        same = [f"providers.{n} {k}" for (n, k), t in tokens.items() if t == token and (n, k) != (name, "purge")] + [n for n, t in host.items() if t == token]
        if same:
            raise ConfigError(f"{where}: the purge token is also {same[0]}: the credentials must all differ")
        try:
            if e.url.startswith("https://"):
                if not e.write_tls_dir:
                    raise ValueError("an https provider with a purge token needs write_tls_dir, the knowledge-ingest certificate folder")
                tls_dir = write_identity.check(str(REPO_ROOT / e.write_tls_dir), env.get("TLS_CLIENT_DIR"))
            else:
                tls_dir = None
            out[name] = PurgeClient(e.url, token, timeout_s=e.timeout_s or INGEST_TIMEOUT_S, server_name=e.server_name, peer=e.peer, tls_dir=tls_dir)
        except (ValueError, OSError) as err:
            raise ConfigError(f"{where}: {err}") from None
    return out


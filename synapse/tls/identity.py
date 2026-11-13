"""Who is on the other end of a connection: the SPIFFE-style URI SAN of a CA-issued certificate. Standard library only."""
import re
from collections.abc import Mapping

_SPIFFE = re.compile(r"spiffe://synapse\.internal/([a-z][a-z0-9-]{0,31})")


def peer_identity(cert: dict | None) -> str | None:
    """The name in the certificate's one `spiffe://synapse.internal/<name>` URI SAN. None if there is not exactly one."""
    uris = [value for kind, value in (cert or {}).get("subjectAltName", ()) if kind == "URI"]
    match = _SPIFFE.fullmatch(uris[0]) if len(uris) == 1 else None
    return match.group(1) if match else None


def allowed(policy: Mapping[str, frozenset[str]], key: str, principal: str | None) -> bool:
    """Deny by default: no entry, no principal, or a principal not listed. "*" means any CA-issued identity, never `browser`."""
    entry = policy.get(key)
    if entry is None or principal is None:
        return False
    return principal in entry or ("*" in entry and principal != "browser")

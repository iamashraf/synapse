"""One credential per audience: minted, digested and checked here. Tokens are never logged or put in an error."""
import hashlib
import hmac
import secrets

AUDIENCES: dict[str, str] = {"caller": "", "capability": "", "memory": "mem_", "knowledge": "knw_", "control": "ctl_"}
MAX_TOKEN = 256
_BY_PREFIX = {p: a for a, p in AUDIENCES.items() if p}


def mint(audience: str) -> tuple[str, str]:
    """Return (token, digest). The caller and capability tokens keep today's 24-byte, unprefixed form."""
    if audience not in AUDIENCES:
        raise ValueError(f"unknown audience {audience!r}")
    prefix = AUDIENCES[audience]
    token = prefix + secrets.token_urlsafe(32) if prefix else secrets.token_urlsafe(24)
    return token, digest(token)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode(errors="surrogatepass")).hexdigest()


def check(stored_digest: str, presented: str) -> bool:
    if not presented or len(presented) > MAX_TOKEN:
        return False
    return hmac.compare_digest(digest(presented).encode(), stored_digest.encode())


def audience_of(token: str) -> str | None:
    """The audience a prefix names; None for an unprefixed token (caller or capability, the route decides)."""
    return next((a for p, a in _BY_PREFIX.items() if token.startswith(p)), None)


def rotate(call: dict, audience: str) -> str:
    """Replace the call's digest for one audience. The old token stops matching at once."""
    token, dig = mint(audience)
    call.setdefault("credentials", {})[audience] = dig
    return token


def bearer(header: str) -> str | None:
    scheme, _, token = header.partition(" ")
    return token if scheme == "Bearer" and 1 <= len(token) <= MAX_TOKEN else None

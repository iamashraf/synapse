"""Owner shell co-sign: `scripts/studio.sh cosign <kind> <name> <version> <sha>`. Posts to the studio internal route over
mTLS as identity owner-cli. Prints the version, the first 12 hex of the sha and ok. Never prints a certificate or a key."""
import http.client
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from synapse.studio.blocks.common import NAME, VERSION
from synapse.studio.store import KINDS
from synapse.tls.files import client_context

IDENTITY = "owner-cli"
PATH = "/internal/studio/v1/cosign"
TIMEOUT = 10.0
_SHA = re.compile(r"[0-9a-f]{64}")
Transport = Callable[[str, str, dict], dict]


def _mtls_post(identity: str, path: str, body: dict) -> dict:
    """STUDIO_URL is the studio internal base URL; the folder holds the owner-cli client tls.crt, tls.key and ca.crt."""
    url = urlsplit(os.environ["STUDIO_URL"])
    folder = Path(os.environ.get("STUDIO_COSIGN_TLS_DIR") or Path(os.environ.get("SYNAPSE_PKI_DIR", ".pki")) / "live" / f"{identity}-client")
    conn = http.client.HTTPSConnection(url.hostname, url.port or 443, timeout=TIMEOUT, context=client_context(folder))
    try:
        conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        resp = conn.getresponse()
        return json.loads(resp.read(65536))
    finally:
        conn.close()


def main(argv: list[str], *, transport: Transport = _mtls_post) -> int:
    if len(argv) != 4 or argv[0] not in KINDS or not NAME.fullmatch(argv[1]) or not VERSION.fullmatch(argv[2]) \
            or not _SHA.fullmatch(argv[3]):
        print("usage: studio.sh cosign <kind> <name> <version> <sha: 64 lowercase hex>", file=sys.stderr)
        return 2
    kind, name, version, sha = argv
    try:
        reply = transport(IDENTITY, PATH, {"kind": kind, "name": name, "version": version, "sha": sha})
    except Exception as e:  # the message may carry a path or key text: print only the type
        print(f"cosign failed: {type(e).__name__}", file=sys.stderr)
        return 1
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        err = reply.get("error") if isinstance(reply, dict) else None  # the studio error shape: {"error": {"code", ...}}
        code = err.get("code") if isinstance(err, dict) else reply.get("code") if isinstance(reply, dict) else None
        print(f"cosign refused: {code if isinstance(code, str) and re.fullmatch(r'[a-z_]{1,40}', code) else 'unknown'}", file=sys.stderr)
        return 1
    print(version, sha[:12], "ok")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

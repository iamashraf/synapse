"""A tiny HTTPS GET for health checks and host probes. Prints only a status or an error class. Standard library only.

    python -m synapse.tls.probe https://127.0.0.1:8803/healthz --server-name callstate [--client-dir DIR | --no-client-cert] [--ca FILE] [--host HOST:PORT]
Defaults come from TLS_CLIENT_DIR. Exit 0 on a 2xx response, 1 otherwise.
"""
import argparse
import os
import socket
import ssl
import sys
from pathlib import Path
from urllib.parse import urlsplit


def probe(url: str, *, server_name: str, client_dir: Path | None, ca: Path, timeout: float = 3.0,
          host: str | None = None) -> int:
    """GET `url` over TLS, checking the server certificate against `ca` for `server_name`. Returns the HTTP status.
    `host` is the Host header when it is not `server_name` (a server that checks name:port)."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("probe needs an https URL")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=str(ca))
    if client_dir is not None:
        ctx.load_cert_chain(Path(client_dir) / "tls.crt", Path(client_dir) / "tls.key")
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    request = f"GET {path} HTTP/1.1\r\nHost: {host or server_name}\r\nConnection: close\r\n\r\n".encode("ascii")
    with socket.create_connection((parts.hostname, parts.port or 443), timeout=timeout) as raw:
        with ctx.wrap_socket(raw, server_hostname=server_name) as tls:
            tls.sendall(request)
            head = b""
            while b"\r\n" not in head and len(head) < 1024:
                chunk = tls.recv(256)
                if not chunk:
                    break
                head += chunk
    line = head.split(b"\r\n", 1)[0].split()
    if len(line) < 2 or not line[0].startswith(b"HTTP/") or not line[1].isdigit():
        raise ValueError("not an HTTP response")
    return int(line[1])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m synapse.tls.probe")
    p.add_argument("url")
    p.add_argument("--server-name", required=True)
    group = p.add_mutually_exclusive_group()
    group.add_argument("--client-dir", type=Path)
    group.add_argument("--no-client-cert", action="store_true")
    p.add_argument("--ca", type=Path)
    p.add_argument("--host", help="Host header, when it differs from --server-name")
    a = p.parse_args(argv)
    env_dir = os.environ.get("TLS_CLIENT_DIR")
    client_dir = None if a.no_client_cert else (a.client_dir or (Path(env_dir) if env_dir else None))
    ca = a.ca or (Path(a.client_dir or env_dir or ".") / "ca.crt")
    try:
        status = probe(a.url, server_name=a.server_name, client_dir=client_dir, ca=ca, host=a.host)
    except Exception as e:  # any failure is "not healthy"; only the class is printed, never a message that could carry a path or key
        print(type(e).__name__)
        return 1
    print(status)
    return 0 if 200 <= status < 300 else 1


if __name__ == "__main__":
    sys.exit(main())

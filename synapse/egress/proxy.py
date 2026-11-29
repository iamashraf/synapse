"""Allow-list egress proxy. Default deny: only listed host:port pairs get a tunnel, and only to public addresses.

Standard library only. The request line is the only part of a request that is read. Nothing from a request
is logged except the validated host and port, the decision and the byte counts.
"""

import asyncio
import ipaddress
import json
import logging
import re
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

log = logging.getLogger("synapse.egress")

HEADER_TIMEOUT = 5.0
CONNECT_TIMEOUT = 5.0
IDLE_TIMEOUT = 120.0
TOTAL_TIMEOUT = 3600.0
MAX_HEADER = 4096

_HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?")
_LABEL = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?")
_CONNECT = re.compile(r"CONNECT ([^ ]+) HTTP/1\.[01]")
_OTHER = re.compile(rb"[A-Z]{3,10} [^ ]+ HTTP/\d(\.\d)?")


def _split_port(text: str) -> tuple[str, int]:
    host, sep, port = text.rpartition(":")
    if not sep or not host or not (port.isascii() and port.isdigit() and len(port) <= 5 and 1 <= int(port) <= 65535):
        raise ValueError("bad port")
    return host, int(port)


def parse_connect(line: bytes) -> tuple[str, int]:
    """Parse `CONNECT host:port HTTP/1.x` into a normalised (host, port). Raises ValueError(reason)."""
    try:
        text = line.decode("ascii")
    except UnicodeDecodeError:
        raise ValueError("not ascii") from None
    m = _CONNECT.fullmatch(text)
    if not m:
        raise ValueError("not a CONNECT request")
    host, port = _split_port(m.group(1))
    host = host.lower()
    labels = host.split(".")
    if not _HOST.fullmatch(host) or not all(_LABEL.fullmatch(x) for x in labels):
        raise ValueError("bad host")
    # A real name ends in a letter label: this refuses 127.1, 2130706433, 0x7f.1 and every other numeric form.
    if labels[-1].isdigit() or labels[-1].startswith("0x") or any(x.startswith("xn--") for x in labels):
        raise ValueError("ip literal or idn host")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host, port
    raise ValueError("ip literal or idn host")


@dataclass(frozen=True)
class Policy:
    connect: frozenset[tuple[str, int]]
    forwards: dict[int, tuple[str, int]] = field(default_factory=dict)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Policy":
        items = [s.strip() for s in env.get("EGRESS_ALLOW", "").split(",") if s.strip()]
        if not items and not env.get("EGRESS_FORWARD", "").strip():  # a forward-only relay (Whisper for the console) is fine
            raise ValueError("EGRESS_ALLOW and EGRESS_FORWARD are empty: the proxy denies everything, so it refuses to start")
        # Allow-list entries meet the same rules as a request, so an IP literal cannot be listed.
        connect = frozenset(parse_connect(f"CONNECT {i} HTTP/1.1".encode()) for i in items)
        forwards: dict[int, tuple[str, int]] = {}
        for item in (s.strip() for s in env.get("EGRESS_FORWARD", "").split(",") if s.strip()):
            listen, sep, target = item.partition("=")
            if not sep or not listen.isdigit() or int(listen) > 65535 or int(listen) in forwards:
                raise ValueError(f"bad EGRESS_FORWARD entry: {item!r}")
            host, port = _split_port(target)
            if re.search(r"\s", host):
                raise ValueError(f"bad EGRESS_FORWARD entry: {item!r}")
            forwards[int(listen)] = (host, port)
        return cls(connect, forwards)


Resolver = Callable[[str, int], Awaitable[str]]


async def resolve_public(host: str, port: int) -> str:
    """Resolve once; refuse unless every answer is a global address. The caller connects to the returned address."""
    infos = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM), CONNECT_TIMEOUT
    )
    addrs = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    addrs = [a.ipv4_mapped if getattr(a, "ipv4_mapped", None) else a for a in addrs]
    if not addrs or not all(a.is_global for a in addrs):
        raise PermissionError("address not public")
    return infos[0][4][0]


def _log(decision: str, target: tuple[str, int] | None, reason: str, **counts: int) -> None:
    t = f"{target[0]}:{target[1]}" if target else None
    log.info(json.dumps({"event": "egress", "decision": decision, "target": t, "reason": reason, **counts}))


_PHRASE = {200: "OK", 400: "Bad Request", 403: "Forbidden", 405: "Method Not Allowed", 408: "Request Timeout",
           502: "Bad Gateway", 503: "Service Unavailable"}


def _reply(w: asyncio.StreamWriter, status: int, body: bytes = b"") -> None:
    w.write(f"HTTP/1.1 {status} {_PHRASE[status]}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)


async def _close(w: asyncio.StreamWriter) -> None:
    w.close()
    try:
        await w.wait_closed()
    except OSError:
        pass


class _Refuse(Exception):
    def __init__(self, status: int, reason: str):
        self.status, self.reason = status, reason


async def _read_head(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    buf = b""
    while (i := buf.find(b"\r\n\r\n")) < 0:
        if len(buf) > MAX_HEADER:
            raise _Refuse(400, "header too large")
        chunk = await reader.read(MAX_HEADER + 1)
        if not chunk:
            raise _Refuse(400, "closed early")
        buf += chunk
    if i > MAX_HEADER:
        raise _Refuse(400, "header too large")
    return buf[:i], buf[i + 4 :]


async def _tunnel(r: asyncio.StreamReader, w: asyncio.StreamWriter, ur: asyncio.StreamReader,
                  uw: asyncio.StreamWriter, first: bytes = b"") -> tuple[int, int]:
    """Pipe both ways until EOF, idle (no byte either way) or the total limit. Returns (bytes up, bytes down)."""
    last = time.monotonic()
    counts = [0, 0]

    async def pipe(src, dst, i):
        nonlocal last
        try:
            while True:
                left = IDLE_TIMEOUT - (time.monotonic() - last)
                if left <= 0:
                    return
                try:
                    data = await asyncio.wait_for(src.read(65536), left)
                except TimeoutError:
                    continue
                if not data:
                    if dst.can_write_eof():
                        dst.write_eof()
                    return
                dst.write(data)
                await dst.drain()
                counts[i] += len(data)
                last = time.monotonic()
        except OSError:
            return

    if first:
        uw.write(first)
        counts[0] += len(first)
    try:
        await asyncio.wait_for(asyncio.gather(pipe(r, uw, 0), pipe(ur, w, 1)), TOTAL_TIMEOUT)
    except TimeoutError:
        pass
    finally:
        await _close(uw)
    return counts[0], counts[1]


async def _connect(addr: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.wait_for(asyncio.open_connection(addr, port), CONNECT_TIMEOUT)


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, policy: Policy,
                 resolver: Resolver = resolve_public) -> None:
    target = None
    try:
        try:
            head, rest = await asyncio.wait_for(_read_head(reader), HEADER_TIMEOUT)
            line = head.split(b"\r\n", 1)[0]
            if line in (b"GET /healthz HTTP/1.1", b"GET /healthz HTTP/1.0"):
                return _reply(writer, 200, b"ok")
            if not line.startswith(b"CONNECT "):
                raise _Refuse(405 if _OTHER.fullmatch(line) else 400, "method not allowed")
            try:
                target = parse_connect(line)
            except ValueError as e:
                raise _Refuse(400, str(e)) from None
            if target not in policy.connect:
                raise _Refuse(403, "not on the allow-list")
            try:
                addr = await resolver(*target)
            except PermissionError as e:
                raise _Refuse(403, str(e)) from None
            except (OSError, TimeoutError):
                raise _Refuse(502, "resolve failed") from None
            try:
                ur, uw = await _connect(addr, target[1])
            except (OSError, TimeoutError):
                raise _Refuse(502, "connect failed") from None
        except TimeoutError:
            raise _Refuse(408, "header timeout") from None
        _log("allow", target, "connected")
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        up, down = await _tunnel(reader, writer, ur, uw, rest)
        _log("allow", target, "closed", bytes_up=up, bytes_down=down)
    except _Refuse as e:
        _log("deny", target, e.reason)
        _reply(writer, e.status)
    except OSError:
        pass
    finally:
        await _close(writer)


async def _forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, target: tuple[str, int]) -> None:
    try:
        try:
            ur, uw = await _connect(*target)
        except (OSError, TimeoutError):
            _log("deny", target, "connect failed")
            return
        up, down = await _tunnel(reader, writer, ur, uw)
        _log("allow", target, "closed", bytes_up=up, bytes_down=down)
    except OSError:
        pass
    finally:
        await _close(writer)


async def open_servers(policy: Policy, host: str = "0.0.0.0", port: int = 3128, max_connections: int = 64,
                       resolver: Resolver = resolve_public) -> list[asyncio.Server]:
    """Start the proxy listener, then one listener per forward. They share one connection cap."""
    active = 0

    def capped(serve_one, busy: bytes):
        async def cb(r, w):
            nonlocal active
            if active >= max_connections:
                try:  # read what the client sent first, or closing answers with a reset that hides the 503
                    await asyncio.wait_for(r.read(MAX_HEADER), 0.5)
                except (OSError, TimeoutError):
                    pass
                w.write(busy)
                await _close(w)
                return
            active += 1
            try:
                await serve_one(r, w)
            finally:
                active -= 1

        return cb

    busy = b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    servers = [await asyncio.start_server(capped(lambda r, w: handle(r, w, policy, resolver), busy), host, port)]
    for listen, target in policy.forwards.items():
        servers.append(await asyncio.start_server(capped(lambda r, w, t=target: _forward(r, w, t), b""), host, listen))
    return servers


async def serve(policy: Policy, host: str = "0.0.0.0", port: int = 3128, max_connections: int = 64) -> None:
    servers = await open_servers(policy, host, port, max_connections)
    await asyncio.gather(*(s.serve_forever() for s in servers))

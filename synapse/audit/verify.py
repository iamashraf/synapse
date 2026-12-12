"""Verify an audit directory. Pure reading: it needs the keys and the log, and changes nothing."""
import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from synapse.audit import reasons
from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditRow

ZERO = "0" * 64
HEAD = "chain.head"
WORKER_DIR = re.compile(r"w-\d+-[0-9a-f]+")


def canonical(obj: dict) -> bytes:
    return json.dumps({k: v for k, v in obj.items() if k != "mac"}, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode()


def mac_of(key: bytes, obj: dict) -> str:
    return hmac.new(key, canonical(obj), hashlib.sha256).hexdigest()


def segments(log_dir: Path) -> list[Path]:
    return sorted(Path(log_dir).glob("audit-*.jsonl"))


@dataclass(frozen=True)
class ChainError:
    file: str
    line: int
    seq: int
    code: str  # malformed | mac | prev | seq | key | segment_link | truncated


@dataclass
class VerifyReport:
    ok: bool
    rows: int = 0
    segments: int = 0
    error: ChainError | None = None
    broken_files: list[str] = field(default_factory=list)


class Last(NamedTuple):
    """The last verified row: what the next row must link to."""
    seq: int
    mac: str
    kid: str
    action: str
    resource: str | None


def chain_dirs(root: Path) -> list[Path]:
    """The chain directories under `root`: root itself (a single-writer dir) and each real per-process subdirectory (w-<pid>-<hex>)."""
    root = Path(root)
    has_chain = lambda d: bool(segments(d)) or (d / HEAD).exists()
    return ([root] if has_chain(root) else []) + sorted(
        d for d in root.iterdir() if WORKER_DIR.match(d.name) and d.is_dir() and not d.is_symlink() and has_chain(d))


def walk_segment(path: Path, keys: KeyRing, last: Last | None, tolerate_tail: bool = False,
                 raw: bytes | None = None) -> tuple[Last | None, int, ChainError | None]:
    """Check every row of one segment against `last` (None: this segment starts a chain). Returns the new last row,
    the number of rows checked, and the first error. `tolerate_tail`: an unterminated last line is a write in flight
    (never acknowledged, the writer cuts it on open), so a live reader skips it; chain.head still catches a cut tail.
    `raw`: the segment's bytes, when the caller already read them."""
    def err(line: int, seq: int, code: str):
        return ChainError(path.name, line, seq, code)

    lines = (path.read_bytes() if raw is None else raw).split(b"\n")
    if lines and (lines[-1] == b"" or tolerate_tail):
        lines.pop()
    parsed = []
    for raw in lines:
        try:
            obj = json.loads(raw)
            AuditRow.model_validate(obj)
            if not reasons.registered(obj["reason"]):
                raise ValueError
            parsed.append(obj)
        except (ValueError, KeyError, TypeError, RecursionError):
            parsed.append(None)
    macs = {o["mac"] for o in parsed if o}
    n = 0
    for i, d in enumerate(parsed):
        line = i + 1
        if d is None:
            return last, n, err(line, -1, "malformed")
        if i == 0:
            if d["action"] == "audit.chain_break" and d["prev"] == ZERO:
                last = None
            elif last is None:
                if d["action"] != "audit.start" or d["prev"] != ZERO:
                    return last, n, err(line, d["seq"], "segment_link")
            elif d["action"] != "audit.segment_open" or last.action != "audit.segment_close" or d["prev"] != last.mac:
                return last, n, err(line, d["seq"], "segment_link")
        want_seq, want_prev = (last.seq + 1, last.mac) if last else (0, ZERO)
        if d["prev"] != want_prev:
            code = "prev" if d["prev"] in macs or d["seq"] == want_seq else "seq"
            return last, n, err(line, d["seq"], code)
        if d["seq"] != want_seq:
            return last, n, err(line, d["seq"], "seq")
        if last and d["kid"] != last.kid and not (last.action == "audit.key_change" and last.resource == f"key:{d['kid']}"):
            return last, n, err(line, d["seq"], "key")
        try:
            key = keys.key(d["kid"])
        except ValueError:
            return last, n, err(line, d["seq"], "key")
        if not hmac.compare_digest(mac_of(key, d), d["mac"]):
            return last, n, err(line, d["seq"], "mac")
        last = Last(d["seq"], d["mac"], d["kid"], d["action"], d.get("resource"))
        n += 1
    return last, n, None


def read_head(log_dir: Path) -> dict | None:
    p = Path(log_dir) / HEAD
    if not p.exists():
        return None
    try:
        h = json.loads(p.read_text())
        if not (isinstance(h["seq"], int) and isinstance(h["mac"], str)):
            raise ValueError("chain.head")
        return h
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {"seq": -1, "mac": ""}


def head_error(log_dir: Path, last: Last | None, h=...) -> str | None:
    """A code if chain.head disagrees with the last row (tail removed, or the head file damaged). `h`: a head read earlier."""
    if h is ...:
        h = read_head(log_dir)
    if last is None:
        return None if h is None else "truncated"
    if h is None:
        return "truncated"
    if h["seq"] == -1:
        return "malformed"
    return None if (h["seq"], h["mac"]) == (last.seq, last.mac) or h["seq"] < last.seq else "truncated"


def verify_dir(log_dir: Path, keys: KeyRing, tolerate_tail: bool = False, _again: bool = False, memo: dict | None = None) -> VerifyReport:
    """`memo`: a reader that polls passes one dict; a closed segment that verified is then walked once per (the key ring, sha256 of its bytes,
    the row it must link to). The bytes are hashed on every read, so an altered segment misses the memo and is walked and reported."""
    log_dir = Path(log_dir)
    rep = VerifyReport(ok=True, broken_files=sorted(p.name for p in log_dir.glob("audit-*.jsonl.broken")))
    last = None
    head = read_head(log_dir) if tolerate_tail else ...  # a live reader reads the head first: the log is then never behind it
    segs = segments(log_dir)
    ring_id = hashlib.sha256(b"".join(k.encode() + keys.key(k) for k in keys.kids())).hexdigest()  # a rotated or replaced key misses the memo
    for seg in segs:
        raw = seg.read_bytes() if memo is not None and seg != segs[-1] else None
        key = (ring_id, hashlib.sha256(raw).hexdigest(), last) if raw is not None else None
        if key and key in memo:
            last, n, error = memo[key]
        else:
            last, n, error = walk_segment(seg, keys, last, tolerate_tail and seg == segs[-1], raw)
            if key and not error:
                memo[key] = (last, n, None)
        rep.rows += n
        rep.segments += 1
        if error:
            rep.ok, rep.error = False, error
            return rep
    # a new dir: Chain writes row 0 before chain.head, so a live reader may see seq 0 without a head. Only the reader tolerates it, only at seq 0.
    new_dir = tolerate_tail and head is None and last is not None and last.seq == 0
    # No head when read but rows past seq 0 now: the writer was mid-creation at the read. It writes the head before row 1, so a
    # second pass sees it; a head that is still missing was removed.
    if tolerate_tail and head is None and last is not None and last.seq > 0 and not _again:
        return verify_dir(log_dir, keys, tolerate_tail, _again=True, memo=memo)
    if not new_dir and (code := head_error(log_dir, last, head)):
        rep.ok, rep.error = False, ChainError(HEAD, 0, last.seq if last else -1, code)
    return rep

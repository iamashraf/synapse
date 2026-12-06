"""The audit writer: one HMAC chain per service, in numbered segment files. See docs of the plan's "Audit row".

One process writes a log directory. Threads inside it are serialised by one lock. Fail closed: any I/O failure raises
AuditUnavailable and marks the chain degraded; the caller refuses the action the row was for."""
import fcntl
import json
import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, NamedTuple

from synapse.audit.keys import KeyRing
from synapse.audit.row import AuditEvent, AuditRow, SubjectRef, scan
from synapse.audit.verify import HEAD, ZERO, Last, head_error, mac_of, segments, walk_segment

log = logging.getLogger("synapse.audit")

LOCK = "chain.lock"


class AuditUnavailable(Exception):
    """The row could not be written. Refuse the action it was for."""


class AuditLocked(AuditUnavailable):
    """Another writer holds this audit directory; two writers would fork the chain."""


class OpenReport(NamedTuple):
    resumed: bool
    broken: str | None  # the verifier code that quarantined the newest segment, or None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _system(action: str, *, resource: str | None = None, decision: str = "ok", reason: str = "ok") -> AuditEvent:
    return AuditEvent(kind="system", action=action, decision=decision, rule_id="P-SYS", reason=reason,
                      subject=SubjectRef(), resource=resource)


def _last_row(path: Path) -> Last | None:
    """The last line of a segment, read without checking its MAC (the next segment's link check does that)."""
    try:
        lines = [x for x in path.read_bytes().split(b"\n") if x]
        d = json.loads(lines[-1])
        return Last(d["seq"], d["mac"], d["kid"], d["action"], d.get("resource"))
    except (OSError, ValueError, IndexError, KeyError, TypeError, RecursionError):  # damaged: the next segment's link check reports it
        return None


class Chain:
    def __init__(self, service: str, log_dir: Path, keys: KeyRing, *, segment_bytes: int = 4_194_304,
                 clock: Callable[[], datetime] = _utcnow):
        self.service, self.log_dir, self.keys = service, Path(log_dir), keys
        self.segment_bytes, self.clock = segment_bytes, clock
        self.degraded = False
        self._lock = threading.Lock()
        self._report: OpenReport | None = None
        self._fd: int | None = None
        self._lock_fd: int | None = None
        self._new_file = False  # the segment was just created: its directory entry must be synced
        self._seg_no = 0
        self._size = 0
        self._rows = 0  # rows in the current segment
        self._last: Last | None = None
        self.kid = keys.current_kid

    # ---- open ----------------------------------------------------------------------------------------------

    def open(self) -> OpenReport:
        with self._lock:
            if self._report is None:
                try:
                    self._report = self._open()
                except OSError as e:
                    self.degraded = True
                    raise AuditUnavailable(type(e).__name__) from None
            return self._report

    def _open(self) -> OpenReport:
        self.log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._take_lock()
        try:
            return self._open_locked()
        except BaseException:
            self._release_lock()
            raise

    def _take_lock(self) -> None:
        fd = os.open(self.log_dir / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise AuditLocked("another writer holds this audit directory") from None
        self._lock_fd = fd  # released by close(), or by the OS when the process exits

    def _release_lock(self) -> None:
        if self._lock_fd is not None:
            os.close(self._lock_fd)
            self._lock_fd = None

    def _open_locked(self) -> OpenReport:
        # room for a chain.base anchor and a reseal journal: a chain starts at the first row of the oldest segment
        segs = segments(self.log_dir)
        if not segs:
            self._start_segment(1, None, _system("audit.start"))
            return OpenReport(False, None)
        newest = segs[-1]
        data = newest.read_bytes()
        if data and not data.endswith(b"\n"):  # a write cut short by a crash: it was never acknowledged
            os.truncate(newest, data.rfind(b"\n") + 1)
        before = _last_row(segs[-2]) if len(segs) > 1 else None
        last, n, error = walk_segment(newest, self.keys, before)
        code = error.code if error else None
        if code is None and n == 0 and before is not None and before.action != "audit.segment_close":
            code = "segment_link"
        if code is None:
            code = head_error(self.log_dir, last)
        no = int(newest.stem.split("-")[1])
        if code:  # a broken chain is set aside, never repaired; the service keeps serving on a new epoch
            log.error("audit chain broken at start (%s): %s set aside", code, newest.name)
            os.replace(newest, newest.with_name(newest.name + ".broken"))
            self._start_segment(no + 1, None, _system("audit.chain_break", decision="error", reason="chain broken"))
            return OpenReport(False, code)
        self._last = last
        self.kid = last.resource.removeprefix("key:") if last and last.action == "audit.key_change" else (
            last.kid if last else self.kid)
        if n == 0:  # an empty segment left by a crash mid-rotation: it opens the next link
            self._start_segment(no, before, _system("audit.segment_open") if before else _system("audit.start"))
        elif last.action == "audit.segment_close":
            self._start_segment(no + 1, last, _system("audit.segment_open"))
        else:
            self._seg_no, self._size, self._rows = no, newest.stat().st_size, n
            self._fd = os.open(newest, os.O_WRONLY | os.O_APPEND)
            if not (self.log_dir / HEAD).exists():
                self._write_head(durable=True)
        return OpenReport(True, None)

    def _start_segment(self, no: int, last: Last | None, first: AuditEvent) -> None:
        """Begin segment `no`, whose first row is `first`. `last` is the row it links to (None: a new epoch)."""
        path = self.log_dir / f"audit-{no:06d}.jsonl"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self._close_fd()
        self._fd, self._seg_no, self._size, self._rows, self._last = fd, no, path.stat().st_size, 0, last
        self._new_file = True
        self._put(first)

    # ---- writing -------------------------------------------------------------------------------------------

    def write(self, event: AuditEvent) -> AuditRow:
        """Append one row. Raises AuditRefused for a bad event and AuditUnavailable when the row cannot be made durable."""
        scan(event)
        if self._report is None:
            self.open()
        with self._lock:
            try:
                if self._rows > 1 and self._size + len(event.model_dump_json()) + 300 > self.segment_bytes:
                    self._rotate()
                row = self._put(event)
            except OSError as e:
                self.degraded = True
                raise AuditUnavailable(type(e).__name__) from None
            self.degraded = False
            return row

    def rotate_key(self) -> str:
        """Start using the newest key file. The change row is MACed with the old key and names the new one."""
        if self._report is None:
            self.open()
        with self._lock:
            self.keys.reload()
            new = self.keys.current_kid
            if new <= self.kid:
                raise ValueError(f"audit key folder {self.keys.dir} has no key newer than the one in use")
            try:
                self._put(_system("audit.key_change", resource=f"key:{new}"))
            except OSError as e:
                self.degraded = True
                raise AuditUnavailable(type(e).__name__) from None
            self.kid = new
            return new

    def _rotate(self) -> None:
        self._put(_system("audit.segment_close"))
        self._start_segment(self._seg_no + 1, self._last, _system("audit.segment_open"))

    def _put(self, event: AuditEvent) -> AuditRow:
        """Seal and append one row; the in-memory chain advances as soon as the row is in the file."""
        last = self._last
        d = {**event.model_dump(mode="json"), "v": 1, "seq": last.seq + 1 if last else 0,
             "ts": self.clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "service": self.service,
             "kid": self.kid, "prev": last.mac if last else ZERO}
        d["mac"] = mac_of(self.keys.key(self.kid), d)
        row = AuditRow.model_validate(d)  # a ValueError here is a bad event, before any I/O
        line = json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode() + b"\n"
        try:
            if os.write(self._fd, line) != len(line):
                raise OSError("short write")
        except OSError:
            try:
                os.ftruncate(self._fd, self._size)  # take back a partial line
            except OSError:
                pass
            raise
        self._size += len(line)
        self._rows += 1
        self._last = Last(d["seq"], d["mac"], d["kid"], d["action"], d["resource"])
        os.fsync(self._fd)  # the row is on disk before the head can point at it, so a crash never leaves head ahead
        if self._new_file:
            self._sync_dir()
            self._new_file = False
        self._write_head(durable=True)
        return row

    def _write_head(self, durable: bool) -> None:
        tmp = self.log_dir / (HEAD + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps({"seq": self._last.seq, "mac": self._last.mac}).encode())
            if durable:
                os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, self.log_dir / HEAD)

    def _sync_dir(self) -> None:
        fd = os.open(self.log_dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _close_fd(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def close(self) -> None:
        with self._lock:
            self._close_fd()
            self._release_lock()
            self._report = None

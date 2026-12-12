"""First start: when no superuser exists, make `superuser` with a one-time password and write that password to the
0600 bootstrap file. The file is written FIRST, so a failed write never leaves a usable superuser with an unknown password.
"""
import fcntl
import json
import logging
import os

from synapse import seedfile
from .users import generate_password

log = logging.getLogger("synapse.console")
SECTION = "bootstrap"


def _log(event: str, **fields) -> None:
    log.warning(json.dumps({"event": event, **fields}))  # never a password, a path or an exception text


def run(ctx) -> None:
    if not ctx.bootstrap_file:
        return _run(ctx)
    # one lock across check, write and insert: a losing replica re-checks after the winner and never touches its file
    try:
        fd = os.open(str(ctx.bootstrap_file) + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return _log("bootstrap_unavailable")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return _run(ctx)
    finally:
        os.close(fd)


def _run(ctx) -> None:
    users = ctx.users
    if users.raw("SELECT 1 FROM users WHERE role='superuser' LIMIT 1"):
        return
    if users.find("superuser") is not None:
        return _log("bootstrap_conflict")
    if not ctx.bootstrap_file:
        return _log("bootstrap_unavailable")
    pw = generate_password("superuser")
    try:
        seedfile.write_section(ctx.bootstrap_file, SECTION, [("superuser", "superuser", pw)])
    except (seedfile.SeedFileError, OSError):
        return _log("bootstrap_unavailable")
    try:
        u = users.add_user("superuser", pw, "superuser", must_change=True)
    except ValueError:
        try:
            seedfile.remove_section(ctx.bootstrap_file, SECTION)
        except (seedfile.SeedFileError, OSError):
            return _log("bootstrap_unavailable")  # the password in the file is not in effect, and it stays there
        return _log("bootstrap_conflict")
    try:
        ctx.audit.write("system", "bootstrap", f"user:{u.staff_id}", "success", reason="bootstrap_created")
    except Exception as e:
        _log("audit_unavailable", error_type=type(e).__name__)
    _log("bootstrap_created", staff_id=u.staff_id)

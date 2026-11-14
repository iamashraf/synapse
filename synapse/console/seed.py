"""python -m synapse.console seed [--reset-passwords] [--forget] --out FILE: the demo console users.

Passwords are random per user per run and go ONLY into the mode-0600 out file (synapse.seedfile). Output is the file
path, user names and roles: never a password, part of one or a hash. Refuses outside the plain-HTTP demo posture.
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

from synapse import seedfile
from .audit import JsonlAudit
from .store import init
from .users import Users, generate_password

log = logging.getLogger("synapse.console")
DEMO = (("demo-admin", "admin"), ("demo-supervisor", "supervisor"), ("demo-agent-1", "agent"),
        ("demo-agent-2", "agent"), ("demo-agent-3", "agent"))
EXTRA_ROLES = {"demo-admin": ("admin", "supervisor")}  # v1.6b: an admin alone has no wall; one login for flows and the wall
ACTOR = "seed"
SECTION = "console"


def _posture() -> str | None:
    """The environment variable to blame when the posture is wrong, else None."""
    env = os.environ
    for var in ("SYNAPSE_DEMO_SEED", "CONSOLE_INSECURE_LOOPBACK_COOKIES"):
        if env.get(var) != "1":
            return var
    if env.get("SYNAPSE_REQUIRE_TLS") == "1":
        return "SYNAPSE_REQUIRE_TLS"
    if env.get("SYNAPSE_ENV", "").strip().lower() in ("prod", "production"):
        return "SYNAPSE_ENV"
    return None


def _password(name: str) -> str:
    return generate_password(name)


def run(out: Path, *, reset: bool, forget: bool, data_dir: Path) -> int:
    blame = _posture()
    if blame:
        print(f"refused: the demo seed needs the plain-HTTP demo posture; check {blame}", file=sys.stderr)
        return 2
    if forget:
        try:
            print(f"seed file: {seedfile.forget(out)}")
        except seedfile.SeedFileError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 2
        return 0
    users, audit = Users(init(data_dir)), JsonlAudit(Path(data_dir) / "audit.jsonl", time.time)
    entries = []
    try:
        if Path(out).exists():
            seedfile.read_section_names(out)  # refuses a file with the wrong mode, owner or type before any user is touched
        for name, role in DEMO:
            exists = users.find(name) is not None
            if exists and not reset:
                print(f"exists: {name}")
                log.info(json.dumps({"event": "seed_user", "name": name, "role": role, "state": "exists"}))
                continue
            pw = _password(name)
            if exists:
                users.set_password(name, pw)
                users.set_roles(users.find(name), EXTRA_ROLES.get(name, (role,)))
                state, action = "reset", "users.password_reset"
            else:
                users.add_user(name, pw, role, roles=EXTRA_ROLES.get(name))
                state, action = "created", "users.create"
            audit.write(ACTOR, action, name, "success", reason="ok")
            log.info(json.dumps({"event": "seed_user", "name": name, "role": role, "state": state}))
            print(f"{state}: {name} ({role})")
            entries.append((SECTION, name, pw))
        if entries:
            seedfile.write_section(out, SECTION, entries)
    except seedfile.SeedFileError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    print(f"credentials file: {out}")
    return 0

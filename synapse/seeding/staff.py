"""staff: the seed operator, one sample user per lower role, and a team. The operator is made on the first run from the console's one-time
bootstrap password; every later run signs in as the operator. The superuser's new password is never stored (it stays a person's account)."""
import json
from pathlib import Path

import httpx

from synapse import seedfile
from synapse.console.users import generate_password
from .client import CREDENTIALS, ConsoleClient
from .core import Construct, Ctx, Item, Refuse, StepFailed

OPERATOR = "seed-operator"
OPERATOR_ROLES = ["admin", "supervisor", "flow_designer"]  # an admin makes supervisors and designers, a supervisor makes agents
BOOTSTRAP = ".secrets/seed/console-bootstrap/bootstrap.env"  # the console writes it there (compose.demo.yaml)


def _reset(ctx: Ctx, name: str) -> str:
    """How to reset a console password: the console DB is the console container's own volume, and the container is read-only but
    for /tmp, so the one-time password file is written there and read back."""
    c = f"{ctx.env.get('COMPOSE_PROJECT') or 'synapse'}-console-1"
    return (f"podman exec {c} python -m synapse.console users reset-password {name} --out /tmp/reset.env, "
            f"then podman exec {c} cat /tmp/reset.env and podman exec {c} rm /tmp/reset.env")


def _credentials(ctx: Ctx) -> Path:
    return Path(ctx.env.get("SEED_CONSOLE_CREDENTIALS") or ctx.root / CREDENTIALS)


def _bootstrap(ctx: Ctx) -> Path:
    return Path(ctx.env.get("CONSOLE_BOOTSTRAP_FILE") or ctx.root / BOOTSTRAP)


def _read(path: Path, section: str) -> list[tuple[str, ...]]:
    try:
        return seedfile.read_section(path, section) if path.exists() else []
    except seedfile.SeedFileError:
        raise Refuse(f"{path.name} is not a usable credential file: fix it or remove it") from None


def _wanted(ctx: Ctx) -> dict:
    pack = ctx.pack_dir("platform")
    return json.loads((pack / "staff.json").read_text()) if pack is not None else {"teams": [], "users": []}


def plan(ctx: Ctx) -> list[Item]:
    ctx.wait_console()
    want = _wanted(ctx)
    if not _read(_credentials(ctx), "operator"):
        if not _read(_bootstrap(ctx), "bootstrap"):
            raise Refuse("no seed operator and no bootstrap password: sign in as superuser by hand once and change it, "
                         f"then make the operator by hand (setup-with-cloud-profile.md), or reset the superuser ({_reset(ctx, 'superuser')})")
        return ([Item(f"operator/{OPERATOR}", "create", "first run: sign in with the bootstrap password")]
                + [Item(f"team/{t['name']}", "create") for t in want["teams"]]
                + [Item(f"user/{u['name']}", "create", "+".join(u["roles"]), u) for u in want["users"]])
    api: ConsoleClient = ctx.console()
    teams = {t["name"] for t in api.call("GET", "/api/teams")["items"]}
    live = {u["name"]: u for u in api.call("GET", "/api/users")["items"]}
    items = [Item(f"operator/{OPERATOR}", "unchanged")]
    items += [Item(f"team/{t['name']}", "unchanged" if t["name"] in teams else "create") for t in want["teams"]]
    for u in want["users"]:
        have = live.get(u["name"])
        label = f"user/{u['name']}"
        if have is None:
            items.append(Item(label, "create", "+".join(u["roles"]), u))
        elif have["status"] != "active" or sorted(have["roles"]) != sorted(u["roles"]):
            items.append(Item(label, "skipped-foreign", f"{have['status']}, roles {'+'.join(have['roles'])}: the console cannot repair it"))
        elif u.get("team") and (have.get("team") or {}).get("name") != u["team"]:
            items.append(Item(label, "update", f"team {u['team']}", u))
        else:
            items.append(Item(label, "unchanged"))
    return items


def _activate(ctx: Ctx, name: str, code: str, password: str) -> None:
    r = ctx.http_client().post("/api/activate", content=json.dumps({"username": name, "invite_code": code, "new_password": password}).encode(),
                               headers={"Origin": ctx.console_url, "Content-Type": "application/json"})
    if r.status_code != 204:
        raise StepFailed(f"activate {name}: HTTP {r.status_code}")


def _remember(ctx: Ctx, section: str, kind: str, name: str, password: str, path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = [e for e in _read(path, section) if e[1] != name]
    seedfile.write_section(path, section, [*kept, (kind, name, password)])


def _make_operator(ctx: Ctx) -> None:
    boot = _read(_bootstrap(ctx), "bootstrap")[0]
    su = ConsoleClient(ctx.http_client(), ctx.console_url, boot[1], boot[2], ctx.sleep)
    superuser_pw = generate_password("superuser")
    su.call("POST", "/api/me/password", {"current": boot[2], "new": superuser_pw}, ok=(204,))
    su.rekey(superuser_pw)  # kept in memory only
    try:
        made = su.call("POST", "/api/users", {"name": OPERATOR, "roles": OPERATOR_ROLES}, ok=(201,))
        password = generate_password(OPERATOR)
        _activate(ctx, OPERATOR, made["invite"]["code"], password)
        _remember(ctx, "operator", "user", OPERATOR, password, _credentials(ctx))
    except (StepFailed, seedfile.SeedFileError, OSError) as e:
        raise StepFailed(f"{e}; the superuser password was changed and not kept, so reset it: {_reset(ctx, 'superuser')}") from None


def _make_user(ctx: Ctx, api: ConsoleClient, want: dict) -> None:
    live = {u["name"]: u for u in api.call("GET", "/api/users")["items"]}
    have = live.get(want["name"])
    if have is None:
        made = api.call("POST", "/api/users", {"name": want["name"], "roles": want["roles"]}, ok=(201,))
        have, code, password = made["user"], made["invite"]["code"], generate_password(want["name"])
        _activate(ctx, want["name"], code, password)
        try:
            _remember(ctx, "staff", "user", want["name"], password, _credentials(ctx))
        except (seedfile.SeedFileError, OSError) as e:
            raise StepFailed(f"{want['name']} is active but its password was not written ({type(e).__name__}): reset it with {_reset(ctx, want['name'])}") from None
    if want.get("team") and (have.get("team") or {}).get("name") != want["team"]:
        team = next(t for t in api.call("GET", "/api/teams")["items"] if t["name"] == want["team"])
        api.call("POST", f"/api/users/{have['id']}/team", {"team_id": team["id"]})


def apply(ctx: Ctx, item: Item) -> None:
    kind, _, name = item.label.partition("/")
    if kind == "operator":
        _make_operator(ctx)
        ctx._console = None  # the next call signs in as the operator that now exists
        return
    try:
        api = ctx.console()
    except Refuse:
        raise StepFailed("there is no operator yet: fix the first failure and rerun") from None
    if kind == "team":
        api.call("POST", "/api/teams", {"name": name}, ok=(201,))
    else:
        _make_user(ctx, api, item.data)


CONSTRUCT = Construct("staff", "S", "the seed operator, one sample user per lower role, a team", plan, apply)
